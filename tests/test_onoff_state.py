"""Ligado/desligado: relé × consumo (o caso da linha 13: equipamento ligado aparecendo desligado)."""

import time

import pytest

from predicteye.config import DbConfig
from predicteye.db.database import ensure_schema, make_engine
from predicteye.db.repo import Repository
from predicteye.device.profile import Point
from predicteye.device.simulator import WyesSimulator
from predicteye.engine.engine import CollectorEngine
from predicteye.engine.state import StateStore, consuming, effective_state
from predicteye.model import Equipment, Line, Master, Settings
from predicteye.ui.widgets import is_on, state_text, visual_state


def wait_for(pred, timeout=10.0, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


@pytest.mark.parametrize("relay, values, expected", [
    (True, {"power_w": 1500, "current_a": 7}, "on"),
    (True, {"power_w": 2, "current_a": 0.01}, "on"),        # energizado, mas parado (sem consumo)
    (False, {"power_w": 0, "current_a": 0.0}, "off"),
    (False, {"power_w": 1500, "current_a": 7}, "on"),       # relé lido errado: está consumindo
    (False, {"power_w": 1500, "current_a": 0.0}, "off"),    # medidas discordam: não arrisca
    (None, {"power_w": 900}, "on"),                          # sem leitura do relé: decide pelo consumo
    (None, {"current_a": 0.02}, "off"),
    (None, {}, "online"),
])
def test_effective_state(relay, values, expected):
    assert effective_state(relay, consuming(values)) == expected


def test_mismatch_shows_on_warns_once_and_clears():
    events = []
    st = StateStore(lambda level, kind, msg, eq, m: events.append((level, kind, msg)))
    st.set_topology([Line(id=1, name="Linha 13")], [Master(id=1, name="M13", host="10.0.0.1")],
                    [Equipment(id=5, name="Forno 3", line_id=1, master_id=1, slave_no=3)], Settings())
    sample = {"ts": None, "relay_on": False, "power_w": 2100.0, "current_a": 9.6}
    st.on_sample(5, dict(sample))
    st.on_sample(5, dict(sample))
    live = st.equipment[5]
    assert live["state"] == "on" and live["relay_mismatch"] is True
    relay_events = [e for e in events if e[1] == "relay"]
    assert len(relay_events) == 1 and "Descobrir mapa" in relay_events[0][2]
    assert visual_state(live) == "mismatch" and state_text(live) == "Ligado · relé não confere"
    assert is_on(live)                                       # o botão vira "Desligar"
    st.on_sample(5, {"ts": None, "relay_on": False, "power_w": 1.0, "current_a": 0.0})
    assert st.equipment[5]["state"] == "off" and not st.equipment[5]["relay_mismatch"]
    st.on_sample(5, {"ts": None, "relay_on": True, "power_w": 3.0, "current_a": 0.01})
    assert state_text(st.equipment[5]) == "Ligado · sem consumo"


@pytest.fixture()
def wrong_relay_env(tmp_path):
    """O app lê o 'estado do relé' num endereço errado (coil 9, sempre 0); o comando (coil 0) está certo."""
    db = make_engine(DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "r.db")))
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings(poll_interval_s=1, store_interval_s=10, offline_after_failures=2, group_delay_ms=0))
    sim = WyesSimulator({1: 2000, 2: 900}, seed=31).start()
    pid, prof = repo.list_profiles()[0]
    prof.points["relay_state"] = Point(fc=1, address=9, type="bool")
    repo.save_profile(pid, prof)
    line = repo.save_line(Line(name="Linha 13"))
    mid = repo.save_master(Master(name="M13", host="127.0.0.1", port=sim.port, profile_id=pid, timeout_ms=300))
    eqs = [repo.save_equipment(Equipment(name=f"Eq{n}", line_id=line, master_id=mid, slave_no=n)) for n in (1, 2)]
    engine = CollectorEngine(db, mode="app", requested_by="teste")
    assert engine.start()[0]
    yield dict(repo=repo, sim=sim, engine=engine, eqs=eqs)
    engine.stop()
    sim.stop()
    db.dispose()


def test_wrong_relay_address_still_shows_on_and_commands_work(wrong_relay_env):
    w = wrong_relay_env
    engine, sim, eqs = w["engine"], w["sim"], w["eqs"]
    snap = lambda: engine.snapshot()["equipment"][eqs[0]]  # noqa: E731
    # antes: aparecia "Desligado" com o equipamento ligado
    assert wait_for(lambda: snap()["state"] == "on" and snap()["relay_mismatch"])
    [req] = engine.request_command([eqs[0]], "off")
    assert req.done.wait(10) and req.ok, req.message
    assert wait_for(lambda: not sim.slaves[1].relay_on, 3)
    assert wait_for(lambda: snap()["state"] == "off" and not snap()["relay_mismatch"])
    # ligar: a leitura do relé (errada) não confirma, mas o consumo confirma
    [req] = engine.request_command([eqs[0]], "on")
    assert req.done.wait(15) and req.ok, req.message
    assert "confirmado pelo consumo" in req.message
    assert wait_for(lambda: snap()["state"] == "on")
    engine.recorder.flush(force=True)
    msgs = [e["message"] for e in w["repo"].list_events()]
    assert any("relé aparece DESLIGADO" in m for m in msgs)


def test_command_that_really_fails_is_still_reported_as_failure(wrong_relay_env):
    """Se nem o relé nem o consumo confirmam, continua sendo falha (nunca um falso sucesso)."""
    w = wrong_relay_env
    engine, sim, eqs = w["engine"], w["sim"], w["eqs"]
    assert wait_for(lambda: engine.snapshot()["equipment"][eqs[1]]["state"] == "on")
    [req] = engine.request_command([eqs[1]], "off")
    assert req.done.wait(10) and req.ok
    assert wait_for(lambda: not sim.slaves[2].relay_on, 3)
    sim.server.on_write = lambda unit, kind, addr, value: sim.server.unit(unit).coils.__setitem__(addr, False)
    [req] = engine.request_command([eqs[1]], "on")      # o "relé" não obedece
    assert req.done.wait(15) and not req.ok, req.message
