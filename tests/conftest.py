import os
import pytest

from proficentr import settings

os.environ["QT_QPA_PLATFORM"] = "offscreen"


@pytest.fixture(autouse=True)
def isolated_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "config_file", lambda: tmp_path / "config" / "settings.json")
    # Изоляция настроек дочерних процессов, запускаемых тестом точки входа.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "child-config"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "child-appdata"))
    monkeypatch.delenv("PROFICENTR_DATA_DIR", raising=False)


@pytest.fixture(autouse=True)
def deny_network(monkeypatch):
    """Ordinary operations must never reach a real network, including Qt requests."""
    import socket
    from PySide6.QtNetwork import QNetworkAccessManager

    def forbidden(*args, **kwargs):
        raise AssertionError("Unexpected network access in test")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(QNetworkAccessManager, "createRequest", forbidden)


@pytest.fixture(scope="session", autouse=True)
def dispose_qt_windows():
    """Destroy remaining dialog trees before PySide tears down its Python callbacks."""
    yield
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app:
        for widget in app.topLevelWidgets():
            if widget.parentWidget() is None:
                widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
