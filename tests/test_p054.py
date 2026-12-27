"""End-to-end checks use fictional learners and optional local reference books."""
from dataclasses import replace
from datetime import date
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook
import pytest

from test_contracts import records, draft as contract_draft, register as register_contract
from test_frdo_export import ready, selection, create
from test_frdo_preparation import changes, save
from test_issued_documents import complete, draft, register
from proficentr.document_workflow import DocumentWorkflow
from proficentr.frdo_export import FrdoExportRepository, PreviousExportError
from proficentr.frdo_templates import FrdoError, inspect_template
from proficentr.frdo_submission import FrdoSubmissionRepository
from proficentr.program_repository import ProgramRepository


@pytest.mark.parametrize("direction,kind", [
    ("dpo", "dpo_upskilling"), ("dpo", "dpo_retraining"), ("po", "po_initial_training"),
])
def test_reference_export(records, direction, kind):
    source = Path(__file__).resolve().parents[1] / "references" / "frdo" / f"{direction}_template.xlsx"
    if not source.exists():
        pytest.skip(f"Local {direction} reference unavailable")
    r = records
    with r.db.connection:
        r.db.connection.execute("UPDATE training_center SET ogrn='1000000000000',kpp='000000001' WHERE id=1")
    if kind != r.program.kind:
        r.program = ProgramRepository(r.db.connection).save(replace(
            r.program, id=None, full_name="Учебная программа", direction=direction, kind=kind, hours=250))
        r.group = r.trainings.save_group(replace(r.group, program_id=r.program.id), change_program=True)
    r.template(variant=direction)
    contract = register_contract(r, contract_draft(r, contract_date="2020-01-01"))
    complete(r, direction, kind)
    r.document = register(r, draft(r, blank_series="ТЕСТ", blank_number="000001", document_date="2025-11-01"))
    r.exports = FrdoExportRepository(r.db.connection, r.storage)
    r.frdo = r.exports.preparation
    original = source.read_bytes()
    before = inspect_template(original, direction)
    r.frdo.templates.register(source, direction)
    with pytest.raises(FrdoError, match="Исправьте"):
        selection(r)
    edits = changes(r)
    if direction == "po":
        edits["training"]["po_profession"] = before.dictionaries["L"][0]
    review = save(r, **edits)
    assert review.ready, review.messages()
    package = create(r)
    data = r.exports.file(package.id).read_bytes()
    after = inspect_template(data, direction)
    assert before.dictionaries == after.dictionaries
    assert [part for part in before.ooxml if before.ooxml[part] != after.ooxml[part]] == ["xl/worksheets/sheet1.xml"]
    book = load_workbook(BytesIO(data))
    template = load_workbook(BytesIO(original))
    try:
        sheet = book["Шаблон"]
        assert sheet["G2"].value == "000001" and sheet["I2"].value == r.document.number
        assert sheet["J2"].value == review.values["J"]
        assert sheet["AN2" if direction == "dpo" else "AI2"].value is None
        assert [c.style_id for c in sheet[2]] == [c.style_id for c in template["Шаблон"][2]]
        assert sheet.data_validations == template["Шаблон"].data_validations
    finally:
        book.close()
        template.close()
    assert source.read_bytes() == original
    items = DocumentWorkflow(r.db.connection, r.storage).review(r.document.training_id)
    assert next(item for item in items if item.key == "frdo").status == "prepared"
    assert next(item for item in items if item.key == "contract").complete
    assert contract.number


def evidence(repo, package, key, state):
    repo.record(package.id, [key], state=state, event_date=date.today().isoformat(),
                reference="Тест " + state, responsible="Вымышленный оператор")


