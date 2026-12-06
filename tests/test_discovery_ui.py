"""Assistente "Descobrir mapa" montado de verdade (sem tela), com motor e simulador reais."""

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from predicteye.config import DbConfig, LocalConfig
from predicteye.db.database import ensure_schema, make_engine
from predicteye.db.repo import Repository
from predicteye.device.profile import Point, Profile, RelayWrite
from predicteye.device.simulator import WyesSimulator
from predicteye.engine.engine import CollectorEngine
from predicteye.model import Equipment, Line, Master, Settings

TIMINGS = dict(on=2.5, off=2.0, interval=0.25, settle=0.8, timeout=0.4, skip_confirm=True)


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


def module_map() -> Profile:
    """O módulo "real" deste teste: nada parecido com o mapa inicial do app."""
    return Profile(
        name="real",
        points={
            "voltage": Point(fc=4, address=20, type="float32", word_order="CDAB"),
            "current": Point(fc=4, address=10, type="uint16", scale=0.001),
            "power": Point(fc=4, address=30, type="float32", word_order="ABCD"),
            "temperature": Point(fc=4, address=50, type="int16", scale=0.1),
            "relay_state": Point(fc=1, address=7, type="bool"),
        },
        relay=RelayWrite(fc=5, address=7))


@pytest.fixture()
def world(tmp_path, monkeypatch, request):
    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados"))
    from predicteye import paths

    paths.reset_cache()
    cfg = LocalConfig(db=DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "d.db")), configured=True,
                      close_to_tray=False)
    db = make_engine(cfg.db)
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings(poll_interval_s=1, store_interval_s=10, offline_after_failures=2, group_delay_ms=0))
    sim_map, sim_slaves = getattr(request, "param", (module_map, {1: 2500, 2: 900}))
    sim = WyesSimulator(sim_slaves, profile=sim_map(), seed=21).start()
    pid, prof = repo.list_profiles()[0]
    prof.relay = RelayWrite(fc=5, address=7)       # só o comando do relé confere com o módulo
    repo.save_profile(pid, prof)
    line = repo.save_line(Line(name="Linha 05"))
    mid = repo.save_master(Master(name="Master Linha 05", host="127.0.0.1", port=sim.port, profile_id=pid,
                                  timeout_ms=400))
    eqs = [repo.save_equipment(Equipment(name=f"Forno {n}", line_id=line, master_id=mid, slave_no=n)) for n in (1, 2)]
    engine = CollectorEngine(db, mode="app")
    assert engine.start()[0]
    from predicteye.ui.context import AppContext

    ctx = AppContext(cfg, db, engine)
    ctx.start()
    errors = []
    old_hook = sys.excepthook
    sys.excepthook = lambda *a: errors.append(a)
    yield dict(ctx=ctx, repo=repo, sim=sim, engine=engine, mid=mid, pid=pid, eqs=eqs, errors=errors)
    sys.excepthook = old_hook
    ctx.snap_timer.stop()
    ctx.topo_timer.stop()
    engine.stop()
    sim.stop()
    db.dispose()
    paths.reset_cache()


def open_dialog(app, w, **kw):
    from predicteye.ui.discovery_dialog import DiscoveryDialog

    ctx = w["ctx"]
    assert pump(app, lambda: ctx.topo.master(w["mid"]) is not None and len(ctx.topo.equipment) == 2, 10)
    assert pump(app, lambda: ctx.commands_enabled(), 10)
    dlg = DiscoveryDialog(None, ctx, ctx.topo.master(w["mid"]), timings=TIMINGS, **kw)
    dlg.show()
    return dlg


