"""Запуск: python -m proficentr."""

import argparse
from contextlib import ExitStack
import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QTimer, QLibraryInfo, QTranslator, QStandardPaths
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics, QIcon
from PySide6.QtWidgets import QStyle
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from proficentr.services import open_database, prepare_storage
from proficentr.ui.main_window import MainWindow, SECTIONS


def _ensure_cyrillic_font(app: QApplication) -> None:
    # The Windows offscreen plugin can start without a system font database.
    if sys.platform != "win32" or QFontMetrics(app.font()).inFontUcs4(ord("Я")):
        return
    for folder in QStandardPaths.standardLocations(QStandardPaths.StandardLocation.FontsLocation):
        for filename in ("segoeui.ttf", "arial.ttf"):
            path = Path(folder) / filename
            if not path.is_file():
                continue
            font_id = QFontDatabase.addApplicationFont(str(path))
            if font_id < 0:
                continue
            for family in QFontDatabase.applicationFontFamilies(font_id):
                font = QFont(family)
                if QFontMetrics(font).inFontUcs4(ord("Я")):
                    app.setFont(font)
                    return


def _dispose_window(window: MainWindow) -> None:
    # Also runs on failed startup, before the database and translator go away.
    window.hide()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def main() -> int:
    parser = argparse.ArgumentParser(description="Proficentr Desktop")
    parser.add_argument("--smoke-test", action="store_true", help="Проверка запуска и навигации с выходом")
    parser.add_argument("--apply-update", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--update-probe", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--update-ready", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.apply_update:
        from proficentr.updater import apply
        return apply(args.apply_update)
    if args.update_probe:
        from contextlib import closing
        import sqlite3
        import tempfile
        from proficentr.database import Database
        from proficentr.storage import backup_database
        try:
            with tempfile.TemporaryDirectory() as folder:
                copy = Path(folder) / "probe.sqlite3"
                with closing(sqlite3.connect(f"{args.update_probe.resolve().as_uri()}?mode=ro", uri=True)) as source:
                    backup_database(source, copy)
                with Database(copy, create=False):
                    pass
            return 0
        except Exception:
            return 1
    app = translator = None
    stage = "qt"
    restart = args.update_ready
    locks = ExitStack()
    try:
        app = QApplication([sys.argv[0]])
        _ensure_cyrillic_font(app)
        app.setApplicationName("Proficentr Desktop")
        translator = QTranslator(app)
        translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        translated = translator.load("qtbase_ru", translations)
        if translated:
            app.installTranslator(translator)
        app.setWindowIcon(app.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogDetailedView))
        stage = "validate_restart"
        from proficentr.instance import exclusive, storage_lock
        if args.update_ready:
            from proficentr.updater import validate_restart
            validate_restart(args.update_ready)
        stage = "app_lock"
        if not args.update_ready:
            # Only briefly test the update lock; the app lock lives until shutdown.
            with exclusive("update"):
                locks.enter_context(exclusive("app"))
        else:
            locks.enter_context(exclusive("app"))
        stage = "prepare_storage"
        storage = prepare_storage()
        if storage is None:
            if restart:
                raise RuntimeError("Не найдено хранилище обновления.")
            if args.smoke_test:
                raise ValueError("Для smoke-test задайте PROFICENTR_DATA_DIR.")
            selected = QFileDialog.getExistingDirectory(None, "Выберите пустую локальную папку для данных Proficentr")
            if not selected:
                return 0
            storage = prepare_storage(Path(selected))
        stage = "storage_lock"
        locks.enter_context(storage_lock(storage.root))
        stage = "open_database"
        with open_database(storage) as database, ExitStack() as widgets:
            if args.smoke_test and database.connection.session:
                raise PermissionError("Проверка запуска доступна только для тестовой базы без пользователей.")
            if not args.smoke_test:
                stage = "credentials"
                from proficentr.ui.security import credentials
                session = database.access
                session.storage_locked = True
                if not credentials(session, ready=args.update_ready):
                    return 0
                restart = None
            window = MainWindow(database.path, storage, database)
            widgets.callback(_dispose_window, window)
            window.show()
            if not args.smoke_test:
                window.settings_page.about_page.schedule_check()
            if args.smoke_test:
                if (not translated or app.windowIcon().isNull()
                        or not QFontMetrics(app.font()).inFontUcs4(ord("Я"))
                        or QCoreApplication.translate("QPlatformTheme", "Cancel") == "Cancel"):
                    raise RuntimeError("Проверьте русские ресурсы Qt, шрифт и значок.")
                scale = window.devicePixelRatioF()
                width, height = int(1366 / scale), int(768 / scale) - 64
                window.resize(width, height)
                for index in range(len(SECTIONS)):
                    window.navigation.setCurrentRow(index)
                    app.processEvents()
                    if window.width() > width or window.height() > height or not window.pages.currentWidget().isVisible():
                        raise RuntimeError("Раздел не помещается в рабочую область.")
                    expected = index
                    if window.pages.currentIndex() != expected:
                        raise RuntimeError("Не работает навигация.")
                window.navigation.setCurrentRow(0)
                from proficentr.working_library import catalog, RESOURCE_ROOT
                import hashlib
                from proficentr.docx_engine import validate_template
                for item in catalog():
                    resource=(RESOURCE_ROOT/item['path']).read_bytes()
                    if hashlib.sha256(resource).hexdigest()!=item['sha256']:raise ValueError('Повреждён ресурс рабочего шаблона.')
                    validate_template(resource)
                # CI fixtures may contain templates: exercise the renderer in the frozen EXE.
                templates = window.settings_page.templates_page.repository
                for version in templates.list_versions():
                    templates.test_document(version.id)
                frdo = window.settings_page.frdo_page.repository
                for kind in ('dpo', 'po'):
                    if frdo.active(kind) is not None:
                        frdo.structure(kind)
                contracts = window.contracts_page.repository
                for row in contracts.search():
                    if row[-1] != 'draft':
                        contracts.verify_document(row[0])
                orders = window.orders_page.repository
                for row in orders.search():
                    if row[-1] != "draft":
                        orders.verify_document(row[0])
                admission = window.admission_page.repository
                for document_id, in database.connection.execute("SELECT id FROM admission_documents WHERE file_path!=''"):
                    admission.file(document_id)
                for training_id, in database.connection.execute('SELECT DISTINCT training_id FROM admission_context_events'):
                    admission.review(training_id)
                exports = window.frdo_preparation_page.exports
                for package in exports.packages():
                    exports.file(package.id)
                issued = window.issued_documents_page.repository
                for row in issued.search(state='registered'):
                    issued.verify_document(row[0])
                    registered = issued.load(row[0])
                    if frdo.active(registered.direction) is not None:
                        prepared = window.frdo_preparation_page.repository.review(row[0])
                        if prepared.ready:
                            from proficentr.frdo_export import fill_xlsx
                            template = frdo.active(registered.direction)
                            fill_xlsx(frdo.source(template), registered.direction, [prepared])
                    for event in window.issued_documents_page.delivery.history(row[0]):
                        for evidence in window.issued_documents_page.delivery.evidence(event.id):
                            window.issued_documents_page.delivery.verify_evidence(evidence[0])
                if issued.search(state='registered'):
                    issued.export_xlsx('1900-01-01', '9999-12-31')
                QTimer.singleShot(200, app.quit)
            return app.exec()
    except Exception as error:
        if restart:
            from proficentr.updater import record_restart_failure
            return record_restart_failure(restart, stage, error)
        if args.smoke_test or app is None:
            if sys.stderr is not None:
                print(f"Smoke test failed: {type(error).__name__} at line {error.__traceback__.tb_lineno}", file=sys.stderr)
            return 1
        QMessageBox.critical(None, "Ошибка запуска", f"Не удалось запустить приложение.\n{error}")
        return 1
    finally:
        if app is not None:
            app.setWindowIcon(QIcon())
            if translator is not None:
                app.removeTranslator(translator)
        locks.close()


if __name__ == "__main__":
    raise SystemExit(main())
