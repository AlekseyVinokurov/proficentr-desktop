"""Current migrations preserve the N03 library and regulatory files from schema 18."""
import sqlite3
from proficentr import database as module
from proficentr.approved_documents import import_set
from proficentr.services import prepare_storage,open_database
from test_approved_documents import fixture_set


def test_migration18_to19_preserves_n03_versions_and_original_files(tmp_path,monkeypatch):
    source=fixture_set(tmp_path/'source')
    with monkeypatch.context() as patch:
        patch.setattr(module,'MIGRATIONS',module.MIGRATIONS[:18])
        from proficentr import regulatory_documents as regulatory
        patch.setattr(regulatory,'FIELDS',tuple(k for k in regulatory.FIELDS if k!='readiness'))
        storage=prepare_storage(tmp_path/'data')
        with open_database(storage) as db:
            import_set(db.connection,storage,source)
            tables=('document_templates','working_template_events','regulatory_documents','regulatory_versions','regulatory_status_events')
            columns={t:','.join(row[1] for row in db.connection.execute('PRAGMA table_info('+t+')')) for t in tables}
            before={t:db.connection.execute('SELECT '+columns[t]+' FROM '+t).fetchall() for t in tables}
            original={p:p.read_bytes() for parent in ('templates','organization') for p in (storage.root/parent).rglob('*') if p.is_file()}
    with open_database(storage) as db:
        assert db.connection.execute('SELECT max(version) FROM schema_migrations').fetchone()==(len(module.MIGRATIONS),)
        for table,rows in before.items():assert db.connection.execute('SELECT '+columns[table]+' FROM '+table).fetchall()==rows
        assert all(p.read_bytes()==data for p,data in original.items())
        assert db.connection.execute('PRAGMA foreign_key_check').fetchall()==[]
        assert db.connection.execute('SELECT count(*) FROM dpo_education_confirmations').fetchone()==(0,)
        assert db.connection.execute('SELECT count(*) FROM issued_document_supplements').fetchone()==(0,)
        assert db.connection.execute('SELECT count(*) FROM frdo_submission_events').fetchone()==(0,)
    backup=next((storage.database_path.parent/'migration-backups').glob('*.sqlite3'))
    with sqlite3.connect(backup) as db:assert db.execute('SELECT max(version) FROM schema_migrations').fetchone()==(18,)