def test_wizard_finds_map_applies_it_and_power_shows_up(app, world):
    w = world
    dlg = open_dialog(app, w, slave_no=1)
    assert dlg.r_app.isEnabled() and dlg.r_app.isChecked()
    assert dlg._slave_no() == 1
    dlg._primary()                                           # Começar
    assert dlg.stack.currentIndex() == 1
    assert pump(app, lambda: w["engine"].workers[w["mid"]].paused, 5)   # coleta pausada durante o teste
    assert pump(app, lambda: dlg.stack.currentIndex() == 2, 40), dlg.prep_error.label.text()
    assert not w["engine"].workers[w["mid"]].paused                      # e retomada no final
    keys = [r.key for r in dlg.rows]
    assert {"voltage", "current", "power", "temperature"} <= set(keys)
    assert set_prop_tone(dlg.summary) == "success"
    assert dlg.report_path and dlg.report_path.exists()
    assert "LEITURAS CRUAS" in dlg.report_path.read_text(encoding="utf-8")
    assert pump(app, lambda: w["sim"].slaves[1].relay_on, 5)             # religado
    # a escala da corrente pode ser trocada e o valor acompanha
    cur = next(r for r in dlg.rows if r.key == "current")
    before = cur.on_item.text()
    cur.scale.setCurrentIndex((cur.scale.currentIndex() + 1) % cur.scale.count())
    assert cur.on_item.text() != before
    cur.scale.setCurrentIndex(0)
    # o padrão é um perfil novo só para este master; aqui o teste escolhe atualizar o compartilhado
    assert dlg.t_new.isChecked()
    dlg.t_update.setChecked(True)
    dlg._apply()
    assert pump(app, lambda: dlg.applied, 10), dlg.apply_error.text()
    profiles = dict((p.name, p) for _, p in w["repo"].list_profiles())
    assert any("antes da descoberta" in n for n in profiles)
    new = w["repo"].get_profile(w["pid"])
    assert (new.points["power"].fc, new.points["power"].address) == (4, 30)
    assert "descoberto automaticamente" in new.notes
    # a coleta passa a ler a potência certa
    ctx = w["ctx"]
    assert pump(app, lambda: (ctx.eq_live(w["eqs"][0]).get("power_w") or 0) > 1500, 20)
    assert not w["errors"], w["errors"]


def set_prop_tone(banner):
    return banner.property("tone")


def test_wizard_manual_switch_off(app, world):
    w = world
    dlg = open_dialog(app, w, slave_no=2)
    dlg.r_manual.setChecked(True)
    dlg._primary()
    assert pump(app, lambda: dlg.manual_banner.isVisible(), 30)
    sim = w["sim"]                                             # "desligar na máquina"
    sim.slaves[2].relay_on = False
    sim._set_relay_memory(sim.slaves[2])
    time.sleep(0.7)
    dlg.manual_banner.button.click()
    assert pump(app, lambda: dlg.stack.currentIndex() == 2, 30), dlg.prep_error.label.text()
    assert "Pode religar" in dlg.msgs.text()
    assert {"current", "power"} <= {r.key for r in dlg.rows}
    dlg.close()
    assert not w["errors"], w["errors"]


def test_closing_mid_test_switches_equipment_back_on(app, world, monkeypatch):
    w = world
    import predicteye.ui.discovery_dialog as dd

    monkeypatch.setattr(dd, "confirm", lambda *a, **k: True)
    dlg = open_dialog(app, w, slave_no=1)
    dlg.timings = dict(TIMINGS, off=8.0)
    dlg._primary()
    assert pump(app, lambda: dlg._session is not None and dlg._session.capture.relay_switched_off, 30)
    assert pump(app, lambda: not w["sim"].slaves[1].relay_on, 3)
    dlg.reject()                                             # fechar no meio, com o equipamento desligado
    assert pump(app, lambda: w["sim"].slaves[1].relay_on, 10), "o equipamento tem de ser religado"
    assert pump(app, lambda: not w["engine"].workers[w["mid"]].paused, 5)
    assert not w["errors"], w["errors"]


def test_wizard_reports_unreachable_slave_on_first_page(app, world):
    w = world
    dlg = open_dialog(app, w)
    dlg.eq.setCurrentIndex(dlg.eq.count() - 1)                # "Outro número de slave…"
    assert dlg.f_slave.isVisible()
    dlg.slave.setValue(9)
    w["sim"].set_silent(9)
    dlg.r_none.setChecked(True)
    dlg._primary()
    assert pump(app, lambda: dlg.stack.currentIndex() == 0 and dlg.prep_error.isVisible(), 20)
    assert "não respondeu" in dlg.prep_error.label.text()
    dlg.close()


