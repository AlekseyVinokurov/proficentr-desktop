"""Isolated catalog lifecycle and pre-approval migration."""
from dataclasses import replace
import secrets
import sqlite3

from docx import Document
import pytest
from PySide6.QtWidgets import QApplication

from proficentr import database
from proficentr.backups import Backups, verify
from proficentr.program_repository import ProgramRepository, DuplicateProgramError
from proficentr.programs import Program
from proficentr.services import prepare_storage
from proficentr.student_repository import StudentRepository
from proficentr.students import Student
from proficentr.training_repository import TrainingRepository
from proficentr.trainings import Training
from proficentr.ui.programs_page import ProgramsPage
from proficentr.ui.program_dialog import ProgramDialog
from test_issued_documents import pdf


@pytest.mark.parametrize("direction,kind", [("dpo", "dpo_upskilling"), ("dpo", "dpo_retraining"),
                                             ("po", "po_initial_training")])
def test_program_lifecycle(tmp_path, direction, kind):
    app = QApplication.instance() or QApplication([])
    storage = prepare_storage(tmp_path / "Учебный центр")
    password = secrets.token_urlsafe(24)
    with database.Database(storage.database_path) as db:
        session = db.access
        session.create("Первый", password, "admin")
        session.create("Второй", password, "employee")
        repo = ProgramRepository(db.connection)
        programs = Program(full_name="Пример", direction=direction, kind=kind, hours=36, qualification="Пример")
        draft = repo.save(programs)
        key = draft.id
        assert not draft.active and repo.status(draft) == "Черновик"
        with pytest.raises(DuplicateProgramError):
            repo.save(replace(programs, full_name="  ПРИМЕР "))
        with pytest.raises(ValueError):
            repo.set_active(key, True)
        with pytest.raises(ValueError):
            repo.approve(key, "2020-01-02", "1", "2020-01-01")
        with pytest.raises(ValueError):
            repo.approve(key, "2020-01-02", "1", "2020-01-03", "2019-12-31")
        doc = tmp_path / "Проверка.docx"
        Document().save(doc)
        file_id = repo.attach(key, doc)
        original = doc.read_bytes()
        second = Document()
        second.add_paragraph("Пример")
        second.save(doc)
        repo.attach(key, doc)
        repo.attach(key, pdf(tmp_path / "Пример.pdf"))
        assert len(repo.files(key)) == 3 and repo.read_file(file_id) == original
        approved = repo.approve(key, "2020-01-02", "1", "2020-01-03", "2020-03-31")
        with pytest.raises(ValueError):
            repo.attach(key, doc)
        with pytest.raises(ValueError):
            repo.save(replace(approved, hours=55), reason="Проверка")
        copy = repo.duplicate(key)
        with pytest.raises(ValueError, match="Совпадает"):
            repo.approve(copy.id, "2020-01-02", "2", "2020-01-03")
        session.login("Второй", password)
        assert repo.search(active=None) == [approved]
        page = ProgramsPage(repo)
        dialog = ProgramDialog(repo, approved)
        assert page.add_button.isHidden() and dialog.save_button.isHidden()
        dialog.deleteLater()
        page.deleteLater()
        app.processEvents()
        for action in [lambda: repo.save(programs), lambda: repo.set_active(key, False),
                       lambda: repo.duplicate(key), lambda: repo.archive(key), lambda: repo.attach(key, doc),
                       lambda: repo.approve(key, "2020-01-02", "2", "2020-01-03")]:
            with pytest.raises(PermissionError):
                action()
        with pytest.raises(sqlite3.DatabaseError):
            db.connection.execute("UPDATE programs SET active=0")
        db.connection.rollback()
        person = StudentRepository(db.connection).save(Student(surname="Примеров", first_name="Тест", birth_date="1990-01-01"))
        training = Training(student_id=person.id, program_id=key, start_date="2020-01-03", end_date="2020-04-30")
        records = TrainingRepository(db.connection)
        for day in ("2020-01-02", "2020-04-01"):
            with pytest.raises(ValueError, match="дату"):
                records.save(replace(training, start_date=day))
        enrolled = records.save(training)
        session.login("Первый", password)
        revision = repo.duplicate(key, revision=True)
        assert not revision.approval_date and not revision.active
        repo.save(replace(revision, hours=60), allow_duplicates=True, reason="Редакция")
        assert len(repo.history(key)) == 2
        repo.archive(key)
        with pytest.raises(ValueError):
            records.save(training)
        assert records.load(enrolled.id) == enrolled
        assert session.audit("program_revisions")
        copies = Backups(storage, session)
        snapshot = copies.run()
        relative, = db.connection.execute("SELECT relative_path FROM program_files WHERE id=?", (file_id,)).fetchone()
        (snapshot / relative).write_bytes(b"bad")
        with pytest.raises(ValueError):
            verify(snapshot)
        copies.restore(copies.run())
    with database.Database(storage.database_path) as db:
        db.access.login("Первый", password)
        assert ProgramRepository(db.connection).read_file(file_id) == original
        assert TrainingRepository(db.connection).load(enrolled.id) == enrolled


def test_upgrade_from_21_preserves_unconfirmed_program(tmp_path, monkeypatch):
    path = tmp_path / "before.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:21])
        with database.Database(path) as db:
            p = ProgramRepository(db.connection).save(Program(full_name="Архив", direction="dpo", kind="dpo_upskilling", hours=8))
    with database.Database(path) as db:
        db.access.create("Первый", secrets.token_urlsafe(24), "admin")
        repo = ProgramRepository(db.connection)
        assert repo.load(p.id) == p and repo.status(p) == "На проверке"
        assert not repo.eligible(p, "2020-01-01")
        assert repo.approve(p.id, "2020-01-01", "2", "2020-01-01").active
    with sqlite3.connect(next((tmp_path / "migration-backups").glob("*.sqlite3"))) as copy:
        assert copy.execute("SELECT MAX(version) FROM schema_migrations").fetchone() == (21,)
