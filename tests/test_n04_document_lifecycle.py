"""Final editorial revisions keep identity independently of source and approval files."""
from dataclasses import replace
import shutil
import sqlite3

from docx import Document
import pytest

from test_regulatory_documents import registry
from test_contracts import records
from test_approved_documents import fixture_set, context
from proficentr.approved_documents import import_set
from proficentr.regulatory_documents import RegulatoryError, RegulatoryVersion
from proficentr.services import prepare_storage, open_database
from proficentr.working_library import WorkingLibrary, catalog
from proficentr.ui.regulatory_page import RegulatoryCard


def test_import_identity_survives_source_rename_move_and_deletion(tmp_path):
    folder=fixture_set(tmp_path/'original')
    storage=prepare_storage(tmp_path/'managed')
    with open_database(storage) as db:
        import_set(db.connection,storage,folder)
        library=WorkingLibrary(db.connection,storage)
        item=next(i for i in catalog(db.connection) if i['code'].startswith('n03_'))
        template=library.current(item['code'])
        from proficentr.regulatory_documents import RegulatoryRepository
        repo=RegulatoryRepository(db.connection,storage);version=repo.search()[0]
        assert version.readiness=='final' and version.status=='draft'
        original=repo.read_file(version.id,'docx')
        for index,p in enumerate(folder.glob('*.docx')):p.rename(folder/f'renamed-{index}.docx')
        moved=tmp_path/'elsewhere';folder.rename(moved)
        import_set(db.connection,storage,moved)
        assert library.current(item['code'])==template
        assert repo.search()[0]==version
        shutil.rmtree(moved)
        assert repo.read_file(version.id,'docx')==original
        output=library.generate(item['code'],context())
        assert 'Synthetic approved wording' in Document(output).paragraphs[0].text
        assert library.templates.load(template['effective_version_id']).id==template['effective_version_id']
        assert len(library.history(item['code']))==1


def test_replacement_template_keeps_internal_identity_and_previous_generation(tmp_path):
    folder=fixture_set(tmp_path/'original');storage=prepare_storage(tmp_path/'managed')
    with open_database(storage) as db:
        import_set(db.connection,storage,folder);library=WorkingLibrary(db.connection,storage)
        item=next(i for i in catalog(db.connection) if i['code'].startswith('n03_'))
        previous=library.current(item['code']);source=library.templates.source(previous['effective_version_id'])
        before=source.path.read_bytes();output=library.generate(item['code'],context());issued=output.read_bytes()
        replacement=tmp_path/'unrelated-name.docx'
        doc=Document();doc.add_paragraph('Replacement wording {{student_full_name}} {{registration_number}}');doc.save(replacement)
        current=library.configure(item['code'],source=replacement)
        replacement.unlink();shutil.rmtree(folder)
        assert current['code']==item['code'] and current['effective_version_id']!=previous['effective_version_id']
        assert library.templates.load(current['effective_version_id']).variant==item['variant']
        assert source.path.read_bytes()==before and output.read_bytes()==issued
        assert len(library.history(item['code']))==2
        generated=library.generate(item['code'],context())
        assert Document(generated).paragraphs[0].text.startswith('Replacement wording')


