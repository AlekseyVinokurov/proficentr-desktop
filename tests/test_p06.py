"""Isolated local accounts, WAL snapshots and signed update handoff."""
from dataclasses import replace
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from proficentr import settings, updater, updates
from proficentr.backups import Backups, verify
from proficentr.database import Database, MIGRATIONS
from proficentr.frdo_templates import FrdoTemplateRepository
from proficentr.organization import TrainingCenterRepository, TrainingCenter
from proficentr.services import prepare_storage, open_database
from proficentr.storage import relocate_storage
from proficentr.student_repository import StudentRepository
from proficentr.students import Student
from proficentr.ui.main_window import MainWindow
from test_updates import signed, package, manifest


@pytest.fixture
def store(tmp_path):
    storage = prepare_storage(tmp_path / "local")
    with open_database(storage) as db:
        db.connection.execute("PRAGMA journal_mode=WAL")
        session = db.access
        password = secrets.token_urlsafe(24)
        admin = session.create("Управление", password, "admin")
        employee = session.create("Оператор", password, "employee")
        yield SimpleNamespace(storage=storage, db=db, session=session, admin=admin, employee=employee,
                              password=password, backups=Backups(storage, session), folder=tmp_path / "copies")


def test_accounts_session_reset_and_immutable_history(store):
    s = store.session
    with pytest.raises(ValueError):
        s.set_active(store.admin, False)
    with pytest.raises(ValueError):
        s.create("Другой", "x", "employee")
    with pytest.raises(ValueError):
        s.create("оператор", store.password, "admin")
    s.lock()
    with pytest.raises(sqlite3.DatabaseError):
        s.db.execute("SELECT * FROM students")
    with pytest.raises(ValueError):
        s.login("Управление", "wrong")
    s.login("оператор", store.password)
    with pytest.raises(PermissionError):
        s.create("Второй", store.password, "admin")
    with pytest.raises(PermissionError):
        s.audit()
    with pytest.raises(PermissionError):
        s.password(store.admin, store.password)
    new = secrets.token_urlsafe(20)
    s.password(store.employee, new, store.password)
    with pytest.raises(ValueError):
        s.login("оператор", store.password)
    s.login("Оператор", new)
    s.login("Управление", store.password)
    s.password(store.employee, store.password)
    s.set_active(store.employee, False)
    with pytest.raises(ValueError):
        s.login("Оператор", store.password)
    s.login("Управление", store.password)
    s.set_active(store.employee, True)
    assert store.password not in str(s.audit()) and new not in str(s.audit())
    for sql in ("DELETE FROM audit_events", "UPDATE audit_events SET entity='changed'", "DELETE FROM accounts"):
        with pytest.raises(sqlite3.DatabaseError):
            s.db.execute(sql)
    with open_database(store.storage) as other:
        with pytest.raises(sqlite3.DatabaseError):
            other.connection.execute("SELECT * FROM accounts")
        other.access.login("Оператор", store.password)


def test_employee_services_and_audited_correction(store):
    s = store.session
    s.login("Оператор", store.password)
    for operation in (lambda: store.backups.configure(store.folder, 1, 2), store.backups.run,
                      lambda: store.backups.restore(store.folder),
                      lambda: TrainingCenterRepository(s.db, store.storage).save(TrainingCenter()),
                      lambda: relocate_storage(store.storage, s.db, store.folder),
                      lambda: FrdoTemplateRepository(s.db, store.storage).register(store.folder, "dpo")):
        with pytest.raises(PermissionError):
            operation()
    repo = StudentRepository(s.db)
    student = repo.save(Student(surname="Вымышленный", first_name="Иван", birth_date="1990-01-01"))
    with pytest.raises(ValueError, match="причину"):
        repo.save(replace(student, first_name="Игорь"))
    repo.save(replace(student, first_name="Игорь"), reason="Исправление опечатки")
    s.login("Управление", store.password)
    rows = s.audit("опечатки", "Оператор", "UPDATE")
    assert len(rows) == 1 and rows[0][3:5] == ("students", str(student.id))
    assert "first_name" in rows[0][5] and "Игорь" not in str(rows)


