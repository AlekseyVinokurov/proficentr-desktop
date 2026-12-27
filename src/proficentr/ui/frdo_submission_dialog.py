"""Manual FRDO outcome evidence can cover a selected subset of package records."""
from datetime import date
import sqlite3
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox,QDialog,QFormLayout,QLabel,QLineEdit,QListWidget,QListWidgetItem,QMessageBox,QPlainTextEdit,QPushButton,QVBoxLayout
from proficentr.frdo_submission import FrdoSubmissionRepository,SUBMISSION_STATES


class FrdoSubmissionDialog(QDialog):
    def __init__(self, exports, package_id, parent=None):
        super().__init__(parent);self.repository=FrdoSubmissionRepository(exports);self.package_id=package_id
        self.setWindowTitle('Направление и результат ФИС ФРДО');self.resize(800, min(610, self.screen().availableGeometry().height() - 45));layout=QVBoxLayout(self)
        hint=QLabel('Отметьте записи, к которым относится подтверждение. Это учёт фактической передачи или ответа оператора; приложение само не отправляет сведения в ФРДО.')
        hint.setWordWrap(True);layout.addWidget(hint);self.records=QListWidget();layout.addWidget(self.records)
        for document_id,state in self.repository.rows(package_id):
            document=exports.preparation.issued.load(document_id)
            item=QListWidgetItem(document.number+' · '+document.full_name+' · '+SUBMISSION_STATES[state]);item.setData(Qt.ItemDataRole.UserRole,document_id)
            item.setCheckState(Qt.CheckState.Unchecked);self.records.addItem(item)
        self.history = QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setMaximumHeight(90)
        self.history.setAccessibleName("История выбранного документа в пакете")
        layout.addWidget(self.history)
        self.records.currentItemChanged.connect(self.show_history)
        if self.records.count():
            self.records.setCurrentRow(0)
        form=QFormLayout();self.state=QComboBox()
        for key in ('sent','accepted','rejected'):self.state.addItem(SUBMISSION_STATES[key],key)
        form.addRow('Фактический результат',self.state)
        self.day=QLineEdit(date.today().isoformat());form.addRow('Дата события',self.day)
        self.reference=QLineEdit();form.addRow('Реквизиты отправки / ответа оператора',self.reference)
        self.responsible=QLineEdit();form.addRow('Ответственный',self.responsible);layout.addLayout(form)
        save=QPushButton('Учесть подтверждение выбранных записей');save.clicked.connect(self.save);layout.addWidget(save)
        close=QPushButton('Закрыть');close.clicked.connect(self.reject);layout.addWidget(close)

    def show_history(self, item):
        if item is None:
            self.history.clear()
            return
        key = item.data(Qt.ItemDataRole.UserRole)
        try:
            lines = self.repository.history(self.package_id, key)
            self.history.setPlainText("\n".join(
                f"{day} · {SUBMISSION_STATES[state]} · {reference} · {responsible}"
                for day, state, reference, responsible in lines
            ) or "Пакет подготовлен. Подтверждений передачи пока нет.")
        except sqlite3.Error:
            self.history.setPlainText("Не удалось прочитать историю. Проверьте доступ к базе.")

    def save(self):
        ids=[self.records.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.records.count()) if self.records.item(i).checkState()==Qt.CheckState.Checked]
        try:
            self.repository.record(self.package_id,ids,state=self.state.currentData(),event_date=self.day.text(),
                                   reference=self.reference.text(),responsible=self.responsible.text())
            self.accept();return True
        except (ValueError,OSError,sqlite3.Error) as error:
            QMessageBox.warning(self,'ФИС ФРДО',str(error));return False
