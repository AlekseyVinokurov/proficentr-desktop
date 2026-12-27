"""PO examination records both statutory components; DPO does not inherit that rule."""
from dataclasses import replace
import sqlite3
import pytest

from test_attestations import attestations
from test_enrollment_orders import orders
from test_contracts import records
from admission_fixtures import ready_for_admission
from proficentr.attestations import AttestationProtocol,AttestationResult,AttestationError
from proficentr.document_requirements import assessment_requirements,missing_requirements
from proficentr.enrollment_orders import EnrollmentOrder
from proficentr.program_repository import ProgramRepository
from proficentr.trainings import Training


def po_training(r):
    program=ProgramRepository(r.db.connection).save(replace(r.program,id=None,direction='po',kind='po_initial_training',full_name='Synthetic initial profession'))
    t=r.trainings.save(Training(student_id=r.first.id,program_id=program.id,start_date='2021-01-01',end_date='2021-02-01'))
    source=r.orders.templates.source(r.orders.templates.list_versions('enrollment_order')[0].id).path
    r.orders.templates.register(source,'enrollment_order','po-individual','Synthetic PO enrollment')
    o=r.orders.save(EnrollmentOrder(order_date='2021-01-01'),[t.id]);o=r.orders.register(o.id,r.orders.prepare(o.id).signature)
    ready_for_admission(r.db.connection,r.storage,[t.id])
    r.orders.confirm_signing(o.id,signed_date='2021-01-01',confirmed_by='Synthetic',grounds_checked=True,education_checked=True)
    return t


def test_successful_po_exam_requires_recorded_theory_and_practice(attestations):
    r=attestations;t=po_training(r)
    result=AttestationResult(t.id,'passed',qualification='Synthetic profession')
    p=r.repo.save(AttestationProtocol(direction='po',protocol_date='2021-02-01',attestation_date='2021-02-01'),[result])
    with pytest.raises(AttestationError,match='теоретической'):r.repo.prepare(p.id)
    r.repo.save(p,[replace(result,theory_result='Synthetic passed theory',practical_result='Synthetic passed practice')])
    review=r.repo.prepare(p.id)
    assert review.context['students'][0]['theory_result']=='Synthetic passed theory'
    assert review.context['students'][0]['practical_result']=='Synthetic passed practice'
    from proficentr.working_library import WorkingLibrary
    from proficentr.docx_context import DocxError
    with pytest.raises(DocxError,match='протоколе'):
        WorkingLibrary(r.db.connection,r.storage).save_supplement(review.context,{'rows':[{'theory_result':'Changed'}]})


def test_database_prevents_signing_incomplete_legacy_po_protocol(attestations):
    r=attestations;t=po_training(r)
    p=r.repo.save(AttestationProtocol(direction='po',protocol_date='2021-02-01',attestation_date='2021-02-01'),[AttestationResult(t.id,'passed')])
    with r.db.connection:
        r.db.connection.execute("UPDATE attestation_protocols SET state='registered',number='SYN-PO',number_key='SYN-PO',document_path='synthetic.docx',document_sha256=?,template_id=?,snapshot='[1]',registered_at=CURRENT_TIMESTAMP WHERE id=?",('0'*64,r.repo.templates.list_versions('protocol_po')[0].id,p.id))
    with pytest.raises(sqlite3.IntegrityError,match='PO qualification'):
        with r.db.connection:
            r.db.connection.execute("UPDATE attestation_protocols SET state='signed',signed_date='2021-02-01',confirmed_by='Synthetic',confirmed_at=CURRENT_TIMESTAMP,revision=revision+1 WHERE id=?",(p.id,))


def test_dpo_does_not_require_po_exam_components():
    assert not assessment_requirements('dpo',[dict(training_id=1,result='passed')])
    assert len(missing_requirements(assessment_requirements('po',[dict(training_id=1,result='passed')])))==2
