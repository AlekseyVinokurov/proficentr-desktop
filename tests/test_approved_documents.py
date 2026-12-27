"""N03 uses only synthetic documents and fictional context in automated tests."""
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

from docx import Document
import pytest

from proficentr.approved_documents import adapt_template, import_set
from proficentr.docx_context import DocxError, SCHEMA, fictional_context
from proficentr.document_templates import TemplateRepository
from proficentr.regulatory_documents import RegulatoryRepository
from proficentr.services import prepare_storage, open_database
from proficentr.working_library import WorkingLibrary, catalog


def fixture_set(folder):
    folder.mkdir()
    doc = Document()
    doc.add_paragraph('Synthetic approved wording {{student_full_name}} {{registration_number}}')
    table = doc.add_table(rows=1, cols=4)
    for cell, text in zip(table.rows[0].cells, ('{{n}}', '{{module_name}}', '{{module_hours}}', '{{module_control_form}} {{module_result}}')):
        cell.text = text
    doc.save(folder / '34.3_Synthetic.docx')
    doc = Document()
    doc.add_paragraph('Synthetic regulation without approval dates')
    doc.save(folder / 'Положение_synthetic.docx')
    return folder


def context():
    c = fictional_context()
    c['program'].update(direction='dpo', kind='dpo_retraining')
    c['modules'] = [dict.fromkeys(SCHEMA['modules'][0], 'Synthetic A'), dict.fromkeys(SCHEMA['modules'][0], 'Synthetic B')]
    return c


def test_import_selection_generation_history_and_retry(tmp_path):
    source = fixture_set(tmp_path / 'source')
    originals = {p: p.read_bytes() for p in source.iterdir()}
    storage = prepare_storage(tmp_path / 'storage')
    with open_database(storage) as db:
        result = import_set(db.connection, storage, source)
        assert result == dict(templates=1, local_regulations=1, supporting_documents=0)
        library = WorkingLibrary(db.connection, storage)
        item = next(i for i in catalog(db.connection) if i['code'].startswith('n03_'))
        selected = library.current(item['code'])
        assert TemplateRepository(db.connection, storage).active_version('dpo_retraining_supplement', item['variant']).id == selected['effective_version_id']
        output = library.generate(item['code'], context())
        before = output.read_bytes()
        with ZipFile(output) as package:
            xml = package.read('word/document.xml').decode()
        assert 'Synthetic A' in xml and 'Synthetic B' in xml and '{{' not in xml
        assert len(Document(output).tables[0].rows) == 2
        missing = deepcopy(context()); missing['modules'][0]['module_control_form'] = ''
        with pytest.raises(DocxError, match='modules.module_control_form'):
            library.generate(item['code'], missing)
        import_set(db.connection, storage, source)
        assert library.current(item['code']) == selected
        assert len(library.history(item['code'])) == 1
        registry = RegulatoryRepository(db.connection, storage)
        version = registry.search()[0]
        assert version.status == 'draft' and not version.document_date and not version.pdf_path
        assert registry.read_file(version.id, 'docx') == originals[source / 'Положение_synthetic.docx']
        doc = Document(source / '34.3_Synthetic.docx'); doc.add_paragraph('Revision'); doc.save(source / '34.3_Synthetic.docx')
        import_set(db.connection, storage, source)
        assert len(library.history(item['code'])) == 2
        assert output.read_bytes() == before
        assert library.templates.source(selected['effective_version_id']).path.exists()
    assert (source / 'Положение_synthetic.docx').read_bytes() == originals[source / 'Положение_synthetic.docx']


def test_unknown_field_prevents_any_registration(tmp_path):
    source = fixture_set(tmp_path / 'source')
    doc = Document(); doc.add_paragraph('{{unknown_field}}'); doc.save(source / 'unknown.docx')
    storage = prepare_storage(tmp_path / 'storage')
    with open_database(storage) as db:
        with pytest.raises(DocxError, match='unknown_field'):
            import_set(db.connection, storage, source)
        assert not db.connection.execute('SELECT id FROM document_templates').fetchall()
        assert not RegulatoryRepository(db.connection, storage).search()


def test_adaptation_preserves_package_and_layout():
    doc = Document(); doc.add_paragraph('Approved {{student_full_name}} wording')
    stream = BytesIO(); doc.save(stream); data = stream.getvalue()
    adapted, variables, original = adapt_template(data)
    assert variables == ['student.full_name'] and original == ['student_full_name']
    with ZipFile(BytesIO(data)) as source, ZipFile(BytesIO(adapted)) as target:
        assert source.namelist() == target.namelist()
        for name in source.namelist():
            expected = source.read(name).replace(b'{{student_full_name}}', b'{{ student.full_name }}') if name == 'word/document.xml' else source.read(name)
            assert target.read(name) == expected


