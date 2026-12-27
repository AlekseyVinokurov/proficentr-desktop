"""Explicit evidence entry and supplement registration without editing primary records."""
from datetime import date
import sqlite3
from PySide6.QtWidgets import QComboBox,QDialog,QFormLayout,QLabel,QLineEdit,QMessageBox,QPushButton,QVBoxLayout
from proficentr.document_supplements import SupplementRepository
from proficentr.ui.groups_page import make_table,fill_table,selected_id
from proficentr.ui.templates_page import open_local_docx

ERRORS = (ValueError,OSError,sqlite3.Error)


class EducationConfirmationDialog(QDialog):
    def __init__(self, requirements, training_id, parent=None):
        super().__init__(parent);self.requirements=requirements;self.training_id=training_id
        self.setWindowTitle('Подтвердить полученное СПО/ВО');layout=QVBoxLayout(self)
        hint=QLabel('Укажите реквизиты проверенного документа о полученном образовании. Справка о текущем обучении не разрешает преждевременную выдачу ДПО. Исторические сведения приёма сохраняются.')
        hint.setWordWrap(True);layout.addWidget(hint);form=QFormLayout()
        self.level=QComboBox();self.level.addItem('Среднее профессиональное образование','spo');self.level.addItem('Высшее образование','vo')
        form.addRow('Полученное образование',self.level)
        self.document_date=QLineEdit();self.document_date.setPlaceholderText('ГГГГ-ММ-ДД');form.addRow('Дата документа',self.document_date)
        self.reference=QLineEdit();form.addRow('Документ, номер и организация',self.reference)
        self.day=QLineEdit(date.today().isoformat());form.addRow('Дата проверки',self.day)
        self.responsible=QLineEdit();form.addRow('Ответственный',self.responsible);layout.addLayout(form)
        save=QPushButton('Сохранить подтверждение');save.clicked.connect(self.save);layout.addWidget(save)
        close=QPushButton('Отмена');close.clicked.connect(self.reject);layout.addWidget(close)

    def save(self):
        try:
            self.requirements.confirm(self.training_id,education_level=self.level.currentData(),document_date=self.document_date.text(),
                reference=self.reference.text(),confirmed_on=self.day.text(),responsible=self.responsible.text())
            self.accept();return True
        except ERRORS as error:
            QMessageBox.warning(self,'Подтверждение образования',str(error));return False


class SupplementsDialog(QDialog):
    def __init__(self, issued, document_id, parent=None):
        super().__init__(parent);self.repository=SupplementRepository(issued);self.document_id=document_id
        self.setWindowTitle('Приложения к выпускному документу');self.resize(850,500);layout=QVBoxLayout(self)
        hint=QLabel('Приложение использует номер, владельца и программу основного документа. Модули и результаты заполните в рабочих шаблонах по контексту этого документа. Регистрация сохраняет отдельную неизменяемую версию; она не подтверждает подписание оригинала.')
        hint.setWordWrap(True);layout.addWidget(hint)
        self.template=QComboBox()
        for v in self.repository.suitable_templates(document_id):self.template.addItem(v.name+' · v'+str(v.version),v.id)
        layout.addWidget(self.template)
        self.table=make_table(('Редакция','Версия шаблона','Зарегистрирована UTC'));layout.addWidget(self.table)
        register=QPushButton('Проверить сведения и зарегистрировать приложение');register.setEnabled(self.template.count()>0);register.clicked.connect(self.register);layout.addWidget(register)
        copy=QPushButton('Открыть проверенную копию выбранной редакции');copy.clicked.connect(self.copy);layout.addWidget(copy)
        close=QPushButton('Закрыть');close.clicked.connect(self.accept);layout.addWidget(close);self.refresh()

    def refresh(self):
        fill_table(self.table,[(r[0],r[1],r[2],r[5]) for r in self.repository.history(self.document_id)])

    def register(self):
        try:
            template_id=self.template.currentData();review=self.repository.prepare(self.document_id,template_id)
            if QMessageBox.question(self,'Регистрация приложения','Сохранить новую редакцию приложения к основному документу?',
                                    QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:return False
            self.repository.register(self.document_id,template_id,review.signature);self.refresh();return True
        except ERRORS as error:
            QMessageBox.warning(self,'Приложение',str(error));return False

    def copy(self):
        key=selected_id(self.table)
        if key:
            try:open_local_docx(self.repository.copy(key))
            except ERRORS as error:QMessageBox.warning(self,'Приложение',str(error))