def test_backup_wal_retention_integrity_and_restore(store):
    b = store.backups
    b.configure(store.folder, 24, 1)
    file = store.storage.root / "attachments" / "example.txt"
    file.write_bytes(b"original")
    for name in ("documents", "organization", "templates", "exports"):
        (store.storage.root / name / "synthetic").write_bytes(b"data")
    repo = StudentRepository(store.session.db)
    person = repo.save(Student(surname="Тестов", first_name="Иван", birth_date="1990-01-01"))
    first = b.run()
    assert verify(first)["files"]["templates/synthetic"]
    assert b.run(automatic=True) is None
    second = b.run()
    assert not first.exists() and b.policy()[3]
    file.write_bytes(b"new")
    repo.save(replace(person, surname="Тестович"), reason="Опечатка")
    previous = b.restore(second)
    assert (previous / "attachments" / "example.txt").read_bytes() == b"new"
    assert file.read_bytes() == b"original"
    with open_database(store.storage) as db:
        db.access.login("Управление", store.password)
        assert StudentRepository(db.connection).load(person.id).surname == "Тестов"
    assert len(list(store.storage.root.with_name("local-safety").iterdir())) == 1


def test_corruption_and_failed_restore_leave_live_files(store, monkeypatch):
    b = store.backups
    b.configure(store.folder, 2, 1)
    path = store.storage.root / "documents" / "example"
    path.write_bytes(b"good")
    backup = b.run()
    saved = backup / "documents" / path.name
    saved.write_bytes(b"bad")
    with pytest.raises(ValueError, match="суммы"):
        b.restore(backup)
    assert path.read_bytes() == b"good"
    saved.write_bytes(b"good")
    path.write_bytes(b"changed")
    rename = Path.rename

    def fail_publish(self, destination):
        if self.name == "restore":
            raise OSError("Synthetic failure")
        return rename(self, destination)

    monkeypatch.setattr(Path, "rename", fail_publish)
    with pytest.raises(OSError, match="Synthetic"):
        b.restore(backup)
    assert path.read_bytes() == b"changed"
    assert verify(backup)


def test_update_permit_signature_and_migration_rollback(store, signed, tmp_path, monkeypatch):
    work = tmp_path / ".proficentr-update-test"
    work.mkdir()
    archive = package(work)
    details = dict(manifest(archive), schema=len(MIGRATIONS))
    raw = json.dumps(details).encode()
    (work / "manifest.json").write_bytes(raw)
    (work / "manifest.sig").write_bytes(signed.sign(raw))
    install = tmp_path / "app"
    install.mkdir()
    (install / "old").touch()
    (install / "Proficentr.exe").write_bytes(b"old executable")
    db = store.storage.database_path
    store.session.login("Оператор", store.password)
    with pytest.raises(PermissionError):
        updater.authorize(store.session, work, install, db, 1, details["version"])
    store.session.login("Управление", store.password)
    plan = updater.authorize(store.session, work, work / ".." / install.name, db, 1, details["version"])
    authorized = json.loads(plan.read_bytes())
    assert authorized["install"] == str(install.resolve(strict=True))
    assert authorized["database"] == str(db.resolve(strict=True))
    store.db.close()
    with pytest.raises(PermissionError):
        updater._consume(db, plan.read_bytes() + b" ")
    updater._consume(db, plan.read_bytes())
    with pytest.raises(PermissionError):
        updater._consume(db, plan.read_bytes())
    attachment = store.storage.root / "attachments" / "example.docx"
    attachment.write_bytes(b"original attachment")
    safety = updater._snapshot(store.storage, tmp_path / "safety")
    staged = updates.unpack(archive, details, work / "verified")
    monkeypatch.setattr(updater.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=0))

    def fail_start(*args, **kwargs):
        connection = sqlite3.connect(db)
        with connection:
            connection.execute("CREATE TABLE bad_migration(id INTEGER)")
        connection.close()
        attachment.write_bytes(b"changed during startup")
        return SimpleNamespace(poll=lambda: 1)

    with pytest.raises(RuntimeError, match="подтвердила"):
        updater.switch(install, staged, db, work, launch=fail_start, safety=safety)
    assert (install / "old").exists()
    assert (install / "Proficentr.exe").read_bytes() == b"old executable"
    assert attachment.read_bytes() == b"original attachment"
    with Database(db) as restored:
        restored.access.login("Управление", store.password)
        assert not restored.connection.execute("SELECT 1 FROM sqlite_master WHERE name='bad_migration'").fetchone()


