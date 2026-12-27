"""Operator overview consumes the same requirement results as business guards."""
from PySide6.QtWidgets import QDialog,QLabel,QPushButton,QVBoxLayout
from proficentr.document_workflow import DocumentWorkflow
from proficentr.ui.groups_page import make_table,fill_table

LABELS = {'draft': 'Черновик', 'registered': 'Ожидает подписания', 'verified':'Проверено','not_required':'Не требуется','prepared':'Подготовлено',
          'received':'Получено — требуется проверка','required':'Требуется','absent':'Не хватает',
          'sent':'Направлено — ожидается ответ','rejected':'Отклонено'}


class DocumentRequirementsDialog(QDialog):
    def __init__(self, connection, storage, training_id, parent=None, *, on_action=None):
        super().__init__(parent)
        self.setWindowTitle('Комплект документов и следующие действия')
        available = self.screen().availableGeometry()
        self.resize(min(1100, available.width() - 32), min(650, available.height() - 48))
        layout = QVBoxLayout(self)
        notice = QLabel('Статусы отражают учётные подтверждения. Готовые редакции локальных актов ожидают утверждения и введения в действие. Наличие активного шаблона не подтверждает его утверждение.')
        notice.setWordWrap(True);layout.addWidget(notice)
        self.requirements = DocumentWorkflow(connection,storage).review(training_id)
        self.table = make_table(('Документ / условие','Состояние','Основание','Следующее действие'))
        fill_table(self.table,[(item.key,item.title+(' (по применимости)' if not item.required else ''),
                   LABELS.get(item.status,item.status),item.reference,item.next_action) for item in self.requirements])
        self.table.resizeRowsToContents()
        layout.addWidget(self.table)
        self.action = QPushButton('Открыть выбранный этап')
        self.action.setEnabled(False);layout.addWidget(self.action)
        def selected_stage():
            row=self.table.currentRow()
            return self.requirements[row].action if row>=0 else ''
        self.table.itemSelectionChanged.connect(lambda:self.action.setEnabled(bool(on_action and selected_stage())))
        def activate():
            stage = selected_stage()
            if not stage:
                return
            record_id = self.requirements[self.table.currentRow()].record_id
            self.accept()
            if on_action:
                on_action(stage, record_id if record_id is not None else training_id)
        self.action.clicked.connect(activate)
        self.table.cellDoubleClicked.connect(lambda *_: self.action.click())
        for row, requirement in enumerate(self.requirements):
            if requirement.action and not requirement.complete:
                self.table.selectRow(row)
                break
        close = QPushButton('Закрыть');close.clicked.connect(self.accept);layout.addWidget(close)
