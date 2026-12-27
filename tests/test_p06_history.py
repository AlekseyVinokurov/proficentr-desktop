"""Corrections to live fields cannot rewrite already accepted or issued data."""
from datetime import date

import pytest

from test_contracts import records
from test_frdo_export import ready, create
from proficentr.backups import Backups, verify
from proficentr.frdo_submission import FrdoSubmissionRepository
from proficentr.frdo_templates import FrdoError


def test_employee_corrects_live_fields_preserving_accepted_package_and_document(ready):
    import secrets
    r = ready
    session = r.db.access
    password = secrets.token_urlsafe(20)
    session.create("Администратор", password, "admin")
    session.create("Оператор", password, "employee")
    session.login("Оператор", password)
    with pytest.raises(PermissionError):
        r.frdo.save_details(r.document.id, program={"dpo_area": "Тестовая область"},
                            expected_signature=r.review.signature, reason="Попытка изменения программы")
    package = create(r)
    data = r.exports.file(package.id).read_bytes()
    original = r.repo.verify_document(r.document.id).read_bytes()
    events = FrdoSubmissionRepository(r.exports)
    for state in ("sent", "accepted"):
        events.record(package.id, [r.document.id], state=state, event_date=date.today().isoformat(),
                      reference="Synthetic receipt", responsible="Тест")
    updated = r.frdo.save_details(r.document.id, training={"form": "Заочная"},
                                  expected_signature=r.review.signature, reason="Сверено с оригиналом")
    with pytest.raises(FrdoError, match="принят"):
        r.exports.create(r.exports.select([updated]), allow_reexport=True)
    assert r.exports.file(package.id).read_bytes() == data
    assert r.repo.verify_document(r.document.id).read_bytes() == original
    session.login("Администратор", password)
    assert session.audit("Сверено с оригиналом", "Оператор", "UPDATE")
    snapshot = Backups(r.storage, session).run()
    assert verify(snapshot)["files"][package.relative_path] == package.sha256
