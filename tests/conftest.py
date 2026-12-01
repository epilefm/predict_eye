import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Preferências de tela num arquivo temporário (não mexe no registro de quem roda os testes)
import tempfile  # noqa: E402

os.environ.setdefault("PREDICTEYE_UI_INI", os.path.join(tempfile.mkdtemp(prefix="pe_ui_"), "ui.ini"))


import pytest  # noqa: E402


@pytest.fixture(scope="session")
def qapp_offscreen():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture(autouse=True)
def _ui_prefs_per_test(tmp_path, monkeypatch):
    """Cada teste começa com as preferências de tela padrão (visualização, filtros)."""
    monkeypatch.setenv("PREDICTEYE_UI_INI", str(tmp_path / "ui.ini"))
