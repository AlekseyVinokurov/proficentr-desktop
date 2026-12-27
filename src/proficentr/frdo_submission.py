"""Record operator evidence of FRDO submission; creating an XLSX is not acceptance."""
from datetime import date
from typing import NamedTuple

from proficentr.frdo_templates import FrdoError
from proficentr.students import iso_date

SUBMISSION_STATES = {'prepared':'Подготовлен', 'sent':'Направлен', 'accepted':'Принят', 'rejected':'Отклонён'}
TRANSITIONS = {'prepared': ('sent',), 'sent': ('sent','accepted','rejected'), 'rejected': ('sent',), 'accepted': ()}


class ExportEntry(NamedTuple):
    package_id: str
    number: int
    position: int
    signature: str
    state: str
    reference: str


def document_history(connection, document_id: int) -> list[ExportEntry]:
    """A registered document has one immutable issuer and issue year."""
    rows = connection.execute("""
        SELECT p.id, p.number, d.position, d.source_signature,
               coalesce(e.state, 'prepared'), coalesce(e.reference, '')
        FROM frdo_package_documents d
        JOIN frdo_packages p ON p.id = d.package_id
        LEFT JOIN frdo_submission_events e ON e.id = (
            SELECT max(id) FROM frdo_submission_events
            WHERE package_id = d.package_id AND document_id = d.document_id
        )
        WHERE d.document_id = ?
        ORDER BY p.number DESC
    """, (document_id,))
    return [ExportEntry(*row) for row in rows]


def current_export(history: list[ExportEntry]) -> ExportEntry | None:
    # Legacy packages can overlap. A later local file cannot cancel an external result.
    for state in ("accepted", "sent"):
        for entry in history:
            if entry.state == state:
                return entry
    return history[0] if history else None


def export_label(history: list[ExportEntry]) -> str:
    entry = current_export(history)
    if not entry:
        return "Нет пакета"
    label = SUBMISSION_STATES[entry.state]
    if entry.state == "prepared" and len(history) > 1 and history[1].state == "rejected":
        label = "После отклонения подготовлен"
    return f"{label} № {entry.number}"


class FrdoSubmissionRepository:
    def __init__(self, exports):
        self.exports = exports
        self.connection = exports.connection

    def history(self, package_id, document_id):
        return self.connection.execute(
            "SELECT event_date, state, reference, responsible FROM frdo_submission_events "
            "WHERE package_id=? AND document_id=? ORDER BY id DESC", (package_id, document_id)
        ).fetchall()

    def rows(self, package_id):
        return self.connection.execute("""
            SELECT d.document_id, coalesce((
                SELECT state FROM frdo_submission_events
                WHERE package_id=d.package_id AND document_id=d.document_id ORDER BY id DESC LIMIT 1
            ), 'prepared')
            FROM frdo_package_documents d WHERE d.package_id=? ORDER BY d.position
        """, (package_id,)).fetchall()

    def state(self, package_id, document_id):
        row = self.connection.execute('SELECT state FROM frdo_submission_events WHERE package_id=? AND document_id=? ORDER BY id DESC LIMIT 1',
                                      (package_id,document_id)).fetchone()
        return row[0] if row else 'prepared'

    def record(self, package_id, document_ids, *, state, event_date, reference, responsible):
        if state not in SUBMISSION_STATES or state=='prepared':
            raise FrdoError('Выберите направление, принятие или отклонение сведений.')
        if iso_date(event_date,'Дата результата ФРДО') > date.today():
            raise FrdoError('Дата результата ФРДО не может быть в будущем.')
        if any(type(v) is not str or not v.strip() or len(v)>2000 for v in (reference,responsible)):
            raise FrdoError('Укажите реквизиты подтверждения и ответственного (до 2000 знаков).')
        if not document_ids or len(set(document_ids))!=len(document_ids):
            raise FrdoError('Выберите непустой набор разных записей пакета.')
        if self.connection.in_transaction:
            raise FrdoError('Завершите текущую операцию с базой.')
        with self.connection:
            self.connection.execute('BEGIN IMMEDIATE')
            package = self.exports.load(package_id)
            self.exports.file(package_id)
            if event_date < package.created_at[:10]:
                raise FrdoError('Событие ФРДО не может предшествовать формированию пакета.')
            rows = dict(self.rows(package_id))
            pending_ids=[]
            for document_id in document_ids:
                duplicate=self.connection.execute('SELECT 1 FROM frdo_submission_events WHERE package_id=? AND document_id=? AND state=? AND event_date=? AND reference=? AND responsible=?',
                    (package_id,document_id,state,event_date,reference.strip(),responsible.strip())).fetchone()
                if duplicate:
                    continue
                if document_id not in rows or state not in TRANSITIONS[rows[document_id]]:
                    raise FrdoError('Недопустимый переход или запись не входит в выбранный пакет.')
                if state == "sent":
                    current = current_export(document_history(self.connection, document_id))
                    if current.package_id != package_id:
                        raise FrdoError(f"Для документа уже действует пакет № {current.number}. Откройте его в журнале.")
                latest = self.connection.execute('SELECT event_date FROM frdo_submission_events WHERE package_id=? AND document_id=? ORDER BY id DESC LIMIT 1',
                                                  (package_id,document_id)).fetchone()
                if latest and event_date < latest[0]:
                    raise FrdoError('Дата события не может предшествовать предыдущему событию.')
                pending_ids.append(document_id)
            self.connection.executemany('INSERT INTO frdo_submission_events '
                '(package_id,document_id,state,event_date,reference,responsible) VALUES (?,?,?,?,?,?)',
                [(package_id,key,state,event_date,reference.strip(),responsible.strip()) for key in pending_ids])
