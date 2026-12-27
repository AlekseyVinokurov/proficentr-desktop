"""Per-connection local sessions and transactional change history."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import hmac
import json
import re
import secrets
import sqlite3

ROUNDS = 600_000
ADMIN_TABLES = frozenset("""
training_center document_templates frdo_templates admission_rules admission_rule_history
regulatory_documents regulatory_versions regulatory_status_events regulatory_links
programs program_files program_revisions working_template_events backup_policy schema_migrations
""".split())
PRIVATE = {"accounts", "audit_events", "update_permits", "storage_identity"}
SAFE = {"effective", "expires", "archived", "root", "program_id", "state", "status", "kind", "direction", "active", "hours", "version", "role",
        "program_kind", "customer_type", "revision", "result", "position", "number",
        "start_date", "end_date", "document_date", "signed_date", "total_cents"}


class Connection(sqlite3.Connection):
    session = None


@dataclass(frozen=True)
class User:
    id: int
    login: str
    role: str
    revision: int


def _credentials(password: str):
    if not 12 <= len(password) <= 256 or not password.strip():
        raise ValueError("Пароль должен содержать от 12 до 256 символов.")
    salt = secrets.token_bytes(16)
    return salt, hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ROUNDS), ROUNDS


def require_admin(connection):
    session = getattr(connection, "session", None)
    if session:
        session.require(admin=True)
    elif connection.execute("SELECT 1 FROM sqlite_master WHERE name='accounts'").fetchone() and connection.execute(
            "SELECT 1 FROM accounts LIMIT 1").fetchone():
        raise PermissionError("Войдите как администратор.")


@contextmanager
def correction(connection, reason: str, required: bool):
    session = getattr(connection, "session", None)
    if not session:
        yield
        return
    session.require()
    if required and not reason.strip():
        raise ValueError("Укажите причину исправления.")
    if len(reason) > 300:
        raise ValueError("Причина исправления должна содержать не более 300 символов.")
    previous = session.reason
    session.reason = reason.strip()
    try:
        yield
    finally:
        session.reason = previous


class Access:
    def __init__(self, connection: Connection):
        self.db = connection
        self.user = None
        self.reason = ""
        self._internal = False
        self._triggers = set()
        if connection.session is not None:
            raise RuntimeError("Сеанс уже создан.")
        self._install_audit()
        connection.session = self
        connection.set_authorizer(self._authorize)

    @contextmanager
    def _trusted(self):
        previous = self._internal
        self._internal = True
        try:
            yield
        finally:
            self._internal = previous

    def _authorize(self, op, table, field, schema, source):
        if self._internal or op in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT):
            return sqlite3.SQLITE_OK
        if not self.user:
            return sqlite3.SQLITE_DENY
        if table in PRIVATE:
            # SQLite checks the parent key when an administrator links a program to its approver.
            if self.admin and op == sqlite3.SQLITE_READ and table == "accounts" and field == "id":
                return sqlite3.SQLITE_OK
            if source == "audit_no_replace" and op == sqlite3.SQLITE_READ and table == "audit_events":
                return sqlite3.SQLITE_OK
            if source in self._triggers and (table, op) in (
                ("audit_events", sqlite3.SQLITE_INSERT), ("accounts", sqlite3.SQLITE_READ)
            ):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        if op in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
            if table in ADMIN_TABLES and self.user.role != "admin":
                return sqlite3.SQLITE_DENY
        elif op not in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                         sqlite3.SQLITE_RECURSIVE, sqlite3.SQLITE_PRAGMA):
            return sqlite3.SQLITE_DENY
        if op == sqlite3.SQLITE_PRAGMA and table not in ("database_list", "table_info", "foreign_keys", "page_size",
                "page_count", "integrity_check", "foreign_key_check", "data_version", "journal_mode"):
            return sqlite3.SQLITE_DENY
        if op == sqlite3.SQLITE_PRAGMA and field and table != "table_info":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def _install_audit(self):
        self.db.create_function("actor_id", 0, lambda: self.user.id)
        self.db.create_function("actor_revision", 0, lambda: self.user.revision)
        self.db.create_function("audit_reason", 0, lambda: self.reason)
        self.db.create_function("audit_delta", -1, self._delta)
        tables = self.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        for table, in tables.fetchall():
            if table in PRIVATE or table == "schema_migrations" or not re.fullmatch("[a-z_]+", table):
                continue
            columns = [r[1] for r in self.db.execute("SELECT * FROM pragma_table_info(?)", (table,))]
            for operation in ("INSERT", "UPDATE", "DELETE"):
                name = f"log_{table}_{operation}"
                self._triggers.add(name)
                ref = "OLD" if operation == "DELETE" else "NEW"
                key = ".".join([ref, "id" if "id" in columns else "rowid"])
                args = []
                for column in columns:
                    if not re.fullmatch("[a-z0-9_]+", column):
                        raise ValueError("Некорректная структура таблицы.")
                    args.extend((f"'{column}'", f'OLD."{column}"' if operation != "INSERT" else "NULL",
                                 f'NEW."{column}"' if operation != "DELETE" else "NULL"))
                # Keep each function below SQLite's argument limit on older Windows runtimes.
                chunks = [f"audit_delta({','.join(args[i:i+90])})" for i in range(0, len(args), 90)]
                delta = chunks[0]
                for chunk in chunks[1:]:
                    delta = f"json_patch({delta},{chunk})"
                self.db.execute(f"""CREATE TEMP TRIGGER {name} AFTER {operation} ON main."{table}"
                    BEGIN
                      SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM accounts WHERE id=actor_id()
                        AND revision=actor_revision() AND active=1) THEN RAISE(ABORT,'Session expired') END;
                      INSERT INTO audit_events(actor,operation,entity,entity_id,changes,reason)
                        VALUES(actor_id(),'{operation}','{table}',{key},{delta},audit_reason());
                    END""")  # nosec B608 # Validated schema names, no user input.

    @staticmethod
    def _delta(*args):
        result = {}
        for field, old, new in zip(args[::3], args[1::3], args[2::3]):
            if old != new:
                result[field] = [old, new] if field in SAFE or field.endswith("_id") else "изменено"
        return json.dumps(result, ensure_ascii=False)

    @property
    def initialized(self):
        with self._trusted():
            return bool(self.db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone())

    def require(self, admin=False):
        user = self.user
        with self._trusted():
            if not user or not self.db.execute(
                "SELECT 1 FROM accounts WHERE id=? AND revision=? AND active=1", (user.id, user.revision)
            ).fetchone():
                raise PermissionError("Сеанс заблокирован. Выполните вход.")
        if admin and user.role != "admin":
            raise PermissionError("Операция доступна только администратору.")
        return user

    @property
    def admin(self):
        return bool(self.user and self.user.role == "admin")

    @contextmanager
    def _write(self):
        if self.db.in_transaction:
            raise ValueError("Завершите текущую операцию.")
        previous = self.user
        try:
            with self._trusted(), self.db:
                self.db.execute("BEGIN IMMEDIATE")
                yield
        except BaseException:
            self.user = previous
            raise

    def _event(self, operation, entity, key, changes=None):
        self.db.execute("INSERT INTO audit_events(actor,operation,entity,entity_id,changes) VALUES(?,?,?,?,?)",
                        (self.user.id if self.user else None, operation, entity, key, json.dumps(changes or {})))

    def event(self, operation, entity="storage", key=""):
        with self._write():
            self.require()
            self._event(operation, entity, key)

    def create(self, login: str, password: str, role: str):
        login = login.strip()
        if not re.fullmatch(r"[\w.-]{1,64}", login) or role not in ("admin", "employee"):
            raise ValueError("Проверьте роль и логин. Допустимы буквы, цифры, точка, дефис и подчёркивание.")
        with self._write():
            first = not self.initialized
            if not first:
                self.require(admin=True)
            elif role != "admin":
                raise ValueError("Первым создайте администратора.")
            try:
                key = self.db.execute("INSERT INTO accounts(login,login_key,role,salt,digest,rounds) VALUES(?,?,?,?,?,?)",
                                      (login, login.casefold(), role, *_credentials(password))).lastrowid
            except sqlite3.IntegrityError:
                raise ValueError("Логин уже занят.") from None
            if first:
                self.user = User(key, login, role, 1)
                if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='program_revisions'").fetchone():
                    self.db.execute("""INSERT INTO program_revisions(id,root,state,archived)
                        SELECT id,id,'review',1-active FROM programs WHERE id NOT IN (SELECT id FROM program_revisions)""")
            self._event("Создание", "accounts", key, {"role": role})
        return key

    def _verify(self, login, password):
        row = self.db.execute("SELECT id,login,role,revision,salt,digest,rounds,active FROM accounts WHERE login_key=?",
                              (login.strip().casefold(),)).fetchone()
        salt, expected, rounds = row[4:7] if row else (bytes(16), bytes(32), ROUNDS)
        actual = hashlib.pbkdf2_hmac("sha256", password[:257].encode(), salt, rounds)
        if not hmac.compare_digest(actual, expected) or not row or not row[7]:
            raise ValueError("Неверный логин или пароль, либо учётная запись отключена.")
        return User(*row[:4])

    def login(self, login: str, password: str):
        self.user = None
        with self._write():
            self.user = self._verify(login, password)
            self._event("Вход", "accounts", self.user.id)
        return self.user

    def lock(self):
        try:
            if self.user:
                self.event("Блокировка", "accounts", self.user.id)
        finally:
            self.user = None

    def accounts(self):
        self.require(admin=True)
        with self._trusted():
            return self.db.execute("SELECT id,login,role,active FROM accounts ORDER BY login_key").fetchall()

    def set_active(self, key: int, active: bool):
        with self._write():
            self.require(admin=True)
            if key == self.user.id:
                raise ValueError("Нельзя отключить собственную запись или последнего администратора.")
            try:
                changed = self.db.execute("UPDATE accounts SET active=?,revision=revision+1 WHERE id=? AND active<>?",
                                          (active, key, active)).rowcount
            except sqlite3.IntegrityError:
                raise ValueError("Нельзя отключить последнего администратора.") from None
            if changed:
                self._event("Доступ", "accounts", key, {"active": [not active, active]})

    def password(self, key: int, new: str, current: str | None = None):
        with self._write():
            user = self.require()
            if user.id == key:
                self._verify(user.login, current or "")
            else:
                self.require(admin=True)
            if not self.db.execute("UPDATE accounts SET salt=?,digest=?,rounds=?,revision=revision+1 WHERE id=?",
                                   (*_credentials(new), key)).rowcount:
                raise ValueError("Учётная запись не найдена.")
            self._event("Смена пароля" if key == user.id else "Сброс пароля", "accounts", key)
        if key == user.id:
            self.user = User(key, user.login, user.role, user.revision + 1)

    def audit(self, query="", actor="", operation=""):
        self.require(admin=True)
        with self._trusted():
            return self.db.execute("""SELECT e.created_at,a.login,e.operation,e.entity,e.entity_id,e.changes,e.reason
                FROM audit_events e JOIN accounts a ON e.actor=a.id
                WHERE instr(a.login,?) AND instr(e.operation,?) AND
                instr(e.entity||' '||e.entity_id||' '||e.reason||' '||e.created_at||' '||e.changes,?)
                ORDER BY e.id DESC LIMIT 500""", (actor, operation, query)).fetchall()
