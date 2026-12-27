"""Main window and operator navigation."""

import sqlite3

from pathlib import Path

from PySide6.QtCore import QSignalBlocker
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout, QMessageBox, QListWidget, QMainWindow, QStackedWidget,
    QWidget, QTabWidget,
)
from proficentr.storage import Storage
from proficentr.ui.dashboard_page import DashboardPage
from proficentr.admission import AdmissionRepository
from proficentr.ui.admission_page import AdmissionPage
from proficentr.ui.settings_page import SettingsPage
from proficentr.frdo_preparation import FrdoPreparationRepository
from proficentr.ui.frdo_preparation_page import FrdoPreparationPage
from proficentr.student_repository import StudentRepository
from proficentr.ui.students_page import StudentsPage
from proficentr.counterparty_repository import CounterpartyRepository
from proficentr.ui.counterparties_page import CounterpartiesPage
from proficentr.program_repository import ProgramRepository
from proficentr.ui.programs_page import ProgramsPage
from proficentr.training_repository import TrainingRepository
from proficentr.ui.groups_page import GroupsPage
from proficentr.contract_repository import ContractRepository
from proficentr.ui.contracts_page import ContractsPage
from proficentr.attestation_repository import AttestationRepository
from proficentr.ui.attestations_page import AttestationsPage
from proficentr.issued_repository import IssuedDocumentRepository
from proficentr.ui.issued_documents_page import IssuedDocumentsPage
from proficentr.completion_repository import CompletionRepository
from proficentr.ui.completion_orders_page import CompletionOrdersPage
from proficentr.enrollment_order_repository import EnrollmentOrderRepository
from proficentr.ui.enrollment_orders_page import EnrollmentOrdersPage


SECTIONS = (
    "Главная", "Слушатели", "Организации", "Программы", "Группы",
    "Приём на обучение", "Документы", "ФИС ФРДО", "Настройки",
)


