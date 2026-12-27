"""Транзакционный справочник программ без физического удаления."""

from dataclasses import asdict, replace
import sqlite3
from datetime import date
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from proficentr.access import require_admin
from proficentr.issued_documents import document_kind
from proficentr.storage import Storage

from proficentr.programs import DIRECTIONS, Program, validate_program

FIELDS = tuple(asdict(Program()))
DATA_FIELDS = FIELDS[1:]


class DuplicateProgramError(Exception):
    def __init__(self, matches: list[Program]):
        super().__init__("Найдены программы с совпадающим наименованием или кодом. Проверьте вид и редакцию.")
        self.matches = matches


class ProgramRepositoryError(Exception):
    """Диагностика без исходных сообщений SQLite и содержимого карточек."""


class ProgramRepository:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        connection.create_function("program_casefold", 1, lambda text: " ".join(text.split()).casefold(), deterministic=True)

    def _select(self, condition="1", parameters=()) -> list[Program]:
        try:
            rows = self.connection.execute(
                f"SELECT {', '.join(FIELDS)} FROM programs WHERE {condition} "  # nosec B608 # Fixed fields and internal conditions; values are bound parameters.
                "ORDER BY program_casefold(full_name), id", parameters,
            ).fetchall()
            return [Program(**(dict(zip(FIELDS, row)) | {"active": bool(row[-1])})) for row in rows]
        except sqlite3.Error:
            raise ProgramRepositoryError("Не удалось прочитать реестр программ. Проверьте доступность базы.") from None

    def load(self, program_id: int) -> Program:
        rows = self._select("id = ?", (program_id,))
        if not rows:
            raise ProgramRepositoryError("Карточка программы не найдена.")
        return rows[0]

    def search(self, query: str = "", *, direction: str | None = None, active: bool | None = True) -> list[Program]:
        if direction is not None and direction not in DIRECTIONS:
            raise ValueError("Неизвестное направление программ.")
        if active is not None and type(active) is not bool:
            raise ValueError("Неизвестный фильтр активности.")
        query = " ".join(query.split()).casefold()
        rows = self._select(
            "(? = '' OR instr(program_casefold(full_name), ?) > 0 OR instr(program_casefold(short_name), ?) > 0 "
            "OR instr(program_casefold(code), ?) > 0) AND (? IS NULL OR direction = ?) AND (? IS NULL OR active = ?)",
            (query, query, query, query, direction, direction, active, active),
        )

        if self.managed and not self.admin:
            return [p for p in rows if self.status(p) == "Активная"]
        return rows

    def find_duplicates(self, program: Program) -> list[Program]:
        # Archived entries also participate. Different editions may be saved explicitly.
        return self._select(
            "id != ? AND (program_casefold(full_name) = ? OR (? != '' AND program_casefold(code) = ?))",
            (program.id or 0, program.full_name.casefold(), program.code, program.code.casefold()),
        )

    def save(self, program: Program, *, reason: str = "", allow_duplicates=False, revision_of=None) -> Program:
        require_admin(self.connection)
        program = validate_program(program)
        if self.connection.in_transaction:
            raise ProgramRepositoryError("Завершите текущую операцию с базой перед сохранением.")
        try:
            from proficentr.access import correction
            with correction(self.connection, reason, program.id is not None), self.connection:
                self.connection.execute("BEGIN IMMEDIATE")
                if self.managed:
                    if program.id is not None:
                        self.require_editable(program.id)
                    program.active = False
                matches = self.find_duplicates(program)
                if matches and not allow_duplicates:
                    raise DuplicateProgramError(matches)
                values = asdict(program)
                parameters = tuple(values[field] for field in DATA_FIELDS)
                if program.id is None:
                    cursor = self.connection.execute(
                        f"INSERT INTO programs ({', '.join(DATA_FIELDS)}) VALUES ({', '.join('?' for _ in DATA_FIELDS)})",  # nosec B608 # Fixed fields; bound values.
                        parameters,
                    )
                    program.id = cursor.lastrowid
                    if self.managed:
                        root = self.revision(revision_of)[0] if revision_of else program.id
                        self.connection.execute("INSERT INTO program_revisions(id,root,state) VALUES(?,?,'draft')",
                                                (program.id, root))
                else:
                    cursor = self.connection.execute(
                        f"UPDATE programs SET {', '.join(field + ' = ?' for field in DATA_FIELDS)} WHERE id = ?",  # nosec B608 # Fixed fields; bound values.
                        (*parameters, program.id),
                    )
                    if cursor.rowcount != 1:
                        raise ProgramRepositoryError("Карточка программы не найдена; изменения не сохранены.")
            return program
        except OverflowError:
            raise ProgramRepositoryError("Указанное число часов слишком велико для сохранения.") from None
        except sqlite3.Error:
            raise ProgramRepositoryError("Не удалось сохранить программу. Изменения не применены. Проверьте доступность базы.") from None

    def set_active(self, program_id: int, active: bool) -> Program:
        require_admin(self.connection)
        if type(active) is not bool:
            raise ValueError("Выберите статус программы: активная или архивная.")
        if self.connection.in_transaction:
            raise ProgramRepositoryError("Завершите текущую операцию с базой перед изменением статуса.")
        try:
            with self.connection:
                self.connection.execute("BEGIN IMMEDIATE")
                program = self.load(program_id)
                if self.managed and active:
                    _, state, _, _, archived = self.revision(program_id)
                    if state != "approved" or archived:
                        raise ValueError("Сначала верните программу из архива и утвердите её.")
                self.connection.execute("UPDATE programs SET active = ? WHERE id = ?", (active, program_id))
            return replace(program, active=active)
        except sqlite3.Error:
            raise ProgramRepositoryError("Не удалось изменить статус программы. Изменения не применены.") from None

    @property
    def managed(self):
        return getattr(self.connection, "session", None) is not None

    @property
    def admin(self):
        return not self.managed or self.connection.session.admin

    def revision(self, key):
        row = self.connection.execute(
            "SELECT root,state,effective,expires,archived FROM program_revisions WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("Уточните сведения о программе у администратора.")
        return row

    def status(self, program):
        if not self.managed:
            return "Активная" if program.active else "Архивная"
        _, state, start, end, archived = self.revision(program.id)
        if archived:
            return "Архивная"
        if state != "approved":
            return "Черновик" if state == "draft" else "На проверке"
        return "Активная" if program.active else "Неактивная"

    def eligible(self, program, day):
        if not self.managed:
            return program.active
        _, state, start, end, archived = self.revision(program.id)
        return (program.active and not archived and state == "approved"
                and start <= day and (not end or day <= end))

    def require_effective(self, key, day):
        if not self.managed:
            require_admin(self.connection)
            return
        self.connection.session.require()
        if not self.eligible(self.load(key), day):
            raise ValueError(f"На дату начала {day} нужна активная утверждённая программа. Проверьте срок действия редакции № {key}.")

    def require_editable(self, key):
        require_admin(self.connection)
        if not self.managed:
            return
        _, state, _, _, archived = self.revision(key)
        if archived or state == "approved":
            raise ValueError("Редакция защищена. Создайте новую редакцию.")

    def duplicate(self, key, *, revision=False):
        require_admin(self.connection)
        draft = replace(self.load(key), id=None, approval_date="", approval_number="",
                        approval_details="", edition="", active=False)
        return self.save(draft, allow_duplicates=True, revision_of=key if revision else None,
                         reason=f"Новая редакция № {key}" if revision else f"Копия № {key}")

    @staticmethod
    def _identity(program):
        return (program.kind, program.hours, *(field.strip().casefold() for field in (
            program.full_name, program.code, program.qualification, program.grade, program.edition,
            program.po_profession, program.dpo_area, program.dpo_group)))

    def approve(self, key, approved, number, effective, expires=""):
        user = self.connection.session.require(admin=True)
        for value in (approved, effective, *([expires] if expires else [])):
            try:
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError
            except ValueError:
                raise ValueError("Укажите даты утверждения и действия в формате ГГГГ-ММ-ДД.") from None
        if not number.strip() or effective < approved or (expires and expires < effective):
            raise ValueError("Укажите номер приказа. Проверьте порядок дат утверждения, начала и окончания действия.")
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.require_editable(key)
            program = validate_program(self.load(key))
            document_kind(program.direction, program.kind)
            root = self.revision(key)[0]
            for other in self.find_duplicates(program):
                other_root, state, _, _, archived = self.revision(other.id)
                if (root != other_root and state == "approved" and not archived
                        and self._identity(program) == self._identity(other)):
                    raise ValueError(f"Совпадает программа № {other.id}. Проверьте код, вид, часы и редакцию.")

            for file_id, *_ in self.files(key):
                self.read_file(file_id)
            self.connection.execute("UPDATE programs SET active=1,approval_date=?,approval_number=? WHERE id=?",
                                    (approved, number.strip(), key))
            self.connection.execute("""UPDATE program_revisions SET state='approved',effective=?,expires=?,
                                      approved_by=? WHERE id=?""", (effective, expires, user.id, key))
        return self.load(key)

    def archive(self, key, archived=True):
        require_admin(self.connection)
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.revision(key)
            self.connection.execute("UPDATE programs SET active=0 WHERE id=?", (key,))
            self.connection.execute("UPDATE program_revisions SET archived=? WHERE id=?", (archived, key))

    def history(self, key):
        require_admin(self.connection)
        return self._select("id IN (SELECT id FROM program_revisions WHERE root=?)", (self.revision(key)[0],))

    def files(self, key):
        return self.connection.execute("""SELECT id,original_name,uploaded_at,actor,sha256 FROM program_files
                                        WHERE program_id=? ORDER BY id DESC""", (key,)).fetchall()

    def _path(self, relative):
        database = Path(self.connection.execute("PRAGMA database_list").fetchone()[2])
        storage = Storage(database.parent.parent)
        storage.require_available()
        path = storage.root / relative
        if (path.parent != storage.root / "attachments" or path.resolve() != path
                or path.is_symlink() or path.parent.is_symlink()):
            raise ValueError("Недопустимый путь вложения программы.")
        return path

    def read_file(self, file_id):
        self.connection.session.require()
        relative, digest = self.connection.execute(
            "SELECT relative_path,sha256 FROM program_files WHERE id=?", (file_id,)).fetchone()
        data = self._path(relative).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError("Контрольная сумма файла программы не совпадает.")
        return data

    def attach(self, key, source):
        from proficentr.regulatory_documents import RegulatoryRepository
        user = self.connection.session.require(admin=True)
        source = Path(source)
        suffix = source.suffix.lower()
        if suffix not in (".pdf", ".docx"):
            raise ValueError("Выберите файл PDF или DOCX.")
        data = RegulatoryRepository.import_bytes(source, suffix[1:])
        relative = "attachments/" + uuid4().hex + suffix
        path = self._path(relative)
        owned = False
        try:
            with self.connection:
                self.connection.execute("BEGIN IMMEDIATE")
                self.require_editable(key)
                with path.open("xb") as stream:
                    owned = True
                    stream.write(data)
                cursor = self.connection.execute("""INSERT INTO program_files
                    (program_id,original_name,relative_path,sha256,actor) VALUES(?,?,?,?,?)""",
                    (key, source.name, relative, sha256(data).hexdigest(), user.id))
                self.read_file(cursor.lastrowid)
                return cursor.lastrowid
        except Exception:
            if owned:
                path.unlink(missing_ok=True)
            raise
