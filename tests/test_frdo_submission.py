"""Generated files and actual FRDO outcomes are separate, evidence-backed states."""
from datetime import date
import sqlite3
import pytest

from test_contracts import records
from test_frdo_export import ready,create
from proficentr.frdo_submission import FrdoSubmissionRepository
from proficentr.frdo_templates import FrdoError
from proficentr.document_workflow import DocumentWorkflow


def test_xlsx_is_prepared_until_operator_records_submission_and_acceptance(ready):
    r=ready;package=create(r);repo=FrdoSubmissionRepository(r.exports);key=r.document.id;day=date.today().isoformat()
    assert repo.state(package.id,key)=='prepared'
    with pytest.raises(FrdoError,match='переход'):repo.record(package.id,[key],state='accepted',event_date=day,reference='Synthetic',responsible='Synthetic')
    repo.record(package.id,[key],state='sent',event_date=day,reference='Synthetic transmission receipt',responsible='Synthetic')
    repo.record(package.id,[key],state='sent',event_date=day,reference='Synthetic transmission receipt',responsible='Synthetic')
    assert r.db.connection.execute('SELECT count(*) FROM frdo_submission_events WHERE package_id=? AND document_id=?',(package.id,key)).fetchone()==(1,)
    repo.record(package.id,[key],state='rejected',event_date=day,reference='Synthetic rejection',responsible='Synthetic')
    repo.record(package.id,[key],state='sent',event_date=day,reference='Synthetic retransmission',responsible='Synthetic')
    repo.record(package.id,[key],state='accepted',event_date=day,reference='Synthetic acceptance',responsible='Synthetic')
    assert repo.state(package.id,key)=='accepted'
    overview=DocumentWorkflow(r.db.connection,r.storage).review(r.document.training_id)
    assert next(i for i in overview if i.key=='frdo').complete
    with pytest.raises(sqlite3.IntegrityError):
        with r.db.connection:r.db.connection.execute("UPDATE frdo_submission_events SET state='rejected'")
    with pytest.raises(FrdoError):repo.record(package.id,[key],state='sent',event_date=day,reference='Synthetic duplicate',responsible='Synthetic')


def test_submission_is_atomic_and_cannot_include_another_document(ready):
    r=ready;package=create(r);repo=FrdoSubmissionRepository(r.exports);day=date.today().isoformat()
    with pytest.raises(FrdoError):repo.record(package.id,[r.document.id,999999],state='sent',event_date=day,reference='Synthetic',responsible='Synthetic')
    assert repo.state(package.id,r.document.id)=='prepared'
    with pytest.raises(sqlite3.IntegrityError,match='transition'):
        with r.db.connection:r.db.connection.execute('INSERT INTO frdo_submission_events(package_id,document_id,state,event_date,reference,responsible) VALUES (?,?,?,?,?,?)',
            (package.id,r.document.id,'accepted',day,'Synthetic','Synthetic'))