@pytest.mark.parametrize('name,kind', [
    ('34.1_Synthetic.docx', 'dpo_upskilling_certificate'),
    ('34.2_Synthetic.docx', 'dpo_retraining_diploma'),
    ('34.3_Synthetic.docx', 'dpo_retraining_supplement'),
    ('34.4_Synthetic.docx', 'po_profession_certificate'),
    ('34.5_Synthetic.docx', 'po_profession_supplement'),
])
def test_graduation_types_are_selectable(tmp_path, name, kind):
    source = tmp_path / 'source'; source.mkdir()
    doc = Document(); doc.add_paragraph('{{student_full_name}} {{registration_number}}')
    doc.save(source / name)
    storage = prepare_storage(tmp_path / 'storage')
    with open_database(storage) as db:
        import_set(db.connection, storage, source)
        item = next(i for i in catalog(db.connection) if i['code'].startswith('n03_'))
        assert item['document_type'] == kind
        library = WorkingLibrary(db.connection, storage)
        values = context()
        values['program'].update(direction='po' if kind.startswith('po_') else 'dpo',
                                 kind='po_initial_training' if kind.startswith('po_') else 'dpo_upskilling' if kind=='dpo_upskilling_certificate' else 'dpo_retraining')
        assert library.generate(item['code'], values).is_file()
        missing = deepcopy(values); missing['issued']['number'] = ''
        with pytest.raises(DocxError, match='issued.number'):
            library.generate(item['code'], missing)


def test_repeated_students_and_commission_preserve_individual_values():
    from proficentr.docx_engine import render_docx
    doc = Document()
    table = doc.add_table(rows=1, cols=3)
    for cell, text in zip(table.rows[0].cells, ('1', '{{student_full_name}}', '{{attestation_result}}')):
        cell.text = text
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = '{{attestor_name}}'; table.cell(0, 1).text = '{{attestor_role}}'
    stream = BytesIO(); doc.save(stream)
    adapted, _, _ = adapt_template(stream.getvalue())
    c = context()
    c['students'] = [dict(c['students'][0], full_name='Synthetic First'), dict(c['students'][0], full_name='Synthetic Second')]
    c['commission'] = [dict(member_full_name='Synthetic Chair', member_role='Chair'), dict(member_full_name='Synthetic Member', member_role='Member')]
    output = Document(BytesIO(render_docx(adapted, c)))
    assert len(output.tables[0].rows) == 2 and len(output.tables[1].rows) == 2
    assert output.tables[0].cell(1, 1).text == 'Synthetic Second'
    assert output.tables[1].cell(1, 0).text == 'Synthetic Member'


def test_restore_local_source_and_failed_install_preserve_versions(tmp_path):
    import sqlite3
    source = fixture_set(tmp_path / 'source')
    storage = prepare_storage(tmp_path / 'storage')
    with open_database(storage) as db:
        import_set(db.connection, storage, source)
        library = WorkingLibrary(db.connection, storage)
        item = next(i for i in catalog(db.connection) if i['code'].startswith('n03_'))
        original = library.current(item['code'])
        doc = Document(); doc.add_paragraph('Synthetic custom {{student.full_name}}')
        custom = tmp_path / 'custom.docx'; doc.save(custom)
        library.configure(item['code'], source=custom)
        import_set(db.connection, storage, source)
        restored = library.current(item['code'])
        assert restored['effective_version_id'] != original['effective_version_id']
        assert library.templates.load(restored['effective_version_id']).sha256 == item['sha256']
        files = {p: p.read_bytes() for p in (storage.root / 'templates').glob('*.docx')}
        db.connection.execute("CREATE TRIGGER synthetic_failure BEFORE INSERT ON working_template_events BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        altered = dict(item, name='Synthetic new version')
        with pytest.raises(sqlite3.Error):
            library.install_local(altered, library.templates.source(restored['effective_version_id']).path.read_bytes())
        assert library.current(item['code']) == restored
        assert {p: p.read_bytes() for p in files} == files
        assert set((storage.root / 'templates').glob('*.docx')) == set(files)


def test_workflow_filters_use_local_variants_and_program_kind(tmp_path):
    from types import SimpleNamespace
    source = fixture_set(tmp_path / 'source')
    doc = Document(); doc.add_paragraph('{{program_name}}')
    doc.save(source / 'Протокол_итоговой_аттестации_повышение_synthetic.docx')
    doc.save(source / 'Договор_synthetic.docx')
    storage = prepare_storage(tmp_path / 'storage')
    with open_database(storage) as db:
        import_set(db.connection, storage, source)
        templates = TemplateRepository(db.connection, storage)
        protocol = templates.list_versions('protocol_dpo')[0]
        assert templates.matches_program_kind(protocol, 'dpo_upskilling')
        assert not templates.matches_program_kind(protocol, 'dpo_retraining')
        contract = templates.list_versions('contract_person')[0]
        assert templates.matches_direction(contract, 'dpo')
        assert templates.matches_direction(contract, 'po')
        assert templates.supports_contract(contract.id, SimpleNamespace(customer_type='student', student_id=1), [{'student_id': 1}])
        assert not templates.supports_contract(contract.id, SimpleNamespace(customer_type='person', student_id=1), [{'student_id': 1}])