def test_readiness_is_separate_from_activation_and_approval_preserves_versions(registry):
    r=registry
    first=r.repo.add(RegulatoryVersion(title='Synthetic finalized regulation',category='local',readiness='final'),docx=r.docx)
    original=r.repo.read_file(first.id,'docx')
    working=r.repo.add(RegulatoryVersion(title='Synthetic working revision',category='local',
        document_date='2020-01-02',effective_date='2020-02-01',approval_basis='Synthetic details'),pdf=r.pdf)
    with pytest.raises(RegulatoryError,match='подготовку'):
        r.repo.set_status(working.id,'active',expected_status='draft',note='Synthetic attempt')
    with pytest.raises(sqlite3.IntegrityError,match='finalized'):
        with r.db.connection:r.db.connection.execute("INSERT INTO regulatory_status_events(version_id,status,note) VALUES (?,'active','Synthetic')",(working.id,))
    with pytest.raises(RegulatoryError,match='PDF'):
        r.repo.set_status(first.id,'active',expected_status='draft',note='Synthetic activation')
    with pytest.raises(RegulatoryError,match='основание'):
        r.repo.approval_revision(first.id,pdf=r.pdf,number='1',document_date='2020-01-01',effective_date='',approval_basis='')
    approved=r.repo.approval_revision(first.id,pdf=r.pdf,number='SYN-1',document_date='2020-01-02',
        effective_date='2020-02-01',approval_basis='Synthetic approval order',activate=True)
    assert approved.document_id==first.document_id and approved.revision==2
    assert approved.readiness=='final' and approved.status=='active'
    assert r.repo.load(first.id)==first
    assert r.repo.read_file(approved.id,'docx')==original
    signed=r.pdf.read_bytes();r.pdf.unlink();r.docx.unlink()
    assert r.repo.read_file(approved.id)==signed and r.repo.read_file(first.id,'docx')==original
    with pytest.raises(RegulatoryError,match='PDF'):
        r.repo.set_status(first.id,'active',expected_status='draft',note='Synthetic stale activation')
    with pytest.raises(RegulatoryError,match='редакция'):
        r.repo.approval_revision(first.id,pdf=r.storage.root/approved.pdf_path,number='SYN-3',document_date='2020-01-02',
            effective_date='2020-02-01',approval_basis='Synthetic stale approval',activate=True)
    with pytest.raises(sqlite3.IntegrityError):
        with r.db.connection:r.db.connection.execute("UPDATE regulatory_versions SET readiness='working' WHERE id=?",(first.id,))


def test_approval_and_replacement_are_available_in_existing_card(registry,monkeypatch,tmp_path):
    r=registry;first=r.repo.add(RegulatoryVersion(title='Synthetic finalized',category='local',readiness='final'),docx=r.docx)
    card=RegulatoryCard(r.repo,first)
    assert card.approval_button.isEnabled() and card.readiness.currentData()=='final'
    def approve(dialog):
        assert dialog.approving and dialog.previous.id==first.id
        dialog.sources['pdf']=r.pdf
        for field,value in dict(number='SYN-2',document_date='2020-01-02',effective_date='2020-02-01',approval_basis='Synthetic approval').items():
            dialog.fields[field].setText(value)
        dialog.status.setCurrentIndex(dialog.status.findData('active'))
        assert dialog.save()
        return dialog.result()
    monkeypatch.setattr(RegulatoryCard,'exec',approve)
    card.approval();approved=card.current
    assert approved.document_id==first.document_id and approved.status=='active'
    assert card.revisions.count()==2
    replacement=tmp_path/'arbitrary.docx';doc=Document();doc.add_paragraph('Synthetic replacement text');doc.save(replacement)
    dialog=RegulatoryCard(r.repo,approved,new_revision=True)
    dialog.sources['docx']=replacement
    assert dialog.status.currentData()=='draft' and dialog.readiness.currentData()=='final'
    assert dialog.save()
    pending=dialog.saved_version;replacement.unlink()
    assert pending.document_id==first.document_id and pending.revision==3
    assert r.repo.load(approved.id).status=='active'
    assert r.repo.read_file(first.id,'docx')==r.docx.read_bytes()
    assert Document(r.storage.root/pending.docx_path).paragraphs[0].text=='Synthetic replacement text'
    assert len(r.repo.history(first.document_id))==3
    card.close();dialog.close()


