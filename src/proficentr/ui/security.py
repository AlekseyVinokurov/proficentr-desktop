"""Local sign-in, session controls and administration."""
from pathlib import Path
import sqlite3

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
    QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from proficentr.backups import Backups
from proficentr.ui.groups_page import make_table, fill_table, selected_id


def correction_reason(parent, repository, required):
    if not required or not getattr(repository.connection, "session", None):
        return ""
    reason, ok = QInputDialog.getText(parent, "Изменение сведений",
        "Укажите причину без персональных данных и паролей")
    return reason if ok else None


def credentials(session, parent=None, *, mode="login", login="", key=None, ready=None):
    initial = not session.initialized
    dialog = QDialog(parent)
    titles = {"login": "Вход", "create": "Новая учётная запись", "change": "Смена пароля", "reset": "Сброс пароля"}
    dialog.setWindowTitle("Первый администратор" if initial else titles[mode])
    form = QFormLayout(dialog)
    user = QLineEdit(login)
    user.setReadOnly(bool(login))
    form.addRow("Логин", user)
    role = QComboBox()
    role.addItem("Сотрудник", "employee")
    role.addItem("Администратор", "admin")
    if mode == "create":
        form.addRow("Роль", role)
    current, password, confirm = QLineEdit(), QLineEdit(), QLineEdit()
    for edit in (current, password, confirm):
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        edit.setMaxLength(257)
    if mode == "change":
        form.addRow("Текущий пароль", current)
    new = initial or mode != "login"
    form.addRow("Новый пароль (12–256 знаков)" if new else "Пароль", password)
    if new:
        form.addRow("Повторите пароль", confirm)
    error = QLabel()
    error.setWordWrap(True)
    form.addRow(error)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
    form.addRow(buttons)

    def submit():
        try:
            if new and password.text() != confirm.text():
                raise ValueError("Пароли не совпадают.")
            if initial or mode == "create":
                session.create(user.text(), password.text(), "admin" if initial else role.currentData())
            elif mode == "login":
                session.login(user.text(), password.text())
            else:
                session.password(key, password.text(), current.text())
            dialog.accept()
        except (ValueError, OSError, sqlite3.Error) as exc:
            error.setText(str(exc) if isinstance(exc, ValueError) else "Не удалось выполнить вход или изменение. Проверьте права и доступность базы.")
            password.clear()
            confirm.clear()
            current.clear()
            if mode == "login":
                buttons.setEnabled(False)
                QTimer.singleShot(1500, lambda: buttons.setEnabled(True))

    buttons.accepted.connect(submit)
    buttons.rejected.connect(dialog.reject)
    (user if not login else current if mode == "change" else password).setFocus()
    if ready:
        from proficentr.updater import acknowledge
        dialog.show()
        dialog.repaint()
        acknowledge(ready)
    return dialog.exec() == QDialog.DialogCode.Accepted


def button(layout, label, action):
    widget = QPushButton(label)
    widget.clicked.connect(action)
    layout.addWidget(widget)
    return widget


