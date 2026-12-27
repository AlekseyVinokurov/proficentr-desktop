"""Release matrix runs without private Excel workbooks or approved local documents."""
from dataclasses import replace
import secrets

import pytest

from frdo_fixtures import preparation_template
from test_contracts import records, draft as contract_draft, register as register_contract
from test_issued_documents import complete, draft, register, event
from test_frdo_preparation import changes
from test_p054 import evidence
from proficentr.backups import Backups
from proficentr.counterparties import Counterparty
from proficentr.counterparty_repository import CounterpartyRepository
from proficentr.database import Database
from proficentr.frdo_export import FrdoExportRepository
from proficentr.frdo_submission import FrdoSubmissionRepository
from proficentr.frdo_templates import FrdoError
from proficentr.program_repository import ProgramRepository


@pytest.mark.parametrize("direction,kind", [("dpo", "dpo_upskilling"), ("dpo", "dpo_retraining"),
                                             ("po", "po_initial_training")])
@pytest.mark.parametrize("corporate", [False, True])
def test_rc_lifecycle(records, direction, kind, corporate):
    r = records
    db = r.db.connection
    session = r.db.access
    password = secrets.token_urlsafe(24)
    session.create("Первый", password, "admin")
    session.create("Второй", password, "employee")
    with db:
        db.execute("UPDATE training_center SET ogrn='1000000000000',kpp='000000001' WHERE id=1")
    programs = ProgramRepository(db)
    new = programs.save(replace(r.program, id=None, full_name="Программа RC", direction=direction, kind=kind, hours=250))
    r.program = programs.approve(new.id, "2019-01-01", "1", "2019-02-01")
    r.template("contract_legal" if corporate else "contract_person", direction)
    session.login("Второй", password)
    r.group = r.trainings.save_group(replace(r.group, program_id=new.id), change_program=True, reason="Выбор программы")
    customer = {}
    if corporate:
        company = CounterpartyRepository(db).save(Counterparty(kind="legal_entity", full_name="Тестовый заказчик"))
        customer = dict(customer_type="legal_entity", counterparty_id=company.id)
    assert register_contract(r, contract_draft(r, contract_date="2020-01-01", **customer)).number
    session.login("Первый", password)
    complete(r, direction, kind)
    exports = FrdoExportRepository(db, r.storage)
    source = r.source.parent / "Проверка.xlsx"
    source.write_bytes(preparation_template(direction))
    exports.preparation.templates.register(source, direction)
    session.login("Второй", password)
    r.document = register(r, draft(r, blank_series="ТЕСТ", blank_number="000001", document_date="2025-11-01"))
    key = r.document.id
    r.delivery.add(event(r.document, event_date="2025-11-02"))
    prep = exports.preparation
    review = prep.save_details(key, **changes(r), expected_signature=prep.review(key).signature, reason="Сверка")
    first = exports.create(exports.select([review]))[0]
    events = FrdoSubmissionRepository(exports)
    for state in ("sent", "rejected"):
        evidence(events, first, key, state)
    revised = prep.save_details(key, training={"funding": "Местный бюджет"},
                                expected_signature=review.signature, reason="Уточнение")
    corrected = exports.create(exports.select([revised]), allow_reexport=True)[0]
    for state in ("sent", "accepted"):
        evidence(events, corrected, key, state)
    assert first.sha256 != corrected.sha256
    session.login("Первый", password)
    programs.archive(new.id)
    assert session.audit("Уточнение")
    copies = Backups(r.storage, session)
    copies.restore(copies.run())
    with Database(r.storage.database_path) as reopened:
        reopened.access.login("Второй", password)
        restored = FrdoExportRepository(reopened.connection, r.storage)
        assert restored.load(first.id) == first and restored.load(corrected.id) == corrected
        assert restored.file(first.id).is_file() and restored.file(corrected.id).is_file()
        updated = restored.preparation.save_details(key, training={"form": "Заочная"},
            expected_signature=restored.preparation.review(key).signature, reason="Сверка с оригиналом")
        with pytest.raises(FrdoError, match="принят"):
            restored.create(restored.select([updated]), allow_reexport=True)