class MainWindow(QMainWindow):
    def __init__(self, database_path: Path, storage: Storage | None = None, database=None):
        super().__init__()
        self.setWindowTitle("Proficentr Desktop")
        available = self.screen().availableGeometry()
        self.resize(min(1080, available.width()), min(700, available.height() - 48))
        self.setMinimumSize(760, 420)
        root = database_path.parent.parent if database_path.parent.name == "database" else database_path.parent
        storage = storage or Storage(root)
        self.attestation_repository = AttestationRepository(database.connection, storage) if database else None
        container = QWidget()
        layout = QHBoxLayout(container)
        self.navigation = QListWidget()
        self.navigation.setAccessibleName("Разделы приложения")
        self.navigation.addItems(SECTIONS)
        self.navigation.setFixedWidth(self.navigation.sizeHintForColumn(0) + 20)
        self.pages = QStackedWidget()
        for section in SECTIONS:
            if section == "Главная":
                self.dashboard = DashboardPage(database.connection if database else None)
                self.pages.addWidget(self.dashboard)
                continue
            if section == "Слушатели":
                self.students_page = StudentsPage(StudentRepository(database.connection) if database else None)
                self.pages.addWidget(self.students_page)
                continue
            if section == "Организации":
                self.counterparties_page = CounterpartiesPage(CounterpartyRepository(database.connection) if database else None)
                self.pages.addWidget(self.counterparties_page)
                continue
            if section == "Программы":
                self.programs_page = ProgramsPage(ProgramRepository(database.connection) if database else None)
                self.pages.addWidget(self.programs_page)
                continue
            if section == "Группы":
                self.groups_page = GroupsPage(TrainingRepository(database.connection) if database else None, attestations=self.attestation_repository)
                self.pages.addWidget(self.groups_page)
                continue
            if section == "Приём на обучение":
                self.admission_page = AdmissionPage(AdmissionRepository(database.connection, storage) if database else None)
                self.pages.addWidget(self.admission_page)
                continue
            if section == "Документы":
                self.contracts_page = ContractsPage(ContractRepository(database.connection, storage) if database else None)
                self.orders_page = EnrollmentOrdersPage(EnrollmentOrderRepository(database.connection, storage) if database else None)
                self.attestations_page = AttestationsPage(self.attestation_repository)
                self.completion_orders_page = CompletionOrdersPage(CompletionRepository(database.connection, storage) if database else None)
                self.issued_documents_page = IssuedDocumentsPage(IssuedDocumentRepository(database.connection, storage) if database else None)
                self.documents_page = QTabWidget()
                self.documents_page.addTab(self.contracts_page, "Договоры")
                self.documents_page.addTab(self.orders_page, "Приказы о зачислении")
                self.documents_page.addTab(self.attestations_page, "Протоколы аттестации")
                self.documents_page.addTab(self.completion_orders_page, "Приказы о завершении")
                self.documents_page.addTab(self.issued_documents_page, "Выпускные документы")
                self.pages.addWidget(self.documents_page)
                continue
            if section == "ФИС ФРДО":
                self.frdo_preparation_page = FrdoPreparationPage(FrdoPreparationRepository(database.connection, storage) if database else None)
                self.pages.addWidget(self.frdo_preparation_page)
                continue
            if section == "Настройки":
                self.settings_page = SettingsPage(database_path, storage, database)
                self.pages.addWidget(self.settings_page)
                continue
        layout.addWidget(self.navigation)
        from PySide6.QtWidgets import QVBoxLayout
        content = QVBoxLayout()
        content.addWidget(self.settings_page.about_page.banner)
        from PySide6.QtWidgets import QScrollArea
        viewport = QScrollArea()
        viewport.setFrameShape(QScrollArea.Shape.NoFrame)
        viewport.setWidgetResizable(True)
        viewport.setWidget(self.pages)
        content.addWidget(viewport, 1)
        layout.addLayout(content, 1)
        self.setCentralWidget(container)
        self.navigation.currentRowChanged.connect(self._navigate)
        self._connect_dashboard()
        self._configure_search()
        self.navigation.setCurrentRow(0)
        self.groups_page.admission_requested.connect(self._open_admission)
        self.admission_page.workflow_requested.connect(self._open_workflow_action)
        self.issued_documents_page.workflow_requested.connect(self._open_workflow_action)
        self.admission_page.templates_requested.connect(self._open_templates)
        self.frdo_preparation_page.templates_requested.connect(self._open_frdo_templates)
        self.admission_page.enrollment_requested.connect(self._create_order)
        self.admission_page.contract_requested.connect(self._create_contract)
        self.groups_page.contract_requested.connect(self._create_contract)
        self.groups_page.order_requested.connect(self._create_order)
        self.groups_page.attestation_requested.connect(self._create_attestation)
        self.groups_page.completion_requested.connect(self._create_completion)
        self.groups_page.issuance_requested.connect(self._create_issued)
        self.issued_documents_page.templates_requested.connect(self._open_templates)
        self.completion_orders_page.templates_requested.connect(self._open_templates)
        if database and getattr(database.connection, "session", None):
            from proficentr.ui.security import attach_session
            attach_session(self, database, storage)

    def _connect_dashboard(self):
        home = self.dashboard
        for button, page in ((home.groups, self.groups_page), (home.admission, self.admission_page),
                             (home.frdo, self.frdo_preparation_page)):
            button.clicked.connect(lambda checked=False, target=page: self._show_page(target))
        home.contacts.clicked.connect(self._show_missing_contacts)
        for button, page in ((home.contracts, self.contracts_page), (home.enrollment, self.orders_page),
                             (home.assessment, self.attestations_page), (home.completion, self.completion_orders_page),
                             (home.issuance, self.issued_documents_page)):
            button.clicked.connect(lambda checked=False, target=page: self._show_register(target))

    def _show_page(self, page: QWidget) -> None:
        self.navigation.setCurrentRow(self.pages.indexOf(page))

    def _show_missing_contacts(self):
        self.students_page.show_missing_contacts()
        self._show_page(self.students_page)

    def _show_register(self, page: QWidget) -> None:
        if page is self.issued_documents_page:
            page.clear_filters()
        page.search.clear()
        page.timer.stop()
        self.documents_page.setCurrentWidget(page)
        self._show_page(self.documents_page)
        page.search.setFocus()

    def _configure_search(self):
        self.search_fields = [page.search for page in (
            self.students_page, self.counterparties_page, self.programs_page,
            self.groups_page, self.groups_page.individual, self.contracts_page,
            self.orders_page, self.attestations_page, self.completion_orders_page,
            self.issued_documents_page,
        )]
        for field in self.search_fields:
            field.setClearButtonEnabled(True)
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self._focus_search)

    def _focus_search(self):
        for field in self.search_fields:
            if field.isVisible() and field.isEnabled():
                field.setFocus()
                field.selectAll()
                return

    def _open_frdo(self, training_id: int) -> None:
        page = self.frdo_preparation_page
        try:
            document = self.issued_documents_page.repository.registered_for(training_id)
            if document:
                page.set_document_filters(document)
        except (sqlite3.Error, ValueError):
            QMessageBox.warning(self, "ФИС ФРДО", "Не удалось прочитать реквизиты выпускного документа.")
            return
        self._show_page(page)
        if document:
            page.select_document(document.id)

    def _open_workflow_action(self, stage, record_id):
        registers = {"contract_record": self.contracts_page, "enrollment_record": self.orders_page,
                     "assessment_record": self.attestations_page, "completion_record": self.completion_orders_page}
        if stage in registers:
            page = registers[stage]
            self._show_register(page)
            page.refresh(select_id=record_id)
            page.open_card(record_id)
            return
        if stage=='admission':
            self._open_admission(record_id);return
        if stage=='frdo':
            self._open_frdo(record_id)
            return
        if stage=='supplement':
            document=self.issued_documents_page.repository.registered_for(record_id)
            if document:
                from proficentr.ui.issuance_evidence_dialogs import SupplementsDialog
                SupplementsDialog(self.issued_documents_page.repository,document.id,self).exec()
            return
        handlers={'contract':self._create_contract,'enrollment':self._create_order,'assessment':self._create_attestation,
                  'completion':self._create_completion,'issuance':self._create_issued}
        if stage in handlers:
            handlers[stage]([record_id],None)

    def _open_admission(self, training_id):
        self.navigation.setCurrentRow(SECTIONS.index("Приём на обучение"))
        self.admission_page.open_training(training_id)

    def _create_contract(self, training_ids, group_id):
        self.navigation.setCurrentRow(SECTIONS.index("Документы"))
        self.documents_page.setCurrentWidget(self.contracts_page)
        self.contracts_page.open_card(training_ids=training_ids, group_id=group_id)

    def _open_frdo_templates(self):
        self._show_page(self.settings_page)
        self.settings_page.tabs.setCurrentWidget(self.settings_page.frdo_page)

    def _open_templates(self):
        if not self.settings_page.templates_page.isEnabled():
            QMessageBox.information(self, "Шаблоны", "Для подключения формы обратитесь к администратору.")
            return
        self.navigation.setCurrentRow(SECTIONS.index("Настройки"))
        self.settings_page.tabs.setCurrentWidget(self.settings_page.templates_page)

    def _create_issued(self, training_ids, group_id):
        self.navigation.setCurrentRow(SECTIONS.index("Документы"))
        self.documents_page.setCurrentWidget(self.issued_documents_page)
        self.issued_documents_page.open_training(training_ids=training_ids, group_id=group_id)

    def _create_completion(self, training_ids, group_id):
        self.navigation.setCurrentRow(SECTIONS.index("Документы"))
        self.documents_page.setCurrentWidget(self.completion_orders_page)
        self.completion_orders_page.open_card(training_ids=training_ids, group_id=group_id)

    def _create_attestation(self, training_ids, group_id):
        self.navigation.setCurrentRow(SECTIONS.index("Документы"))
        self.documents_page.setCurrentWidget(self.attestations_page)
        self.attestations_page.open_card(training_ids=training_ids, group_id=group_id)

    def _create_order(self, training_ids, group_id):
        self.navigation.setCurrentRow(SECTIONS.index("Документы"))
        self.documents_page.setCurrentWidget(self.orders_page)
        self.orders_page.open_card(training_ids=training_ids, group_id=group_id)

    def _navigate(self, index: int) -> None:
        if 0 <= index < len(SECTIONS):
            if self.pages.currentWidget() is self.settings_page and index != SECTIONS.index("Настройки"):
                if not self.settings_page.confirm_leave():
                    with QSignalBlocker(self.navigation):
                        self.navigation.setCurrentRow(SECTIONS.index("Настройки"))
                    return
            if self.pages.widget(index) is self.dashboard:
                self.dashboard.refresh()
            self.pages.setCurrentIndex(index)
            self.pages.setMinimumSize(self.pages.currentWidget().minimumSizeHint())
            self.statusBar().showMessage(f"Готово • {SECTIONS[index]}")

    def closeEvent(self, event):
        if self.settings_page.confirm_leave():
            event.accept()
        else:
            event.ignore()