class Administration(QTabWidget):
    def __init__(self, service):
        super().__init__()
        self.service = service
        self.session = service.session
        self.session.require(admin=True)
        accounts = QWidget()
        layout = QVBoxLayout(accounts)
        self.users = make_table(("Логин", "Роль", "Доступ"))
        layout.addWidget(self.users)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        button(actions, "Создать", self.create)
        button(actions, "Включить / отключить", self.toggle)
        button(actions, "Сбросить пароль", self.reset)
        self.addTab(accounts, "Учётные записи")
        self.reload_users()
        history = QWidget()
        layout = QVBoxLayout(history)
        row = QHBoxLayout()
        self.query, self.actor, self.operation = QLineEdit(), QLineEdit(), QLineEdit()
        for edit, label in ((self.query, "Дата, объект, ID, причина"), (self.actor, "Логин"), (self.operation, "Операция")):
            edit.setPlaceholderText(label)
            edit.returnPressed.connect(self.search)
            row.addWidget(edit)
        button(row, "Найти", self.search)
        layout.addLayout(row)
        layout.addWidget(QLabel("Последние 500 совпадений. Полное значение доступно во всплывающей подсказке."))
        self.table = make_table(("Дата UTC", "Логин", "Операция", "Объект", "ID", "Изменения", "Причина"))
        layout.addWidget(self.table)
        self.addTab(history, "Журнал")
        self.currentChanged.connect(lambda index: self.search() if index == 1 else None)
        self.backup_page()

    def reload_users(self):
        users = self.session.accounts()
        self.rows = {key: (login, active) for key, login, role, active in users}
        fill_table(self.users, [(key, login, "Администратор" if role == "admin" else "Сотрудник",
                   "Активен" if active else "Отключён") for key, login, role, active in users])

    def create(self):
        if credentials(self.session, self, mode="create"):
            self.reload_users()

    def toggle(self):
        key = selected_id(self.users)
        if key is not None:
            try:
                self.session.set_active(key, not self.rows[key][1])
                self.reload_users()
            except (ValueError, PermissionError) as exc:
                QMessageBox.warning(self, "Учётные записи", str(exc))

    def reset(self):
        key = selected_id(self.users)
        if key is not None:
            mode = "change" if key == self.session.user.id else "reset"
            credentials(self.session, self, mode=mode, key=key, login=self.rows[key][0])

    def search(self):
        rows = self.session.audit(self.query.text(), self.actor.text(), self.operation.text())
        fill_table(self.table, [(i, *row) for i, row in enumerate(rows)])

    def backup_page(self):
        page = QWidget()
        form = QFormLayout(page)
        folder, hours, retention, last = self.service.policy()
        self.folder = QLineEdit(folder)
        row = QHBoxLayout()
        row.addWidget(self.folder)
        button(row, "Выбрать", self.choose)
        form.addRow("Папка копий", row)
        self.hours = QSpinBox()
        self.hours.setRange(0, 720)
        self.hours.setValue(hours)
        self.keep = QSpinBox()
        self.keep.setRange(1, 365)
        self.keep.setValue(retention)
        form.addRow("Интервал в часах (0 — отключить)", self.hours)
        form.addRow("Количество копий", self.keep)
        actions = QHBoxLayout()
        button(actions, "Сохранить", self.configure)
        button(actions, "Создать копию", lambda: self.backup(False))
        button(actions, "Восстановить…", self.restore)
        form.addRow(actions)
        self.status = QLabel("Последняя успешная копия UTC — " + (last or "пока нет"))
        self.status.setWordWrap(True)
        form.addRow(self.status)
        self.addTab(page, "Резервирование")

    def choose(self):
        path = QFileDialog.getExistingDirectory(self, "Отдельная папка для копий")
        if path:
            self.folder.setText(path)

    def configure(self):
        try:
            self.service.configure(self.folder.text(), self.hours.value(), self.keep.value())
            self.status.setText("Настройки сохранены. Последняя копия UTC — " + (self.service.policy()[3] or "пока нет"))
        except (ValueError, OSError, sqlite3.Error) as exc:
            QMessageBox.warning(self, "Настройки копий", str(exc))

    def backup(self, automatic):
        run_backup(self.service, self.window(), automatic, self.status)

    def restore(self):
        window = self.window()
        if not window.settings_page.confirm_leave():
            return
        path = QFileDialog.getExistingDirectory(self, "Выберите папку конкретной копии с snapshot.json")
        if not path:
            return
        answer = QMessageBox.question(self, "Восстановление",
            "Восстановить данные и учётные записи на дату копии? Текущее хранилище будет сохранено отдельно. "
            "После восстановления потребуется повторный запуск.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            previous = self.service.restore(Path(path))
            QMessageBox.information(self, "Восстановление", f"Готово. Прежнее хранилище сохранено в {previous}. Запустите программу снова.")
        except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
            QMessageBox.critical(self, "Восстановление", f"Операция не завершена. Проверьте копию и доступ к диску. {exc}")
        QApplication.instance().quit()


def run_backup(service, window, automatic, label=None):
    if not service.session.user or not window.isVisible() or QApplication.activeModalWidget():
        return
    try:
        if service.run(automatic=automatic):
            message = "Последняя успешная копия UTC — " + service.policy()[3]
            window.statusBar().showMessage(message)
            if label:
                label.setText(message)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        message = "Не удалось завершить резервирование. Проверьте свободное место, архив и доступ к папке."
        if label:
            label.setText(message + " " + str(exc))
        QMessageBox.warning(window, "Резервирование", message)


def attach_session(window, database, storage):
    session = database.access
    user = session.require()
    settings = window.settings_page
    service = Backups(storage, session)
    controls = QWidget()
    row = QHBoxLayout(controls)
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(QLabel(user.login))
    button(row, "Сменить пароль", lambda: credentials(session, window, mode="change", login=user.login, key=user.id))

    def lock():
        app = QApplication.instance()
        app.setQuitOnLastWindowClosed(False)
        window.hide()
        session.lock()
        if credentials(session, login=user.login) and session.user.id == user.id:
            window.show()
            app.setQuitOnLastWindowClosed(True)
        else:
            app.quit()

    button(row, "Блокировка", lock).setShortcut("Ctrl+L")
    window.statusBar().addPermanentWidget(controls)
    status = None
    if session.admin:
        admin = Administration(service)
        settings.tabs.addTab(admin, "Администрирование")
        status = admin.status
    else:
        for index in (0, 1, 3, 4, 5):
            settings.tabs.setTabVisible(index, False)
            settings.tabs.widget(index).setEnabled(False)
        settings.tabs.setCurrentWidget(settings.about_page)
        window.frdo_preparation_page.restore_button.setEnabled(False)
        window.frdo_preparation_page.templates_button.setText("Нужен администратор")
        window.frdo_preparation_page.templates_button.setEnabled(False)
    timer = QTimer(window)
    timer.timeout.connect(lambda: run_backup(service, window, True, status))
    timer.start(15 * 60 * 1000)
    initial = QTimer(window)
    initial.setSingleShot(True)
    initial.timeout.connect(lambda: run_backup(service, window, True, status))
    initial.start(2000)
