"""Реестр программ с фильтрами и архивированием без удаления."""

import sqlite3
from pathlib import Path
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QMenu, QInputDialog
from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHeaderView, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from proficentr.programs import DIRECTIONS, KINDS
from proficentr.program_repository import ProgramRepositoryError
from proficentr.ui.program_dialog import ProgramDialog


class ProgramsPage(QWidget):
    def __init__(self, repository):
        super().__init__()
        self.repository = repository
        self.managed = bool(repository and repository.managed)
        self.admin = bool(repository and repository.admin)
        layout = QVBoxLayout(self)
        title = QLabel("Программы")
        font = title.font()
        font.setPointSize(20)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        self.search = QLineEdit()
        self.search.setAccessibleName("Поиск программ")
        self.search.setPlaceholderText("Поиск по наименованию или внутреннему коду")
        layout.addWidget(self.search)
        filters = QHBoxLayout()
        self.direction_filter = QComboBox()
        self.direction_filter.setAccessibleName("Фильтр направления программ")
        self.direction_filter.addItem("Все", None)
        for key, text in DIRECTIONS.items():
            self.direction_filter.addItem(text, key)
        self.active_filter = QComboBox()
        self.active_filter.setAccessibleName("Фильтр активности программ")
        for text, value in (("Активные", True), ("Архивные", False), ("Все", None)):
            self.active_filter.addItem(text, value)
        filters.addWidget(QLabel("Направление:"))
        filters.addWidget(self.direction_filter)
        filters.addWidget(QLabel("Статус:"))
        filters.addWidget(self.active_filter)
        self.hours = QLineEdit()
        self.hours.setPlaceholderText("Часы")
        self.hours.setMaximumWidth(85)
        filters.addWidget(self.hours)
        self.category = QComboBox()
        self.category.addItem("Все виды", "")
        for direction in KINDS.values():
            for key, title in direction.items():
                self.category.addItem(title, key)
        self.category.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.category.setMinimumContentsLength(8)
        filters.addWidget(self.category, 1)
        if self.managed:
            self.active_filter.clear()
            self.active_filter.addItems(["Все", "Активная", "Неактивная", "Черновик", "На проверке", "Архивная"])
            self.active_filter.setEnabled(self.admin)
            if not self.admin:
                self.active_filter.setCurrentIndex(1)
        layout.addLayout(filters)
        buttons = QHBoxLayout()
        self.add_button = QPushButton("Добавить программу")
        self.add_button.clicked.connect(lambda: self.open_card())
        self.open_button = QPushButton("Открыть / изменить")
        self.open_button.clicked.connect(self.open_selected)
        self.archive_button = QPushButton("В архив")
        self.archive_button.clicked.connect(self.toggle_active)
        for button in (self.add_button, self.open_button, self.archive_button):
            buttons.addWidget(button)
        self.actions = QPushButton("Действия ▾", self)
        self.actions.hide()
        if self.managed:
            self.add_button.setVisible(self.admin)
            self.archive_button.setVisible(self.admin)
            self.open_button.setText("Карточка")
            if self.admin:
                buttons.addWidget(self.actions)
                self.actions.show()
                self.actions.clicked.connect(self.action_menu)
            else:
                self.actions.hide()
        buttons.addStretch()
        layout.addLayout(buttons)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(("Наименование", "Направление", "Вид программы", "Часы", "Статус"))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.cellDoubleClicked.connect(lambda row, column: self.open_selected())
        self.table.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.table)
        self.state = QLabel()
        layout.addWidget(self.state)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(180)
        self.timer.timeout.connect(self.refresh)
        self.hours.textChanged.connect(lambda: self.timer.start())
        self.category.currentIndexChanged.connect(lambda: self.refresh())
        self.search.textChanged.connect(lambda: self.timer.start())
        self.direction_filter.currentIndexChanged.connect(lambda: self.refresh())
        self.active_filter.currentIndexChanged.connect(lambda: self.refresh())
        self.setEnabled(repository is not None)
        self.refresh()

    def _selection_changed(self):
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        self.open_button.setEnabled(item is not None)
        self.archive_button.setEnabled(item is not None)
        self.actions.setEnabled(item is not None and self.admin)
        if self.managed:
            self.archive_button.setText("Из архива" if item and self.table.item(row, 4).text() == "Архивная" else "В архив")
            return
        self.archive_button.setText("Вернуть в активные" if item and not item.data(Qt.ItemDataRole.UserRole + 1) else "В архив")

    def refresh(self, select_id=None):
        try:
            rows = self.repository.search(self.search.text(), direction=self.direction_filter.currentData(),
                                          active=self.active_filter.currentData()) if self.repository else []
            rows = [p for p in rows if (not self.hours.text() or str(p.hours) == self.hours.text().strip())
                    and (not self.category.currentData() or p.kind == self.category.currentData())]
            if self.managed:
                if not self.admin:
                    rows = [p for p in rows if self.repository.status(p) == "Активная"]
                elif self.active_filter.currentIndex() > 0:
                    rows = [p for p in rows if self.repository.status(p) == self.active_filter.currentText()]
        except ProgramRepositoryError as error:
            self.table.setRowCount(0)
            self._selection_changed()
            self.state.setText(str(error))
            return
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        for row, program in enumerate(rows):
            name = f"№ {program.id} · {program.full_name}" if self.managed else program.full_name
            texts = (name, DIRECTIONS[program.direction], KINDS[program.direction][program.kind],
                     str(program.hours), self.repository.status(program))
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                item.setData(Qt.ItemDataRole.UserRole, program.id)
                item.setData(Qt.ItemDataRole.UserRole + 1, program.active)
                self.table.setItem(row, column, item)
            if program.id == select_id:
                self.table.selectRow(row)
        self._selection_changed()
        self.state.setText(f"Найдено программ: {len(rows)}")

    def open_selected(self):
        row = self.table.currentRow()
        if row >= 0:
            self.open_card(self.table.item(row, 0).data(Qt.ItemDataRole.UserRole))

    def open_card(self, program_id=None):
        try:
            while True:
                program = self.repository.load(program_id) if program_id is not None else None
                dialog = ProgramDialog(self.repository, program, self)
                dialog.exec()
                if dialog.saved_program is not None:
                    saved = dialog.saved_program
                    with QSignalBlocker(self.direction_filter), QSignalBlocker(self.active_filter):
                        self.direction_filter.setCurrentIndex(0)
                        self.active_filter.setCurrentIndex(0 if self.managed else self.active_filter.findData(saved.active))
                    self.category.setCurrentIndex(0)
                    self.hours.clear()
                    self.search.clear()
                    self.timer.stop()
                    self.refresh(saved.id)
                if dialog.open_program_id is None:
                    break
                program_id = dialog.open_program_id
        except ProgramRepositoryError as error:
            QMessageBox.warning(self, "Программа недоступна", str(error))

    def toggle_active(self):
        row = self.table.currentRow()
        if row < 0:
            return
        try:
            program = self.repository.load(self.table.item(row, 0).data(Qt.ItemDataRole.UserRole))
            question = "Переместить программу в архив? Карточка и её ID сохранятся." if program.active else "Вернуть программу в активный список?"
            if self.managed:
                archived = self.repository.status(program) == "Архивная"
                question = "Вернуть из архива без активации?" if archived else "Переместить в архив? История сохранится."
            if QMessageBox.question(self, "Статус программы", question,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            if self.managed:
                self.repository.archive(program.id, not archived)
            else:
                self.repository.set_active(program.id, not program.active)
            self.refresh(program.id)
        except (ProgramRepositoryError, OSError, ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Статус не изменён", str(error))

    def action_menu(self):
        if self.table.currentRow() < 0 or not self.admin:
            return
        repo = self.repository
        key = self.table.item(self.table.currentRow(), 0).data(Qt.ItemDataRole.UserRole)
        menu = QMenu()
        try:
            program = repo.load(key)
            status = repo.status(program)
            options = ["Дублировать", "Новая редакция", "История редакций", "Файлы"]
            if status in ("Черновик", "На проверке"):
                options += ["Прикрепить DOCX или PDF", "Утвердить"]
            if status in ("Активная", "Неактивная"):
                options.append("Деактивировать" if program.active else "Активировать")
            for text in options:
                menu.addAction(text)
            action = menu.exec(self.actions.mapToGlobal(self.actions.rect().bottomLeft()))
            if not action:
                return
            choice = action.text()
            if choice in options[:2]:
                key = repo.duplicate(key, revision=choice == "Новая редакция").id
                self.search.clear()
                self.category.setCurrentIndex(0)
                self.direction_filter.setCurrentIndex(0)
                self.hours.clear()
                self.active_filter.setCurrentIndex(0)
                self.open_card(key)
            elif choice == "История редакций":
                rows = repo.history(key)
                labels = [f"№ {p.id} · {p.edition} · {p.full_name} · {p.hours} ч · {repo.status(p)}" for p in rows]
                label, ok = QInputDialog.getItem(self, choice, "Открыть редакцию", labels, editable=False)
                if ok:
                    self.open_card(rows[labels.index(label)].id)
            elif choice == "Файлы":
                self.export_file(key)
            elif choice.startswith("Прикрепить"):
                name, _ = QFileDialog.getOpenFileName(self, choice, "", "Программа (*.pdf *.docx)")
                if name:
                    repo.attach(key, name)
            elif choice == "Утвердить":
                self.approve(program)
            else:
                repo.set_active(key, not program.active)
            self.timer.stop()
            self.refresh(key)
        except (ValueError, OSError, ProgramRepositoryError, sqlite3.Error) as error:
            QMessageBox.warning(self, "Программы", str(error))

    def approve(self, program):
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Утвердить редакцию № {program.id}")
        form = QFormLayout(dialog)
        fields = []
        for label, value in (("Дата приказа", program.approval_date), ("Номер приказа", program.approval_number),
                             ("Действует с", ""), ("По включительно (необязательно)", "")):
            field = QLineEdit(value)
            if len(fields) != 1:
                field.setPlaceholderText("ГГГГ-ММ-ДД")
            form.addRow(label, field)
            fields.append(field)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Утвердить и активировать")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        while dialog.exec():
            try:
                self.repository.approve(program.id, *(f.text().strip() for f in fields))
                break
            except ValueError as error:
                QMessageBox.warning(self, "Проверьте сведения", str(error))

    def export_file(self, key):
        files = self.repository.files(key)
        if not files:
            QMessageBox.information(self, "Файлы", "У этой редакции нет вложений.")
            return
        labels = [f"№ {i} · {name} · {stamp} UTC · пользователь № {user}" for i, name, stamp, user, _ in files]
        label, ok = QInputDialog.getItem(self, "Файлы", "Сохранить копию (сначала новые)", labels, editable=False)
        if ok:
            index = labels.index(label)
            data = self.repository.read_file(files[index][0])
            target, _ = QFileDialog.getSaveFileName(self, "Сохранить копию", files[index][1])
            if target:
                with Path(target).open("xb") as stream:
                    stream.write(data)
