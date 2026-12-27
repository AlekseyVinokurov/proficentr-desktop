"""Operator controls must expose requirements without changing historical core fields."""
from docx import Document
from PySide6.QtCore import QCoreApplication,QEvent,Qt
from PySide6.QtWidgets import QApplication,QMessageBox
import pytest

from test_contracts import records
from proficentr.approved_documents import import_set
from proficentr.working_library import WorkingLibrary,catalog
from proficentr.ui.working_templates_page import WorkingDocumentDialog,WorkingTemplatesPage
from proficentr.ui.document_requirements_dialog import DocumentRequirementsDialog
from proficentr.ui.admission_page import AdmissionFormDialog
from proficentr.admission import AdmissionRepository


@pytest.fixture
def application():
    app=QApplication.instance() or QApplication([]);before=set(app.topLevelWidgets())
    yield app
    for widget in app.topLevelWidgets():
        if widget not in before:widget.close();widget.deleteLater()
    QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);app.processEvents()


def test_n03_admission_form_is_available_in_native_workflow(records,tmp_path,application):
    r=records;folder=tmp_path/'approved';folder.mkdir();doc=Document()
    doc.add_paragraph('Synthetic {{student_full_name}} {{application_date}}');doc.save(folder/'Заявление_synthetic.docx')
    import_set(r.db.connection,r.storage,folder)
    repo=AdmissionRepository(r.db.connection,r.storage);item=next(i for i in repo.review(r.members[0].id).items if i.key=='application')
    dialog=AdmissionFormDialog(repo,r.members[0].id,item)
    assert dialog.template.count()==1
    dialog.day.setText('2020-01-01');dialog.responsible.setText('Synthetic responsible')
    assert dialog.save()
    assert repo.document(dialog.document_id)['document_date']=='2020-01-01'


def test_linked_identity_is_read_only_and_n03_background_controls_are_disabled(records,tmp_path,application):
    r=records;folder=tmp_path/'approved';folder.mkdir();doc=Document();doc.add_paragraph('{{student_full_name}} {{program_name}} {{study_form}}')
    doc.save(folder/'Заявление_synthetic.docx');import_set(r.db.connection,r.storage,folder)
    library=WorkingLibrary(r.db.connection,r.storage);item=next(i for i in catalog(r.db.connection) if i['code'].startswith('n03_'))
    dialog=WorkingDocumentDialog(library,item['code'])
    index=next(i for i in range(dialog.record.count()) if dialog.record.itemData(i)==('training',r.members[0].id))
    dialog.record.setCurrentIndex(index)
    assert dialog.edits['student.full_name'].isReadOnly() and dialog.edits['program.name'].isReadOnly()
    assert not dialog.edits['work.study_form'].isReadOnly()
    assert library.context('training',r.members[0].id)['group']['name']==r.group.name
    page=WorkingTemplatesPage(library)
    row=next(i for i in range(page.table.rowCount()) if page.table.item(i,0).data(Qt.ItemDataRole.UserRole)==item['code'])
    page.table.selectRow(row)
    assert all(not page.buttons[key].isEnabled() for key in ('standard','background','none','preprinted'))


def test_overview_exposes_missing_documents_and_disables_premature_next_step(records,application):
    r=records;before=r.db.connection.total_changes;calls=[]
    dialog=DocumentRequirementsDialog(r.db.connection,r.storage,r.members[0].id,on_action=lambda *args:calls.append(args))
    assert r.db.connection.total_changes==before
    row=next(i for i,item in enumerate(dialog.requirements) if item.key=='enrollment')
    dialog.table.selectRow(row);assert not dialog.action.isEnabled()
    row=next(i for i,item in enumerate(dialog.requirements) if item.key.startswith('admission.'))
    dialog.table.selectRow(row);assert dialog.action.isEnabled()
    dialog.action.click();assert calls==[('admission',r.members[0].id)]
