"""Signed update handoff and rollback before the new process admits users."""
from contextlib import closing, ExitStack
import hashlib
import sqlite3
import tempfile

from proficentr import settings, updates
from proficentr.backups import _digest, _files, _snapshot, _validate_database, verify, DATABASE
from proficentr.storage import DIRECTORIES, Storage

import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess  # nosec B404 # explicit signed onedir executable paths, no shell.
import sys
import time
from traceback import walk_tb
import uuid


ROLLBACK_VERIFIED = "Прежняя версия, база и файлы хранилища восстановлены и проверены."


class UpdateRolledBack(RuntimeError):
    """Only raised after both the application and storage have been verified."""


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
    # Both children are independent frozen applications, not workers of the onefile helper.
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    probe = subprocess.run(  # nosec B603 # executable from verified staged package.
        [str(staged / "Proficentr.exe"), "--update-probe", str(database)], env=env, timeout=120, check=False)
    if probe.returncode:
        raise RuntimeError("Пробный запуск или проверка миграций не прошли.")
    ready = work / "ready"
    ready.unlink(missing_ok=True)
    if (work / "accepted").exists():
        raise RuntimeError("Каталог обновления уже использован.")
    process = None
    launch_attempted = False
    original = install.stat()
    executable = install / "Proficentr.exe"
    digest = _digest(executable) if executable.exists() else None
    install.rename(previous)
    try:
        staged.rename(install)
        launch_attempted = True
        process = launch([str(install / "Proficentr.exe"), "--update-ready", str(ready)], cwd=install, env=env)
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
        try:
            if install.exists():
                install.rename(work / "failed-version")
            previous.rename(install)
            if not os.path.samestat(original, install.stat()) or (digest and _digest(executable) != digest):
                raise RuntimeError("Не удалось проверить прежнюю версию программы.")
        finally:
            # Even a failed executable rename must not strand a migrated database.
            if safety and launch_attempted:
                from proficentr.instance import storage_lock
                with storage_lock(database.parent.parent):
                    rollback_database(database, safety)
        if safety and launch_attempted:
            raise UpdateRolledBack("Новая версия не подтвердила запуск. " + ROLLBACK_VERIFIED)
        raise


def _matches(root: Path, name: str, hashes: dict[str, str]) -> bool:
    if not (root / name).exists():
        return False
    actual = {file.relative_to(root).as_posix(): _digest(file) for file in _files(root / name)}
    return actual == {key: value for key, value in hashes.items() if key.startswith(name + "/")}


def rollback_database(database: Path, safety: Path) -> None:
    """Restore under the storage lease, after the failed process has exited."""
    root = database.parent.parent
    metadata = verify(safety)
    if root / DATABASE != database or Path(metadata["settings"]["data_directory"]) != root:
        raise ValueError("Копия не соответствует хранилищу обновления.")
    hashes = metadata["files"]
    # Never overlay the snapshot with WAL, SHM or a journal from the failed migration.
    changed = ["database"] + [name for name in DIRECTORIES[1:] if not _matches(root, name, hashes)]
    failed = root / ("database.failed-" + uuid.uuid4().hex)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        for name in changed:
            shutil.copytree(safety / name, stage / name, symlinks=True)
            if not _matches(stage, name, hashes):
                raise ValueError("Ошибка проверки файлов перед откатом.")
        failed.mkdir()
        with ExitStack() as undo:
            for name in changed:
                current = root / name
                if current.exists():
                    current.rename(failed / name)
                    undo.callback((failed / name).rename, current)
                (stage / name).rename(current)
                undo.callback(current.rename, stage / name)
            if not all(_matches(root, name, hashes) for name in DIRECTORIES):
                raise ValueError("После отката не совпадают контрольные суммы файлов.")
            _validate_database(root, hashes)
            backups = failed / "database" / "migration-backups"
            if backups.is_dir():
                backups.rename(database.parent / backups.name)
            undo.pop_all()


def _restart_work(ready: Path) -> Path:
    work = ready.parent.resolve(strict=True)
    if (not getattr(sys, "frozen", False) or ready.name != "ready"
            or not ready.parent.name.startswith(".proficentr-update-")
            or work != ready.parent.parent.resolve(strict=True) / ready.parent.name
            or work.parent != Path(sys.executable).resolve(strict=True).parent.parent):
        raise RuntimeError("Недопустимый запрос перезапуска.")
    return work


def _planned_install(value: str) -> Path:
    install = Path(value)
    if not install.is_absolute():
        raise RuntimeError("Не указан абсолютный путь установки.")
    return install.resolve(strict=True)


def validate_restart(ready: Path) -> None:
    work = _restart_work(ready)
    if ready.exists() or (work / "accepted").exists():
        raise RuntimeError("Недопустимый запрос перезапуска.")
    plan = json.loads((work / "plan.json").read_bytes())
    if _planned_install(plan["install"]) != Path(sys.executable).resolve(strict=True).parent:
        raise RuntimeError("Каталог программы не соответствует плану обновления.")
    if plan["version"] != updates.VERSION:
        raise RuntimeError("Версия не соответствует плану обновления.")
    if Path(plan["database"]) != Storage(settings.data_directory()).database_path:
        raise RuntimeError("Хранилище не соответствует плану обновления.")


def record_restart_failure(ready: Path, stage: str, error: Exception) -> int:
    """Windowed executables have no reliable stderr. Never log exception text or local values."""
    location = "unknown:0"
    for frame, line in walk_tb(error.__traceback__):
        if frame.f_code is acknowledge.__code__:
            stage = "acknowledge"
        location = f"{frame.f_code.co_name}:{line}"
    try:
        with (_restart_work(ready) / "restart-error.txt").open("x", encoding="ascii") as stream:
            stream.write(f"{stage} {type(error).__name__} {location}")
    except (OSError, RuntimeError, ValueError):
        return 2
    return 1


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
    database = database.resolve(strict=True)
    if database != Path(session.db.execute("PRAGMA database_list").fetchone()[2]).resolve(strict=True):
        raise ValueError("Изменилось хранилище.")
    plan = dict(pid=pid, install=str(install.resolve(strict=True)), database=str(database), version=version,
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
        install = _planned_install(plan["install"])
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
    except Exception as error:
        message = ("Обновление не завершено. Проверьте каталог программы, .previous и резервную копию "
                   "в папке с суффиксом -safety перед повторным запуском.")
        if isinstance(error, UpdateRolledBack):
            message = str(error)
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
