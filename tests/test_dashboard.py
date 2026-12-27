from dataclasses import replace
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest

from test_contracts import draft, records
from proficentr.dashboard import work_summary
from proficentr.ui.dashboard_page import DashboardPage
from proficentr.ui.groups_page import selected_id
from proficentr.ui.main_window import MainWindow


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(records, app):
    view = MainWindow(records.db.path, records.storage, records.db)
    view.resize(910, 460)
    view.show()
    app.processEvents()
    yield view
    view.close()
    view.deleteLater()


def test_dashboard_refresh_and_contacts_filter(window, records, app):
    home = window.dashboard
    assert [item.text() for item in home.totals] == ["2", "0", "0", "0", "0", "0"]
    home.groups.click()
    records.students.save(replace(records.first, email="fictional@example.org"))
    draft(records)
    before = records.db.connection.total_changes
    window.navigation.setCurrentRow(0)
    assert work_summary(records.db.connection) == (1, 1, 0, 0, 0, 0)
    assert [item.text() for item in home.totals[:2]] == ["1", "1"]
    page = window.students_page
    page.search.setText("Нет совпадений")
    home.contacts.click()
    assert window.pages.currentWidget() is page
    assert page.table.rowCount() == 1
    assert page.table.item(0, 0).text() == records.second.full_name
    page.no_contacts.setChecked(False)
    assert page.table.rowCount() == 2
    page.search.setText("Тест")
    window.navigation.setFocus()
    QTest.keyClick(window.navigation, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    app.processEvents()
    assert page.search.hasFocus() and page.search.selectedText() == "Тест"
    assert before == records.db.connection.total_changes


def test_dashboard_registers_and_compact_layout(window, app, records):
    home = window.dashboard
    window.groups_page.refresh(records.group.id)
    for button, target in ((home.contracts, window.contracts_page), (home.enrollment, window.orders_page),
                           (home.assessment, window.attestations_page), (home.completion, window.completion_orders_page),
                           (home.issuance, window.issued_documents_page)):
        target.search.setText("Прошлый поиск")
        button.click()
        app.processEvents()
        assert window.documents_page.currentWidget() is target
        assert target.isVisible() and not target.search.text()
        assert target.minimumSizeHint().width() <= target.width()
        window.navigation.setCurrentRow(0)
    for button, target in ((home.groups, window.groups_page), (home.admission, window.admission_page),
                           (home.frdo, window.frdo_preparation_page)):
        button.click()
        app.processEvents()
        assert target.isVisible()
        assert target.minimumSizeHint().width() <= target.width()
        assert target.minimumSizeHint().height() <= target.height()
        window.navigation.setCurrentRow(0)
    assert selected_id(window.groups_page.table) == records.group.id


def test_unavailable_database_does_not_show_zero_totals(app):
    connection = sqlite3.connect(":memory:")
    page = DashboardPage(connection)
    connection.close()
    page.refresh()
    assert "Не удалось" in page.state.text()
    assert all(item.text() == "—" for item in page.totals)