def test_template_replacement_preserves_previously_issued_document(records,tmp_path):
    from test_issued_documents import complete,draft,register
    r=complete(records);document=register(r,draft(r))
    original=r.repo.verify_document(document.id).read_bytes()
    version=r.repo.templates.load(document.template_id)
    old_template=r.repo.templates.source(version.id).path.read_bytes()
    source=tmp_path/'replacement.docx';doc=Document();doc.add_paragraph('New template {{ student.full_name }}');doc.save(source)
    replacement=r.repo.templates.register(source,version.document_type,version.variant,'Synthetic replacement')
    source.unlink()
    assert replacement.id!=version.id
    assert r.repo.load(document.id)==document
    assert r.repo.verify_document(document.id).read_bytes()==original
    assert r.repo.templates.source(version.id).path.read_bytes()==old_template


def test_migration19_separates_readiness_without_changing_ids_or_history(tmp_path,monkeypatch):
    from proficentr import database as module,regulatory_documents as regulatory
    from proficentr.database import Database
    folder=fixture_set(tmp_path/'source')
    with monkeypatch.context() as patch:
        patch.setattr(module,'MIGRATIONS',module.MIGRATIONS[:19])
        patch.setattr(regulatory,'FIELDS',tuple(k for k in regulatory.FIELDS if k!='readiness'))
        storage=prepare_storage(tmp_path/'managed')
        with open_database(storage) as db:
            import_set(db.connection,storage,folder)
            library=WorkingLibrary(db.connection,storage)
            item=next(i for i in catalog(db.connection) if i['code'].startswith('n03_'))
            legacy=dict(item);legacy.pop('workflow')
            library.install_local(legacy,library.templates.source(library.current(item['code'])['effective_version_id']).path.read_bytes())
            selected=library.current(item['code'])['effective_version_id']
            fields=','.join(row[1] for row in db.connection.execute('PRAGMA table_info(regulatory_versions)'))
            rows=db.connection.execute('SELECT '+fields+' FROM regulatory_versions').fetchall()
            statuses=db.connection.execute('SELECT * FROM regulatory_status_events').fetchall()
            file_bytes={p:p.read_bytes() for p in (storage.root/'organization'/'regulatory').glob('*')}
    shutil.rmtree(folder)
    with open_database(storage) as db:
        assert db.connection.execute('SELECT '+fields+' FROM regulatory_versions').fetchall()==rows
        assert db.connection.execute('SELECT * FROM regulatory_status_events').fetchall()==statuses
        assert db.connection.execute('SELECT readiness FROM regulatory_versions').fetchall()==[('final',)]
        assert all(p.read_bytes()==data for p,data in file_bytes.items())
        library=WorkingLibrary(db.connection,storage)
        assert library.current(item['code'])['effective_version_id']==selected
        assert library.item(item['code'])['workflow']==''
        assert library.generate(item['code'],context()).exists()
        assert not db.connection.execute('PRAGMA foreign_key_check').fetchall()
    import sqlite3
    backups=list((storage.database_path.parent/'migration-backups').glob('*.sqlite3'))
    assert any(sqlite3.connect(path).execute('SELECT max(version) FROM schema_migrations').fetchone()==(19,) for path in backups)


def test_source_name_collision_does_not_reassign_document_identity(tmp_path):
    folder=fixture_set(tmp_path/'source')
    second=folder/'Правила_second.docx';doc=Document();doc.add_paragraph('Distinct synthetic regulation');doc.save(second)
    storage=prepare_storage(tmp_path/'managed')
    with open_database(storage) as db:
        from proficentr.regulatory_documents import RegulatoryRepository
        import_set(db.connection,storage,folder);repo=RegulatoryRepository(db.connection,storage)
        before=repo.search();bytes_before={v.id:repo.read_file(v.id,'docx') for v in before}
        first=folder/'Положение_synthetic.docx';temporary=folder/'swap.tmp'
        first.rename(temporary);second.rename(first);temporary.rename(second)
        import_set(db.connection,storage,folder)
        assert repo.search()==before
        assert all(repo.read_file(v.id,'docx')==bytes_before[v.id] for v in before)
        assert len(db.connection.execute('SELECT id FROM regulatory_versions').fetchall())==2
