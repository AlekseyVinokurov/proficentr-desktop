"""Import approved DOCX locally; never package the source set or generated files."""
import argparse
from getpass import getpass
from proficentr.instance import storage_lock
import json
import os
from pathlib import Path

from proficentr.approved_documents import import_set
from proficentr.database import Database
from proficentr.services import prepare_storage
from proficentr.settings import save_directory
from proficentr.storage import Storage, backup_database
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--storage', type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    root = args.storage.absolute()
    if any(path.is_symlink() for path in (root, *root.parents)):
        parser.error('Storage must not use symbolic links.')
    if (root / 'database' / 'proficentr.sqlite3').is_file():
        storage = Storage(root)
        storage.require_available()
    else:
        storage = prepare_storage(root)
    with storage_lock(storage.root), Database(storage.database_path, create=False) as db:
        if db.connection.session:
            db.access.login(input("Логин администратора: "), getpass("Пароль: "))
            db.access.require(admin=True)
        backup = storage.root / 'exports' / ('before-N03-' + uuid4().hex + '.sqlite3')
        backup_database(db.connection, backup)
        result = import_set(db.connection, storage, args.source)
    save_directory(storage.root)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
