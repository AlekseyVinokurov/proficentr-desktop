"""Signed update handoff and rollback before the new process admits users."""
from contextlib import closing
import hashlib
import sqlite3
import tempfile

from proficentr import settings, updates
from proficentr.backups import _snapshot, verify, DATABASE
from proficentr.storage import Storage

import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess  # nosec B404 # explicit signed onedir executable paths, no shell.
import sys
import time
import uuid


def wait_for_exit(pid: int, timeout: int = 60) -> None:
    if sys.platform != "win32":
        raise RuntimeError("Установка обновлений поддерживается в Windows.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:  # process already exited
            return
        raise OSError("Не удалось дождаться закрытия приложения.")
    try:
        if kernel.WaitForSingleObject(handle, timeout * 1000) != 0:
            raise TimeoutError("Приложение не закрыто.")
    finally:
        kernel.CloseHandle(handle)


def switch(install: Path, staged: Path, database: Path, work: Path, *, launch=subprocess.Popen, safety=None) -> None:
    previous = install.with_name(install.name + ".previous")
    if previous.exists():
        raise RuntimeError("Сохранена предыдущая версия. Сначала проверьте её и перенесите вручную.")
    # Probe runs the new code against a copy. No production migration before successful probe.
    probe = subprocess.run([str(staged / "Proficentr.exe"), "--update-probe", str(database)], timeout=120, check=False)  # nosec B603 # executable from verified staged package.
    if probe.returncode:
        raise RuntimeError("Пробный запуск или проверка миграций не прошли.")
    ready = work / "ready"
    ready.unlink(missing_ok=True)
    if (work / "accepted").exists():
        raise RuntimeError("Каталог обновления уже использован.")
    process = None
    install.rename(previous)
    try:
        staged.rename(install)
        process = launch([str(install / "Proficentr.exe"), "--update-ready", str(ready)], cwd=install)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if ready.is_file():
                if safety:
                    if json.loads(ready.read_text(encoding="ascii"))["pid"] != process.pid or process.poll() is not None:
                        raise RuntimeError("Не подтверждён процесс новой версии.")
                    (work / "accepted").touch(exist_ok=False)
                return
            if process.poll() is not None:
                break
            time.sleep(0.2)
        raise RuntimeError("Новая версия не подтвердила запуск.")
    except Exception:
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait(timeout=20)
        if install.exists():
            install.rename(work / "failed-version")
        previous.rename(install)
        if safety:
            rollback_database(database, safety)
        raise


def rollback_database(database, safety):
    """No business writes are admitted until the helper confirms startup."""
    metadata = verify(safety)
    current = database.parent
    with tempfile.TemporaryDirectory(dir=current.parent) as tmp:
        candidate = Path(tmp) / "database"
        candidate.mkdir()
        copy = candidate / database.name
        shutil.copyfile(safety / DATABASE, copy)
        with copy.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != metadata["files"][DATABASE]:
                raise ValueError("Ошибка проверки базы перед откатом.")
        failed = current.with_name("database.failed-" + uuid.uuid4().hex)
        current.rename(failed)
        try:
            candidate.rename(current)
        except BaseException:
            failed.rename(current)
            raise


def validate_restart(ready):
    if (not getattr(sys, "frozen", False) or ready.name != "ready"
            or not ready.parent.name.startswith(".proficentr-update-")
            or ready.parent.parent.resolve() != Path(sys.executable).resolve().parent.parent
            or ready.exists() or (ready.parent / "accepted").exists()):
        raise RuntimeError("Недопустимый запрос перезапуска.")
    plan = json.loads((ready.parent / "plan.json").read_bytes())
    if (Path(plan["install"]) != Path(sys.executable).resolve().parent
            or plan["version"] != updates.VERSION or Path(plan["database"]) != Storage(settings.data_directory()).database_path):
        raise RuntimeError("Версия или хранилище не соответствует плану обновления.")


def acknowledge(ready):
    temp = ready.with_name("starting")
    with temp.open("x", encoding="ascii") as stream:
        json.dump({"pid": os.getpid()}, stream)
    temp.rename(ready)
    deadline = time.monotonic() + 65
    while time.monotonic() < deadline:
        if (ready.parent / "accepted").is_file():
            return
        time.sleep(0.1)
    raise RuntimeError("Обновление не подтверждено. Сохраните резервную копию.")


def _manifest(work, version):
    return updates.verify_manifest((work / "manifest.json").read_bytes(),
                                   (work / "manifest.sig").read_bytes(), version)


def authorize(session, work, install, database, pid, version):
    user = session.require(admin=True)
    manifest = _manifest(work, version)
    if manifest["schema"] < session.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]:
        raise ValueError("Обновление несовместимо с текущей схемой.")
    if database.resolve() != Path(session.db.execute("PRAGMA database_list").fetchone()[2]).resolve():
        raise ValueError("Изменилось хранилище.")
    plan = dict(pid=pid, install=str(install), database=str(database), version=version,
                checksum=manifest["sha256"], nonce=uuid.uuid4().hex)
    raw = json.dumps(plan).encode()
    with session._write():
        session.require(admin=True)
        session.db.execute("DELETE FROM update_permits")
        session.db.execute("INSERT INTO update_permits(digest,actor,revision) VALUES(?,?,?)",
                           (hashlib.sha256(raw).hexdigest(), user.id, user.revision))
        session._event("Разрешение обновления", "application", version)
    path = work / "plan.json"
    with path.open("xb") as stream:
        stream.write(raw)
    return path


