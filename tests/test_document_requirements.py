"""N04 rules derive from statutory eligibility and the supplied document clauses."""
from dataclasses import replace
import pytest

from proficentr.admission import AdmissionRepository,AdmissionError
from proficentr.document_requirements import program_problems,template_requirements,missing_requirements,template_program_problems
from test_contracts import records


@pytest.mark.parametrize('kind,hours,blocked',[
    ('dpo_upskilling',15,True),('dpo_upskilling',16,False),
    ('dpo_retraining',249,True),('dpo_retraining',250,False),
    ('po_initial_training',1,False),('po_retraining',1,False),('po_upskilling',1,False)])
def test_duration_dpo_order_266_does_not_invent_po_minimum(kind,hours,blocked):
    assert bool(program_problems(dict(kind=kind,hours=hours,full_name='Synthetic'))) is blocked


def test_required_fields_report_every_missing_row_without_rejecting_zero():
    requirements=template_requirements({'student':{'full_name':''},'modules':[{'module_name':'Synthetic'},{'module_name':''}],
                                      'work':{'value':0}},('student.full_name','modules.module_name','work.value'))
    assert [r.key for r in missing_requirements(requirements)]==['student.full_name','modules.module_name']
    assert requirements[-1].complete


@pytest.mark.parametrize('field,value',[('active',False),('required',False),('source','local'),('program_kind','po'),
    ('program_id',1),('condition_tag','optional'),('document_type','condition'),('scope','other'),('waiver_allowed',True)])
def test_federal_dpo_condition_cannot_be_disabled_or_reclassified(records,field,value):
    repo=AdmissionRepository(records.db.connection,records.storage)
    rule=next(r for r in repo.rules() if r.rule_key=='dpo_education')
    with pytest.raises(AdmissionError,match='федеральное'):
        repo.save_rule(replace(rule,**{field:value}),responsible='Synthetic',day='2020-01-01',expected_version=rule.version)
    assert next(r for r in repo.rules() if r.rule_key=='dpo_education')==rule


def test_preexisting_invalid_rule_configuration_fails_closed(records):
    repo=AdmissionRepository(records.db.connection,records.storage)
    rule=next(r for r in repo.rules() if r.rule_key=='dpo_education')
    invalid=replace(rule,id=None,version=2,active=False)
    from dataclasses import asdict
    with records.db.connection:
        records.db.connection.execute('INSERT INTO admission_rules VALUES ('+','.join('?' for _ in asdict(invalid))+')',tuple(asdict(invalid).values()))
    with pytest.raises(AdmissionError,match='dpo_education'):
        repo.review(records.members[0].id)


@pytest.mark.parametrize('document_type,kind',[
    ('dpo_retraining_supplement','dpo_upskilling'),('po_profession_supplement','dpo_retraining'),
    ('dpo_upskilling_certificate','po_initial_training')])
def test_qualification_documents_cannot_be_substituted_across_program_types(document_type,kind):
    assert template_program_problems(document_type,{'program':{'kind':kind}})
