"""Read-only snapshot of operator queues, without opening document files."""

import sqlite3
from typing import NamedTuple


class WorkSummary(NamedTuple):
    no_contacts: int
    contracts: int
    enrollment: int
    assessment: int
    completion: int
    issuance: int


def work_summary(connection: sqlite3.Connection) -> WorkSummary:
    row = connection.execute("""
        SELECT
            (SELECT count(*) FROM students WHERE phone = '' AND email = ''),
            (SELECT count(*) FROM contracts WHERE state = 'draft'),
            (SELECT count(*) FROM enrollment_orders WHERE state IN ('draft', 'registered')),
            (SELECT count(*) FROM attestation_protocols WHERE state IN ('draft', 'registered')),
            (SELECT count(*) FROM completion_orders WHERE state IN ('draft', 'registered')),
            (SELECT count(*) FROM issued_documents WHERE state = 'draft')
    """).fetchone()
    return WorkSummary(*row)
