"""N03 corporate clause 1.4 requires a signed individual sheet for each learner."""
from dataclasses import replace
from pathlib import Path
from docx import Document
import pytest

from test_contracts import records,draft,register
from admission_fixtures import ready_for_admission
from proficentr.admission import AdmissionRepository,AdmissionError
from proficentr.approved_documents import import_set
from proficentr.counterparties import Counterparty
from proficentr.counterparty_repository import CounterpartyRepository
from proficentr.working_library import WorkingLibrary


def test_corporate_framework_does_not_replace_signed_individual_sheet(records,tmp_path):
    r=records;source=tmp_path/'source';source.mkdir()
    doc=Document();doc.add_paragraph('Synthetic clause 1.4: an individual sheet must be signed by all three parties. {{contract_number}}')
    doc.save(source/'Договор_об_оказании_платных_образовательных_услуг_с_юридическим_лицом.docx')
    import_set(r.db.connection,r.storage,source)
    customer=CounterpartyRepository(r.db.connection).save(Counterparty(kind='legal_entity',full_name='Synthetic customer'))
    contract=register(r,draft(r,ids=[t.id for t in r.members],customer_type='legal_entity',counterparty_id=customer.id))
    admission=AdmissionRepository(r.db.connection,r.storage)
    # Prepare only the original base requirements; the corporate rule is checked separately below.
    for key in (t.id for t in r.members):
        review=admission.review(key)
        admission.save_context(key,pd_basis='contract',pd_reference='Synthetic subject request',pd_scope='Synthetic admission',
            conditions={},note='',responsible='Synthetic',day='2020-01-01',expected_signature=review.signature)
        for item in admission.review(key).items:
            if item.required and not item.key.startswith('corporate_contract_'):
                admission.record(key,item.key,state='verified',reason='Synthetic original checked',day='2020-01-01',responsible='Synthetic',
                    signed=True,reusable=True,education_basis='spo' if item.key=='dpo_education' else '',expected_signature=admission.review(key).signature)
    first,second=(t.id for t in r.members)
    item=next(i for i in admission.review(first).items if i.key.startswith('corporate_contract_'))
    assert not admission.review(first).ready and not admission.review(second).ready
    with pytest.raises(AdmissionError,match='подписание'):
        admission.record(first,item.key,state='verified',reason='Synthetic unsigned sheet',day='2026-02-10',responsible='Synthetic',
                         signed=False,expected_signature=admission.review(first).signature)
    admission.record(first,item.key,state='verified',reason='Synthetic sheet signed by learner, customer and provider',day='2026-02-10',responsible='Synthetic',
                     signed=True,expected_signature=admission.review(first).signature)
    assert admission.review(first).ready and not admission.review(second).ready
    values=WorkingLibrary(r.db.connection,r.storage).context('contract_student',(contract.id,second))
    assert values['student']['full_name']==r.second.full_name and values['document']['number']==contract.number
    assert values['work']['training_price']==''  # A total contract price is not an individual price.
