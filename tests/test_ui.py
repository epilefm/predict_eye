"""Interface montada de verdade (sem tela), com motor e simulador reais."""

import os
import sys
import time
from datetime import time as dtime

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from predicteye.config import DbConfig, LocalConfig
from predicteye.db.database import ensure_schema, make_engine
from predicteye.db.repo import Repository
from predicteye.device.simulator import WyesSimulator
from predicteye.engine.engine import CollectorEngine
from predicteye.model import Equipment, Line, Master, Settings


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication(sys.argv)
    from predicteye.ui import theme

    a.setStyle("Fusion")
    a.setStyleSheet(theme.stylesheet())
    yield a


def pump(app, cond=None, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond is not None and cond():
            return True
        time.sleep(0.02)
    return cond is None


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados"))
    cfg = LocalConfig(db=DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "ui.db")), configured=True,
                      close_to_tray=False)
    db = make_engine(cfg.db)
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings(poll_interval_s=1, store_interval_s=10, offline_after_failures=2, group_delay_ms=0))
    sim = WyesSimulator({1: 1500, 2: 700, 3: 200}, seed=3).start()
    line = repo.save_line(Line(name="Linha A"))
    pid = repo.list_profiles()[0][0]
    mid = repo.save_master(Master(name="M1", host="127.0.0.1", port=sim.port, profile_id=pid, timeout_ms=300))
    eqs = [repo.save_equipment(Equipment(name=f"Máquina {n}", line_id=line, master_id=mid, slave_no=n))
           for n in (1, 2, 3)]
    engine = CollectorEngine(db, mode="app")
    assert engine.start()[0]
    errors = []
    old_hook = sys.excepthook
    sys.excepthook = lambda *a: errors.append(a)
    yield {"cfg": cfg, "db": db, "repo": repo, "sim": sim, "engine": engine, "eqs": eqs, "line": line,
           "mid": mid, "errors": errors}
    sys.excepthook = old_hook
    engine.stop()
    sim.stop()
    db.dispose()


def test_main_window_local_mode_all_pages(app, world):
    from predicteye.ui.context import AppContext
    from predicteye.ui.main_window import MainWindow

    ctx = AppContext(world["cfg"], world["db"], world["engine"])
    win = MainWindow(ctx)
    win.show()
    ctx.start()
    mon = win.pages["monitor"]
    assert pump(app, lambda: len(mon.tiles) == 3)
    assert pump(app, lambda: all(ctx.eq_live(e).get("state") == "on" for e in world["eqs"]))
    tile = mon.tiles[world["eqs"][0]]
    assert pump(app, lambda: tile.action.text() == "Desligar" and tile.action.isEnabled())
    mon._select(world["eqs"][0])
    assert mon.detail.isVisible()
    for key in ("consumption", "schedules", "registry", "diagnostics", "events", "settings", "monitor"):
        win.go(key)
        pump(app, timeout=0.6)
    assert win.pill_engine.plain == "Coleta ativa neste PC"
    # comando pelo contexto (o mesmo caminho do botão, sem o diálogo de confirmação)
    results = []
    ctx.send_command([world["eqs"][1]], "off", results.extend)
    assert pump(app, lambda: bool(results), 15)
    assert results[0][1] is True, results
    assert pump(app, lambda: ctx.eq_live(world["eqs"][1]).get("state") == "off")
    win._quitting = True
    win.close()
    assert not world["errors"], world["errors"]


def test_remote_mode_reads_database_and_sends_commands(app, world):
    from predicteye.ui.context import AppContext

    ctx = AppContext(world["cfg"], world["db"], None)  # tela em "outro PC": sem motor próprio
    ctx.start()
    assert pump(app, lambda: ctx.snapshot.get("engine", {}).get("alive") is True, 15)
    assert pump(app, lambda: ctx.eq_live(world["eqs"][2]).get("state") == "on", 15)
    results = []
    ctx.send_command([world["eqs"][2]], "off", results.extend)
    assert pump(app, lambda: bool(results), 30)
    assert results[0][1] is True, results
    # A coleta para: a tela remota não pode continuar mostrando "ligado"
    world["engine"].stop("teste")
    assert pump(app, lambda: ctx.snapshot.get("engine", {}).get("alive") is False, 15)
    assert pump(app, lambda: ctx.eq_live(world["eqs"][0]).get("state") == "unknown", 10)
    assert not ctx.commands_enabled()
    ctx.snap_timer.stop()
    ctx.topo_timer.stop()


def test_gui_survives_database_failure(app, world, monkeypatch):
    from predicteye.ui.context import AppContext
    from predicteye.ui.main_window import MainWindow

    ctx = AppContext(world["cfg"], world["db"], None)
    win = MainWindow(ctx)
    win.show()

    def boom(*a, **k):
        raise RuntimeError("[08001] Named Pipes Provider: Could not open a connection to SQL Server")

    monkeypatch.setattr(ctx.repo, "live_snapshot", boom)
    ctx.poll_snapshot()
    assert pump(app, lambda: ctx.snapshot.get("engine", {}).get("db_ok") is False, 10)
    pump(app, timeout=0.3)
    assert win.db_banner.isVisible()
    assert "Servidor não encontrado" in win.db_banner.label.text()
    win._quitting = True
    win.close()


def test_master_dialog_rejects_invalid_input(app, world):
    from predicteye.ui.context import AppContext
    from predicteye.ui.dialogs import MasterDialog

    ctx = AppContext(world["cfg"], world["db"], world["engine"])
    ctx.reload_topology()
    assert pump(app, lambda: bool(ctx.topo.profiles), 5)
    dlg = MasterDialog(None, ctx)
    dlg.show()
    dlg.name.setText("Teste")
    dlg.host.setText("10.0.300.1")
    dlg._on_ok()
    assert pump(app, lambda: dlg.general_error.isVisible(), 5)
    assert "inválido" in dlg.general_error.text().lower()
    dlg.host.setText("127.0.0.1")
    dlg.port.setValue(world["sim"].port)  # endereço já cadastrado no M1
    dlg._on_ok()
    assert pump(app, lambda: "já está cadastrado" in dlg.general_error.text(), 5)
    assert len(world["repo"].list_masters()) == 1


def test_schedule_page_create_and_save(app, world):
    from predicteye.ui.context import AppContext
    from predicteye.ui.pages.schedules import SchedulesPage

    ctx = AppContext(world["cfg"], world["db"], world["engine"])
    ctx.reload_topology()
    assert pump(app, lambda: len(ctx.topo.equipment) == 3, 5)
    page = SchedulesPage(ctx)
    page.show()
    page._new()
    page.name.setText("Desligar almoço")
    page._save()  # sem alvo: deve recusar
    assert "ao menos um equipamento" in page.errors.text()
    top = page.targets.topLevelItem(0)
    top.setCheckState(0, Qt.CheckState.Checked)
    rule = page.editing.rules[0]
    page.rule_editor.at.setTime(page.rule_editor.at.time().fromString("12:00", "HH:mm"))
    page.rule_editor.revert.setChecked(True)
    page.rule_editor.rev_h.setValue(1)
    page.rule_editor.rev_m.setValue(0)
    assert rule.at_time == dtime(12, 0) and rule.revert_after_min == 60
    page._save()
    assert pump(app, lambda: bool(world["repo"].list_schedules()), 5)
    sc = world["repo"].list_schedules()[0]
    assert sc.name == "Desligar almoço" and sc.targets[0].type == "line"
    assert sc.rules[0].revert_after_min == 60