def _consume(database, raw):
    with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        deleted = db.execute("""DELETE FROM update_permits WHERE digest=? AND created_at>=datetime('now','-10 minutes')
            AND EXISTS(SELECT 1 FROM accounts WHERE id=actor AND active=1 AND role='admin'
            AND accounts.revision=update_permits.revision)""", (hashlib.sha256(raw).hexdigest(),))
        if deleted.rowcount != 1:
            raise PermissionError("Установка не разрешена.")


def apply(plan_path: Path) -> int:
    from proficentr.instance import exclusive, storage_lock
    work = plan_path.resolve().parent
    if plan_path.name != "plan.json" or not work.name.startswith(".proficentr-update-"):
        return 1
    try:
        raw = plan_path.read_bytes()
        plan = json.loads(raw)
        storage = Storage(settings.data_directory())
        database = storage.database_path
        install = Path(plan["install"]).resolve()
        if (install.parent != work.parent or install == work or Path(plan["database"]) != database
                or install.is_relative_to(storage.root) or storage.root.is_relative_to(install)
                or not (install / "Proficentr.exe").is_file()):
            raise ValueError("Недопустимый план установки.")
        wait_for_exit(plan["pid"])
        with exclusive("update"):
            with exclusive("app"), storage_lock(storage.root):
                manifest = _manifest(work, plan["version"])
                if manifest["sha256"] != plan["checksum"]:
                    raise ValueError("Изменился пакет.")
                _consume(database, raw)
                # Never execute an unpacked tree supplied by plan.json.
                staged = updates.unpack(work / manifest["filename"], manifest, work / "verified")
                safety = _snapshot(storage, storage.root.with_name(storage.root.name + "-safety"))
            switch(install, staged, database, work, safety=safety)
        message = "Обновление установлено. Предыдущая версия сохранена."
        result = 0
    except Exception:
        message = ("Обновление не завершено. Проверьте каталог программы, .previous и резервную копию "
                   "в папке с суффиксом -safety перед повторным запуском.")
        result = 1
        if sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(None, message, "Proficentr — обновление", 0x10)
    with (work / "result.txt").open("x", encoding="utf-8") as stream:
        stream.write(message)
    return result


def start_helper(staged: Path, database: Path, storage: Path, session, version: str) -> None:
    session.require(admin=True)
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        raise RuntimeError("Установка доступна в Windows-сборке из официального ZIP.")
    install = Path(sys.executable).resolve().parent
    if install == storage or install.is_relative_to(storage) or storage.is_relative_to(install):
        raise ValueError("Хранилище должно находиться вне папки программы.")
    if staged.parent.parent.parent != install.parent:
        raise ValueError("Неверный каталог подготовки обновления.")
    # Fail before shutting down if the directory is not user-writable. No elevation.
    work = staged.parent.parent
    helper = work / "ProficentrUpdater.exe"
    shutil.copyfile(install / "ProficentrUpdater.exe", helper)
    if database != Storage(settings.data_directory()).database_path:
        raise RuntimeError("Путь хранилища изменился. Перезапустите приложение.")
    path = authorize(session, work, install, database, os.getpid(), version)
    subprocess.Popen([str(helper), str(path)], cwd=work, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},  # nosec B603 # copied current executable.
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)


def work_directory() -> Path:
    if not getattr(sys, "frozen", False) or sys.platform != "win32":
        raise RuntimeError("Для установки используйте официальную Windows-сборку.")
    install = Path(sys.executable).resolve().parent
    if install.with_name(install.name + ".previous").exists():
        raise RuntimeError("Предыдущая версия сохранена рядом с программой. Проверьте и перенесите её перед новым обновлением.")
    try:
        work = install.parent / (".proficentr-update-" + uuid.uuid4().hex)
        work.mkdir()
        return work
    except OSError as error:
        raise RuntimeError("Распакуйте официальный ZIP в доступную вам папку, например %LOCALAPPDATA%\\Programs\\Proficentr. Хранилище данных оставьте на месте.") from error
