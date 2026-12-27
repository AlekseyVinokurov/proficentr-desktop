"""Operator shortcuts and current register totals."""

import sqlite3

from PySide6.QtWidgets import QGridLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from proficentr.dashboard import work_summary


class DashboardPage(QWidget):
    def __init__(self, connection: sqlite3.Connection | None):
        super().__init__()
        self.connection = connection
        layout = QVBoxLayout(self)
        title = QLabel("Работа с обучением")
        font = title.font()
        font.setPointSize(18)
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)
        actions = QGridLayout()
        layout.addLayout(actions)
        self.groups = QPushButton("Группы и состав")
        self.admission = QPushButton("Приём на обучение")
        self.frdo = QPushButton("Подготовить ФРДО")
        for column, button in enumerate((self.groups, self.admission, self.frdo)):
            actions.addWidget(button, 0, column)

        self.state = QLabel()
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        queues = QGridLayout()
        layout.addLayout(queues)
        self.contacts = QPushButton("Слушатели без контактов")
        self.contracts = QPushButton("Договоры")
        self.enrollment = QPushButton("Зачисление и пакет документов")
        self.assessment = QPushButton("Протоколы аттестации")
        self.completion = QPushButton("Приказы о завершении")
        self.issuance = QPushButton("Выпускные документы")
        self.totals = []
        for row, (button, label) in enumerate((
            (self.contacts, "Без телефона и почты"),
            (self.contracts, "Черновики"),
            (self.enrollment, "Без подтверждения подписи"),
            (self.assessment, "Без подтверждения подписи"),
            (self.completion, "Без подтверждения подписи"),
            (self.issuance, "Черновики"),
        )):
            total = QLabel()
            self.totals.append(total)
            queues.addWidget(button, row, 0)
            queues.addWidget(QLabel(label), row, 1)
            queues.addWidget(total, row, 2)
        hint = QLabel("Для пакета выберите зарегистрированный или подписанный приказ о зачислении "
                      "и нажмите «Подготовить пакет документов».")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch()

    def refresh(self) -> None:
        summary = None
        if self.connection is None:
            self.state.setText("База данных не подключена.")
        else:
            try:
                summary = work_summary(self.connection)
                self.state.setText("Приказы и протоколы учитываются с этапа черновика. Кнопки открывают реестры.")
            except sqlite3.Error:
                self.state.setText("Не удалось обновить сводку. Проверьте доступ к базе в настройках.")
        for index, total in enumerate(self.totals):
            total.setText(str(summary[index]) if summary else "—")
