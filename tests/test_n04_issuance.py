"""Part 16 of article 76 permits completion but prevents premature DPO issuance."""
from dataclasses import replace
from datetime import date
import json
import sqlite3
import pytest

from test_contracts import records
from test_issued_documents import complete,draft,register
from proficentr.admission import AdmissionRepository
from proficentr.issued_documents import IssuanceError
from proficentr.document_workflow import DocumentWorkflow


def studying_completion(records,monkeypatch):
    import admission_fixtures
    original=admission_fixtures.ready_for_admission
    def ready(connection,storage,ids):
        original(connection,storage,ids)
        repo=AdmissionRepository(connection,storage)
        for key in ids:
            item=next(i for i in repo.review(key).items if i.key=='dpo_education')
            repo.record(key,'dpo_education',state='verified',reason='Synthetic university enrollment certificate checked',
                day='2020-01-01',responsible='Synthetic',signed=False,document_id=item.document_id,education_basis='studying_vo',
                expected_signature=repo.review(key).signature)
    monkeypatch.setattr(admission_fixtures,'ready_for_admission',ready)
    return complete(records)


def test_parallel_dpo_completion_does_not_authorize_qualification_document(records,monkeypatch):
    r=studying_completion(records,monkeypatch);document=draft(r)
    assert r.repo.requirements.education_basis(document.training_id)=='studying_vo'
    before=r.db.connection.execute('SELECT * FROM admission_enrollment_checks').fetchall()
    with r.db.connection:r.db.connection.execute("UPDATE students SET education_level='Высшее образование' WHERE id=?",(r.first.id,))
    with pytest.raises(IssuanceError,match='СПО/ВО'):r.repo.register(document.id,r.repo.prepare(document.id).signature)
    assert r.repo.load(document.id).state=='draft'
    r.repo.requirements.confirm(document.training_id,education_level='vo',document_date='2021-06-01',
        reference='Synthetic university diploma 001',confirmed_on=date.today().isoformat(),responsible='Synthetic')
    with pytest.raises(IssuanceError,match='СПО/ВО'):r.repo.register(document.id,r.repo.prepare(document.id).signature)
    document=r.repo.save(replace(document,document_date='2021-06-01'))
    document=register(r,document)
    proof=json.loads(document.snapshot)['basis']['issuance_requirements']
    assert proof['admission_basis']=='studying_vo' and proof['education_confirmation']['reference']=='Synthetic university diploma 001'
    assert r.db.connection.execute('SELECT * FROM admission_enrollment_checks').fetchall()==before
    with pytest.raises(sqlite3.IntegrityError):
        with r.db.connection:r.db.connection.execute("UPDATE dpo_education_confirmations SET reference='replacement'")


def test_database_blocks_direct_premature_issuance(records,monkeypatch):
    r=studying_completion(records,monkeypatch);d=draft(r)
    template_id=r.repo.suitable_templates(d)[0].id
    with pytest.raises(sqlite3.IntegrityError,match='DPO issuance'):
        with r.db.connection:
            r.db.connection.execute("UPDATE issued_documents SET state='registered',number='SYNTHETIC',number_key='SYNTHETIC',"
                "template_id=?,document_path='synthetic.docx',document_sha256=?,snapshot='[1]',registered_at=CURRENT_TIMESTAMP WHERE id=?",
                (template_id,'0'*64,d.id))
    assert r.repo.load(d.id).state=='draft'


def test_workflow_overview_is_read_only_and_shows_education_hold(records,monkeypatch):
    r=studying_completion(records,monkeypatch)
    before=r.db.connection.total_changes
    rows=DocumentWorkflow(r.db.connection,r.storage).review(r.members[0].id)
    assert any(row.key=='education_award' and not row.complete for row in rows)
    assert r.db.connection.total_changes==before
    assert not r.db.connection.execute('SELECT id FROM issued_documents').fetchall()
