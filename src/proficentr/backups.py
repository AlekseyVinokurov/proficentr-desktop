"""Verified local storage snapshots. No archive paths are used for extraction."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
from uuid import uuid4

from proficentr import settings
from proficentr.settings import validate_directory
from proficentr.storage import DIRECTORIES, Storage, backup_database

DATABASE = "database/proficentr.sqlite3"
MANIFEST = "snapshot.json"
REFERENCES = (
    *((name, "document_path", "document_sha256") for name in
      ("contracts", "enrollment_orders", "attestation_protocols", "completion_orders",
       "issued_documents", "issued_document_supplements")),
    *((name, "relative_path", "sha256") for name in
      ("program_files", "document_templates", "transfer_evidence", "frdo_templates", "frdo_packages", "working_template_generations")),
    ("admission_documents", "file_path", "sha256"),
    ("regulatory_versions", "pdf_path", "pdf_sha256"),
    ("regulatory_versions", "docx_path", "docx_sha256"),
    ("working_template_events", "background_path", "background_sha256"),
)


def _plain(path: Path):
    info = path.lstat()
    if (path.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))):
        raise ValueError("В копии или хранилище обнаружена ссылка или специальный файл.")


def _files(root: Path):
    _plain(root)
    for path in root.iterdir():
        _plain(path)
        if path.is_dir():
            yield from _files(path)
        else:
            yield path


def _digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _validate_database(root, hashes):
    from proficentr.database import MIGRATIONS
    path = root / DATABASE
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Нарушена целостность базы в резервной копии.")
        versions = [v for v, in db.execute("SELECT version FROM schema_migrations ORDER BY version")]
        if versions != list(range(1, len(MIGRATIONS) + 1)):
            raise ValueError("Для восстановления нужна совместимая версия программы.")
        if not db.execute("SELECT 1 FROM accounts WHERE role='admin' AND active=1").fetchone():
            raise ValueError("В резервной копии отсутствует активный администратор.")
        for table, column, checksum in REFERENCES:
            for relative, digest in db.execute(
                f"SELECT {column},{checksum} FROM {table} WHERE {column}<>''"  # nosec B608 # Fixed columns only.
            ):
                if hashes.get(relative) != digest:
                    raise ValueError(f"Отсутствует или повреждён файл реестра {table}.")
        for logo, in db.execute("SELECT logo_path FROM training_center WHERE logo_path<>''"):
            if logo not in hashes:
                raise ValueError("Отсутствует файл логотипа.")


def verify(root: Path):
    _plain(root)
    manifest = root / MANIFEST
    _plain(manifest)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("files"), dict)
            or not isinstance(data.get("settings"), dict) or not data["settings"].get("data_directory")):
        raise ValueError("Неизвестный формат резервной копии.")
    if {p.name for p in root.iterdir()} != {*DIRECTORIES, MANIFEST}:
        raise ValueError("Неверная структура резервной копии.")
    hashes = {}
    for name in DIRECTORIES:
        for file in _files(root / name):
            relative = file.relative_to(root).as_posix()
            if name == "database" and relative != DATABASE:
                raise ValueError("Посторонний файл базы в резервной копии.")
            hashes[relative] = _digest(file)
    if DATABASE not in hashes or hashes != data["files"]:
        raise ValueError("Состав или контрольные суммы резервной копии не совпадают.")
    _validate_database(root, hashes)
    return data


def _destination(storage, path):
    target = validate_directory(path)
    if target.is_relative_to(storage.root) or storage.root.is_relative_to(target):
        raise ValueError("Выберите отдельную папку вне хранилища.")
    return target


def _snapshot(storage, destination, prefix="safety"):
    """Hold the SQLite writer reservation across both the online copy and file capture."""
    destination = _destination(storage, destination)
    destination.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    output = destination / f"{prefix}-{now:%Y%m%dT%H%M%S%f}-{uuid4().hex}"
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        stage = Storage(Path(tmp) / "snapshot")
        stage.initialize()
        uri = storage.database_path.as_uri()
        _plain(storage.database_path)
        with closing(sqlite3.connect(uri + "?mode=rw", uri=True, timeout=10)) as guard:
            guard.execute("BEGIN IMMEDIATE")
            with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as source:
                backup_database(source, stage.database_path)
            hashes = {DATABASE: _digest(stage.database_path)}
            for name in DIRECTORIES[1:]:
                for file in _files(storage.root / name):
                    relative = file.relative_to(storage.root)
                    target = stage.root / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with file.open("rb") as src, target.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                        dst.flush()
                        os.fsync(dst.fileno())
                    hashes[relative.as_posix()] = _digest(file)
        with (stage.root / MANIFEST).open("x", encoding="utf-8") as stream:
            json.dump({"format": 1, "created": now.isoformat(), "files": hashes,
                       "settings": {"data_directory": str(storage.root)}}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        verify(stage.root)
        stage.root.rename(output)
    return output


class Backups:
    def __init__(self, storage, session):
        session.require()
        if Path(session.db.execute("PRAGMA database_list").fetchone()[2]).resolve() != storage.database_path:
            raise PermissionError("Сеанс открыт в другом хранилище.")
        self.storage = storage
        self.session = session

    def policy(self):
        self.session.require()
        row = self.session.db.execute(
            "SELECT destination,interval_hours,retention,last_success FROM backup_policy WHERE id=1").fetchone()
        return row or (str(self.storage.root.with_name(self.storage.root.name + "-backups")), 24, 7, "")

    def configure(self, path, hours, retention):
        self.session.require(admin=True)
        destination = _destination(self.storage, Path(path))
        if not 0 <= hours <= 720 or not 1 <= retention <= 365:
            raise ValueError("Проверьте интервал и количество копий.")
        with self.session.db as db:
            db.execute("""INSERT INTO backup_policy(id,destination,interval_hours,retention) VALUES(1,?,?,?)
                ON CONFLICT(id) DO UPDATE SET destination=excluded.destination, interval_hours=excluded.interval_hours,
                retention=excluded.retention,last_success=CASE WHEN destination=excluded.destination THEN last_success ELSE '' END""",
                       (str(destination), hours, retention))

    def run(self, *, automatic=False):
        self.session.require(admin=not automatic)
        folder, interval, keep, last = self.policy()
        if automatic and (not interval or last and
                (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() < interval * 3600):
            return None
        # Stable random database identity prevents retention crossing independent installations.
        with self.session._trusted():
            identity = self.session.db.execute("SELECT identity FROM storage_identity").fetchone()[0]
        if not re.fullmatch("[a-f0-9]{32}", identity):
            raise ValueError("Не удалось проверить идентификатор хранилища.")
        prefix = "proficentr-" + identity
        target = _snapshot(self.storage, Path(folder), prefix)
        with self.session._write():
            self.session.db.execute("""INSERT INTO backup_policy VALUES(1,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET last_success=excluded.last_success""",
                (folder, interval, keep, datetime.now(timezone.utc).isoformat()))
            self.session._event("Резервирование", "storage", target.name)
        old = sorted(p for p in target.parent.glob(prefix + "-*") if p != target
                     and re.fullmatch(re.escape(prefix) + r"-[0-9]{8}T[0-9]{12}-[a-f0-9]{32}", p.name))
        for path in old[:max(0, len(old) + 1 - keep)]:
            verify(path)
            with closing(sqlite3.connect((path / DATABASE).as_uri() + "?mode=ro&immutable=1", uri=True)) as copy:
                if copy.execute("SELECT identity FROM storage_identity").fetchone() != (identity,):
                    raise ValueError("Посторонняя копия в каталоге хранения.")
            shutil.rmtree(path)
        return target

    def restore(self, source: Path):
        """Called under the application's storage lease. Success closes the live connection."""
        self.session.require(admin=True)
        if not getattr(self.session, "storage_locked", False):
            from proficentr.instance import storage_lock
            with storage_lock(self.storage.root):
                return self._restore(source)
        return self._restore(source)

    def _restore(self, source):
        source = Path(source).absolute()
        _destination(self.storage, source)
        original = verify(source)
        with self.session._trusted():
            identity = self.session.db.execute("SELECT identity FROM storage_identity").fetchone()
            schema = "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
            expected = self.session.db.execute(schema).fetchall()
        with closing(sqlite3.connect((source / DATABASE).as_uri() + "?mode=ro&immutable=1", uri=True)) as copy:
            if copy.execute(schema).fetchall() != expected:
                raise ValueError("Структура базы или защита записей в копии изменена.")
            if copy.execute("SELECT identity FROM storage_identity").fetchone() != identity:
                raise ValueError("Копия принадлежит другому хранилищу.")
        root = self.storage.root
        previous = root.with_name(root.name + ".before-" + uuid4().hex)
        with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
            stage = Path(tmp) / "restore"
            shutil.copytree(source, stage, symlinks=True)
            if verify(stage) != original:
                raise ValueError("Копия изменилась во время проверки.")
            (stage / MANIFEST).unlink()
            config = settings.config_file()
            if config.parent == root and config.is_file():
                _plain(config)
                shutil.copyfile(config, stage / config.name)
            user = self.session.require(admin=True)
            with closing(sqlite3.connect(stage / DATABASE)) as restored, restored:
                actor = restored.execute("SELECT id FROM accounts WHERE login_key=?", (user.login.casefold(),)).fetchone()
                if actor:
                    restored.execute("""INSERT INTO audit_events(actor,operation,entity,entity_id,changes)
                        VALUES(?, 'Восстановление', 'storage', ?, '{}')""", (actor[0], previous.name))
                restored.execute("DELETE FROM update_permits")
            _validate_database(stage, original["files"])
            self.session.event("Начало восстановления", key=previous.name)
            _snapshot(self.storage, root.with_name(root.name + "-safety"))
            self.session.require(admin=True)
            self.session.db.close()
            root.rename(previous)
            try:
                stage.rename(root)
                self.storage.require_available()
                _validate_database(root, original["files"])
            except BaseException:
                if root.exists():
                    root.rename(stage)
                previous.rename(root)
                raise
        return previous