def test_rejection_correction_and_accepted_snapshot(ready):
    r = ready
    repo = FrdoSubmissionRepository(r.exports)
    first = create(r)
    key = r.document.id
    original = r.exports.file(first.id).read_bytes()
    evidence(repo, first, key, "sent")
    save(r, training={"funding": "Местный бюджет"})
    with pytest.raises(FrdoError, match="ответ"):
        r.exports.create(selection(r), allow_reexport=True)
    evidence(repo, first, key, "rejected")
    with pytest.raises(PreviousExportError, match="исправления к пакету"):
        create(r)
    corrected = r.exports.create(selection(r), allow_reexport=True)[0]
    assert create(r) == corrected and corrected.sha256 != first.sha256
    assert repo.state(first.id, key) == "rejected"
    assert repo.state(corrected.id, key) == "prepared"
    with pytest.raises(FrdoError, match="действует"):
        repo.record(first.id, [key], state="sent", event_date=date.today().isoformat(),
                    reference="Другая отправка", responsible="Тест")
    evidence(repo, corrected, key, "sent")
    evidence(repo, corrected, key, "accepted")
    save(r, training={"form": "Заочная"})
    with pytest.raises(FrdoError, match="принят"):
        r.exports.create(selection(r), allow_reexport=True)
    save(r, training={"form": "Очная", "funding": "Платное обучение"})
    with pytest.raises(FrdoError, match="прежней версией"):
        create(r)
    assert len(r.exports.packages()) == 2
    assert sha256(original).hexdigest() == first.sha256
    assert r.exports.file(first.id).read_bytes() == original
    assert repo.state(corrected.id, key) == "accepted"


def test_edits_outside_export_do_not_correct_rejected_row(ready):
    r = ready
    repo = FrdoSubmissionRepository(r.exports)
    first = create(r)
    for state in ("sent", "rejected"):
        evidence(repo, first, r.document.id, state)
    r.students.save(replace(r.students.load(r.first.id), phone="1000000"))
    with pytest.raises(FrdoError, match="не изменилась"):
        r.exports.create(selection(r), allow_reexport=True)
    assert r.exports.packages() == [first]


def test_corporate_sheet_uses_admission_contract_and_learner(records, tmp_path, monkeypatch):
    from docx import Document
    from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton
    from proficentr.admission import AdmissionRepository
    from proficentr.approved_documents import import_set
    from proficentr.counterparties import Counterparty
    from proficentr.counterparty_repository import CounterpartyRepository
    from proficentr.ui.admission_page import AdmissionPage
    from proficentr.ui.working_templates_page import WorkingDocumentDialog

    app = QApplication.instance() or QApplication([])
    r = records
    source = tmp_path / "synthetic"
    source.mkdir()
    doc = Document()
    doc.add_paragraph("Synthetic {{contract_number}}")
    doc.save(source / "Договор_с_юридическим_лицом.docx")
    import_set(r.db.connection, r.storage, source)
    customer = CounterpartyRepository(r.db.connection).save(Counterparty(kind="legal_entity", full_name="Тест"))
    contract = register_contract(r, contract_draft(r, ids=[t.id for t in r.members],
                                 customer_type="legal_entity", counterparty_id=customer.id))
    page = AdmissionPage(AdmissionRepository(r.db.connection, r.storage))
    page.open_training(r.members[1].id)
    button = next(b for b in page.workspace.findChildren(QPushButton) if b.text() == "Подготовить лист")
    notices = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: notices.append(args[-1]))
    button.click()
    assert "Нет активного индивидуального листа" in notices[0]
    doc = Document()
    doc.add_paragraph("Synthetic sheet {{student_full_name}} {{contract_number}}")
    doc.save(source / "Приложение_2_Тест.docx")
    import_set(r.db.connection, r.storage, source)
    dialogs = []
    monkeypatch.setattr(WorkingDocumentDialog, "exec", lambda dialog: dialogs.append(dialog))
    button.click()
    assert len(dialogs) == 1
    dialog = dialogs[0]
    assert dialog.record.currentData() == ("contract_student", (contract.id, r.members[1].id))
    assert not dialog.record.isEnabled()
    assert dialog.original["student"]["full_name"] == r.second.full_name
    assert not page.repository.review(r.members[1].id).ready
    page.close()
    app.processEvents()


