"""Supplements retain primary identity, registration number and historical versions."""
from pathlib import Path
from zipfile import ZipFile
import json
import pytest

from test_contracts import records
from test_issued_documents import complete,draft,register
from test_approved_documents import fixture_set
from proficentr.approved_documents import import_set
from proficentr.document_supplements import SupplementRepository
from proficentr.issued_documents import IssuanceError
from proficentr.working_library import WorkingLibrary,catalog


@pytest.mark.parametrize('direction,program_kind,source_prefix',[
    ('dpo','dpo_retraining','34.3'),('po','po_initial_training','34.5')])
def test_both_supplements_keep_primary_records_and_old_revisions(records,tmp_path,direction,program_kind,source_prefix):
    r=complete(records,direction,program_kind);primary=register(r,draft(r));original=r.repo.verify_document(primary.id).read_bytes()
    folder=fixture_set(tmp_path/'approved')
    if source_prefix=='34.5':(folder/'34.3_Synthetic.docx').rename(folder/'34.5_Synthetic.docx')
    import_set(r.db.connection,r.storage,folder)
    supplements=SupplementRepository(r.repo);template=supplements.suitable_templates(primary.id)[0]
    with pytest.raises(IssuanceError,match='modules'):supplements.prepare(primary.id,template.id)
    library=WorkingLibrary(r.db.connection,r.storage);context=library.context('issued',primary.id)
    extra={'modules':[dict(row_number='1',module_name='Synthetic module',module_completed_hours='20',module_result='Passed',module_control_form='Test')]}
    library.save_supplement(context,extra)
    review=supplements.prepare(primary.id,template.id);key=supplements.register(primary.id,template.id,review.signature)
    first=supplements.copy(key).read_bytes()
    assert json.loads(r.db.connection.execute('SELECT context_snapshot FROM issued_document_supplements WHERE id=?',(key,)).fetchone()[0])['issued']['number']==primary.number
    with pytest.raises(IssuanceError,match='изменились'):supplements.register(primary.id,template.id,review.signature)
    extra['modules'][0]['module_name']='Synthetic revised module';library.save_supplement(context,extra)
    review=supplements.prepare(primary.id,template.id);supplements.register(primary.id,template.id,review.signature)
    assert len(supplements.history(primary.id))==2 and supplements.copy(key).read_bytes()==first
    assert r.repo.verify_document(primary.id).read_bytes()==original
    assert r.repo.recover_unregistered()==0


def test_supplement_cannot_attach_to_pk_certificate(records,tmp_path):
    r=complete(records);primary=register(r,draft(r));folder=fixture_set(tmp_path/'approved');import_set(r.db.connection,r.storage,folder)
    item=next(i for i in catalog(r.db.connection) if i['code'].startswith('n03_'))
    template_id=WorkingLibrary(r.db.connection,r.storage).current(item['code'])['effective_version_id']
    with pytest.raises(IssuanceError):SupplementRepository(r.repo).prepare(primary.id,template_id)