def test_employee_navigation_and_role_controls(store):
    app = QApplication.instance() or QApplication([])
    store.session.login("Оператор", store.password)
    window = MainWindow(store.db.path, store.storage, store.db)
    window.show()
    app.processEvents()
    settings = window.settings_page
    assert not settings.tabs.isTabVisible(0)
    assert not settings.templates_page.isEnabled()
    assert not settings.working_templates_page.library.can_manage()
    assert window.groups_page.isEnabled()
    assert not settings.about_page.install.isEnabled()
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_v20_trial_backup_and_secure_bootstrap(tmp_path, monkeypatch):
    import proficentr.database as module
    path = tmp_path / "previous.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(module, "MIGRATIONS", MIGRATIONS[:20])
        with Database(path) as db, db.connection:
            db.connection.execute("INSERT INTO training_center(id,full_name) VALUES(1,'Synthetic')")
    with Database(path) as db:
        assert not db.access.initialized
        with pytest.raises(sqlite3.DatabaseError):
            db.connection.execute("SELECT * FROM training_center")
        with pytest.raises(ValueError):
            db.access.create("Оператор", secrets.token_urlsafe(16), "employee")
        db.access.create("Первый", secrets.token_urlsafe(16), "admin")
        assert db.connection.execute("SELECT full_name FROM training_center").fetchone() == ("Synthetic",)
    backup, = (tmp_path / "migration-backups").glob("*.sqlite3")
    with sqlite3.connect(backup) as old:
        assert old.execute("SELECT max(version) FROM schema_migrations").fetchone() == (20,)


@pytest.mark.parametrize("field", ["draft", "prerelease"])
def test_skip_unpublished_releases(field, tmp_path, monkeypatch):
    def download(url, destination, limit):
        destination.write_text(json.dumps({field: True, "tag_name": "v9.0.0"}))
    monkeypatch.setattr(updates, "download", download)
    assert updates.release_info(tmp_path) is None


def test_storage_lease_and_no_link_traversal(store, tmp_path):
    from proficentr.instance import storage_lock
    b = store.backups
    b.configure(store.folder, 24, 1)
    original = b.run()
    with storage_lock(store.storage.root), pytest.raises(RuntimeError, match="занято"):
        b.restore(original)
    target = tmp_path / "other"
    target.write_text("fictional")
    try:
        (store.storage.root / "documents" / "link").symlink_to(target)
    except OSError:
        pytest.skip("Symbolic links unavailable")
    with pytest.raises(ValueError, match="ссылка"):
        b.run()
    assert verify(original)
    assert target.read_text() == "fictional"