def test_app_switch_off_unavailable_when_commands_blocked(app, world):
    w = world
    st = w["repo"].get_settings()
    st.commands_enabled = False
    w["repo"].save_settings(st)
    w["ctx"].reload_topology()
    assert pump(app, lambda: not w["ctx"].settings.commands_enabled, 10)
    from predicteye.ui.discovery_dialog import DiscoveryDialog

    dlg = DiscoveryDialog(None, w["ctx"], w["ctx"].topo.master(w["mid"]), timings=TIMINGS)
    assert not dlg.r_app.isEnabled() and dlg.r_manual.isChecked()
    assert "bloqueados" in dlg.r_app_help.text()
    dlg.close()


def test_wizard_default_creates_new_profile_for_this_and_chosen_masters(app, world):
    """Na fábrica, o mapa do SMD-14 foi gravado no perfil que a linha 13 também usava. Agora o padrão
    é um perfil novo, e só os masters marcados passam a usá-lo."""
    w = world
    repo, ctx = w["repo"], w["ctx"]
    other = repo.save_master(Master(name="Master Linha 06", host="127.0.0.1", port=w["sim"].port + 1,
                                    profile_id=w["pid"], timeout_ms=300))
    third = repo.save_master(Master(name="Master Linha 13", host="127.0.0.1", port=w["sim"].port + 2,
                                    profile_id=w["pid"], timeout_ms=300))
    ctx.reload_topology()
    assert pump(app, lambda: ctx.topo.master(third) is not None, 10)
    before = repo.get_profile(w["pid"]).to_json()
    dlg = open_dialog(app, w, slave_no=1)
    dlg._primary()
    assert pump(app, lambda: dlg.stack.currentIndex() == 2, 40), dlg.prep_error.label.text()
    dlg._others = {other}
    dlg._apply()
    assert pump(app, lambda: dlg.applied, 10), dlg.apply_error.text()
    masters = {m.id: m for m in repo.list_masters()}
    new_pid = masters[w["mid"]].profile_id
    assert new_pid != w["pid"] and masters[other].profile_id == new_pid
    assert masters[third].profile_id == w["pid"]                 # a "linha 13" não foi tocada
    assert repo.get_profile(w["pid"]).to_json() == before
    assert repo.get_profile(new_pid).points["power"].address == 30


def oven_map() -> Profile:
    """Forno trifásico: uma medição de corrente por fase, sem potência medida."""
    return Profile(
        name="forno real",
        points={
            "voltage": Point(fc=3, address=0, type="uint16", scale=0.1),
            "current": Point(fc=3, address=10, type="uint16", scale=0.01),
            "current_2": Point(fc=3, address=11, type="uint16", scale=0.01),
            "current_3": Point(fc=3, address=12, type="uint16", scale=0.01),
            "temperature": Point(fc=3, address=5, type="int16", scale=0.1),
            "relay_state": Point(fc=1, address=7, type="bool"),
        },
        relay=RelayWrite(fc=5, address=7))


@pytest.mark.parametrize("world", [(oven_map, {1: 9000, 2: 900})], indirect=True)
def test_wizard_three_phase_oven_sums_the_phases(app, world):
    w = world
    sim = w["sim"]
    dlg = open_dialog(app, w, slave_no=1)
    dlg._primary()
    assert pump(app, lambda: dlg.stack.currentIndex() == 2, 40), dlg.prep_error.label.text()
    keys = {r.key for r in dlg.rows}
    assert {"current", "current_2", "current_3"} <= keys and "power" not in keys
    assert dlg.three.isChecked() and not dlg.derive_box.isHidden() and dlg.derive.isChecked()
    dlg._apply()
    assert pump(app, lambda: dlg.applied, 10), dlg.apply_error.text()
    pid = next(x.profile_id for x in w["repo"].list_masters() if x.id == w["mid"])
    new = w["repo"].get_profile(pid)
    assert new.three_phase and new.power_from_current
    assert new.current_keys() == ["current", "current_2", "current_3"]
    ctx = w["ctx"]
    assert pump(app, lambda: len(ctx.eq_live(w["eqs"][0]).get("current_parts") or []) == 3, 20)
    live = ctx.eq_live(w["eqs"][0])
    assert live["current_a"] == pytest.approx(sim.slaves[1].current_a, rel=0.2)
    assert (live.get("power_w") or 0) > 0
    assert not w["errors"], w["errors"]