def test_batch_and_operator_history(ready):
    from PySide6.QtWidgets import QApplication
    from test_frdo_export import second_ready
    from proficentr.ui.frdo_preparation_page import FrdoPreparationPage
    from proficentr.ui.frdo_submission_dialog import FrdoSubmissionDialog

    app = QApplication.instance() or QApplication([])
    r = ready
    second = second_ready(r)
    selected = r.exports.select([r.review, r.frdo.review(second.id)])
    package = r.exports.create(selected)[0]
    assert package.row_count == 2
    repo = FrdoSubmissionRepository(r.exports)
    evidence(repo, package, r.document.id, "sent")
    evidence(repo, package, r.document.id, "accepted")
    evidence(repo, package, second.id, "sent")
    evidence(repo, package, second.id, "rejected")
    dialog = FrdoSubmissionDialog(r.exports, package.id)
    assert "Тест accepted" in dialog.history.toPlainText()
    dialog.records.setCurrentRow(1)
    assert "Тест rejected" in dialog.history.toPlainText()
    dialog.close()
    page = FrdoPreparationPage(r.frdo)
    page.start.setDate(date(2026, 11, 1))
    page.end.setDate(date(2026, 11, 30))
    page.refresh()
    page.select_ready()
    assert not page.selected_records() and not page.export_button.isEnabled()
    page.next_button.click()
    assert [row.document_id for row in page.selected_records()] == [second.id]
    assert "Тест rejected" in page.errors.toPlainText()
    assert not page.export_button.isEnabled()
    changed = r.frdo.save_details(second.id, training={"form": "Заочная"},
                                  expected_signature=r.frdo.review(second.id).signature)
    with pytest.raises(FrdoError, match="принят"):
        r.exports.create(r.exports.select([r.review, changed]), allow_reexport=True)
    page.refresh()
    page.select_ready()
    assert [row.document_id for row in page.selected_records()] == [second.id]
    assert page.export_button.isEnabled() and "Вне выбора: 1" in page.errors.toPlainText()
    assert r.exports.packages() == [package]
    page.close()
    app.processEvents()


def test_overview_resumes_selected_draft_without_creating_records(records, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from proficentr.ui.document_requirements_dialog import DocumentRequirementsDialog
    from proficentr.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    r = records
    draft = contract_draft(r, ids=[r.members[1].id])
    window = MainWindow(r.db.path, r.storage, r.db)
    calls = []
    monkeypatch.setattr(window.contracts_page, "open_card", lambda key: calls.append(key))
    before = r.db.connection.total_changes
    dialog = DocumentRequirementsDialog(r.db.connection, r.storage, r.members[1].id,
                                        on_action=window._open_workflow_action)
    index = next(i for i, item in enumerate(dialog.requirements) if item.key == "contract")
    item = dialog.requirements[index]
    assert item.status == "draft" and item.record_id == draft.id
    assert "Сам слушатель" in item.title
    dialog.table.selectRow(index)
    dialog.action.click()
    assert calls == [draft.id]
    assert r.db.connection.total_changes == before
    window.close()
    app.processEvents()


def test_changed_birth_date_inconsistent_with_adult_enrollment_blocks_export(ready):
    r = ready
    student = r.students.load(r.first.id)
    r.students.save(replace(student, birth_date="2004-04-01"))
    with pytest.raises(FrdoError, match="на начало обучения нет 18 лет"):
        selection(r)
    assert not r.exports.packages()


def test_missing_template_links_to_existing_settings(records):
    from PySide6.QtWidgets import QApplication
    from proficentr.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow(records.db.path, records.storage, records.db)
    window.resize(910, 460)
    window.show()
    window.dashboard.frdo.click()
    app.processEvents()
    page = window.frdo_preparation_page
    assert page.templates_button.isVisible() and "подключите шаблон" in page.state.text()
    assert not page.export_button.isEnabled()
    assert page.minimumSizeHint().width() <= page.width()
    page.templates_button.click()
    assert window.settings_page.frdo_page.isVisible()
    window.close()
    app.processEvents()