def test_login_dialog_and_employee_update_notice(store, monkeypatch):
    from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLineEdit
    from proficentr.ui.security import credentials

    app = QApplication.instance() or QApplication([])
    store.session.lock()

    def submit(dialog):
        fields = dialog.findChildren(QLineEdit)
        fields[0].setText("Оператор")
        for field in fields[1:]:
            assert field.echoMode() == QLineEdit.EchoMode.Password
            field.setText(store.password)
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
        return dialog.result()

    monkeypatch.setattr(QDialog, "exec", submit)
    assert credentials(store.session)
    window = MainWindow(store.db.path, store.storage, store.db)
    window.show()
    page = window.settings_page.about_page
    page._checked({"version": "9.0.0", "notes": "<b>synthetic</b>"})
    page._finished()
    app.processEvents()
    assert page.banner.isVisible() and "9.0.0" in page.notice.text()
    assert not page.install.isEnabled() and not page.update_button.isEnabled()
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_background_download_progress_and_helper_second_check(signed, tmp_path, monkeypatch):
    from cryptography.exceptions import InvalidSignature
    archive = package(tmp_path)
    details = manifest(archive)
    raw = json.dumps(details).encode()
    signature = signed.sign(raw)
    files = {"manifest.json": raw, "manifest.sig": signature, details["filename"]: archive.read_bytes()}
    progress = []

    def fetch(url, destination, limit, *, progress=None):
        destination.write_bytes(files[url])
        if progress:
            progress(100)

    monkeypatch.setattr(updates, "download", fetch)
    info = {"version": details["version"], "assets": {name: name for name in files}}
    staged = updates.prepare_release(info, tmp_path, progress=progress.append)
    assert (staged / "Proficentr.exe").is_file() and progress == [100]
    assert updater._manifest(tmp_path, info["version"]) == details
    (tmp_path / "manifest.sig").write_bytes(bytes(64))
    with pytest.raises(InvalidSignature):
        updater._manifest(tmp_path, info["version"])


def test_restore_preserves_local_windows_configuration(store, monkeypatch):
    root = store.storage.root
    config = root / "settings.json"
    monkeypatch.setattr(settings, "config_file", lambda: config)
    settings.save_directory(root)
    original = config.read_bytes()
    store.backups.configure(store.folder, 24, 1)
    store.backups.restore(store.backups.run())
    assert settings.configured_directory() == root
    assert config.read_bytes() == original


def test_rollback_captures_committed_wal_and_isolates_failed_wal(store, tmp_path):
    path = store.storage.database_path
    wal = Path(str(path) + "-wal")
    with store.db.connection as db:
        db.execute("INSERT INTO training_center(id,full_name) VALUES(1,'Synthetic center')")
    assert wal.stat().st_size > 32
    snapshot = updater._snapshot(store.storage, tmp_path / "safety")
    store.db.close()
    # A terminated child leaves committed migration frames without a clean checkpoint.
    child = subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA journal_mode=WAL").fetchone()
db.execute("BEGIN IMMEDIATE")
db.execute("CREATE TABLE failed_migration(id INTEGER)")
db.execute("UPDATE training_center SET full_name='Changed'")
db.commit()
os._exit(23)
""", str(path)], timeout=15)
    assert child.returncode == 23 and wal.stat().st_size > 32
    updater.rollback_database(path, snapshot)
    assert not wal.exists() and not Path(str(path) + "-shm").exists()
    with Database(path) as restored:
        restored.access.login("Управление", store.password)
        assert restored.connection.execute("SELECT full_name FROM training_center").fetchone() == ("Synthetic center",)
        assert not restored.connection.execute("SELECT 1 FROM sqlite_master WHERE name='failed_migration'").fetchone()


def test_rollback_reverts_swap_on_failed_live_verification(store, tmp_path, monkeypatch):
    path = store.storage.database_path
    attachment = store.storage.root / "attachments" / "sample.txt"
    attachment.write_bytes(b"before")
    snapshot = updater._snapshot(store.storage, tmp_path / "safety")
    attachment.write_bytes(b"later")
    store.db.close()
    before = path.read_bytes()

    def reject(root, hashes):
        assert root == store.storage.root and attachment.read_bytes() == b"before"
        raise ValueError("Failed integrity check")

    monkeypatch.setattr(updater, "_validate_database", reject)
    with pytest.raises(ValueError, match="Failed integrity check"):
        updater.rollback_database(path, snapshot)
    assert path.read_bytes() == before and attachment.read_bytes() == b"later"
    assert verify(snapshot)["files"]
