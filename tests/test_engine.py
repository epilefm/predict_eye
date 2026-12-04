"""Ponta a ponta: motor + simulador Modbus + banco, com falhas injetadas."""

import time
from datetime import datetime, time as dtime, timedelta

import pytest

from predicteye.config import DbConfig
from predicteye.db.database import ensure_schema, make_engine
from predicteye.db.repo import Repository
from predicteye.device.simulator import WyesSimulator
from predicteye.engine.engine import CollectorEngine
from predicteye.model import Equipment, Line, Master, Rule, Schedule, Settings, Target


def wait_for(pred, timeout=10.0, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


@pytest.fixture()
def env(tmp_path):
    cfg = DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "e2e.db"))
    db = make_engine(cfg)
    ensure_schema(db)
    repo = Repository(db)
    sim = WyesSimulator({1: 2000, 2: 800, 3: 300}, seed=7).start()
    st = Settings(poll_interval_s=1, store_interval_s=10, offline_after_failures=2, offline_retry_s=5,
                  group_delay_ms=0, misfire_grace_min=10)
    repo.save_settings(st)
    line = repo.save_line(Line(name="Linha 01"))
    pid = repo.list_profiles()[0][0]
    mid = repo.save_master(Master(name="Master L1", host="127.0.0.1", port=sim.port, profile_id=pid, timeout_ms=300))
    eqs = [repo.save_equipment(Equipment(name=f"Eq{n}", line_id=line, master_id=mid, slave_no=n)) for n in (1, 2, 3)]
    engine = CollectorEngine(db, mode="app", requested_by="teste")
    ok, msg = engine.start()
    assert ok, msg
    yield {"repo": repo, "sim": sim, "engine": engine, "eqs": eqs, "mid": mid, "line": line, "db": db, "cfg": cfg}
    engine.stop()
    sim.stop()
    db.dispose()


def eq_state(engine, eq_id):
    return engine.snapshot()["equipment"][eq_id]["state"]


def test_live_values_and_manual_command(env):
    engine, eqs = env["engine"], env["eqs"]
    assert wait_for(lambda: all(eq_state(engine, e) == "on" for e in eqs))
    snap = engine.snapshot()
    e1 = snap["equipment"][eqs[0]]
    assert e1["power_w"] > 1000 and 200 < e1["voltage_v"] < 240 and e1["temp_c"] is not None
    assert snap["masters"][env["mid"]]["state"] == "online"
    assert snap["masters"][env["mid"]]["slaves_online"] == 3

    [req] = engine.request_command([eqs[0]], "off")
    assert req.done.wait(10) and req.ok, req.message
    assert wait_for(lambda: eq_state(engine, eqs[0]) == "off")
    # comando repetido enquanto o primeiro está na fila é recusado, não duplicado
    reqs = engine.request_command([eqs[1], eqs[1]], "off")
    assert reqs[0].done.wait(10)
    assert reqs[1].done.wait(10)
    assert sum(r.ok for r in reqs) == 1


def test_slave_offline_then_back(env):
    engine, sim, eqs = env["engine"], env["sim"], env["eqs"]
    assert wait_for(lambda: eq_state(engine, eqs[1]) == "on")
    sim.set_silent(2, True)
    assert wait_for(lambda: eq_state(engine, eqs[1]) == "offline", timeout=10)
    assert eq_state(engine, eqs[0]) == "on"  # os outros continuam normais
    [req] = engine.request_command([eqs[1]], "off")
    assert req.done.wait(10) and not req.ok
    sim.set_silent(2, False)
    assert wait_for(lambda: eq_state(engine, eqs[1]) == "on", timeout=12)
    engine.recorder.flush(force=True)
    msgs = [e["message"] for e in env["repo"].list_events()]
    assert any("parou de responder" in m for m in msgs) and any("voltou a responder" in m for m in msgs)


def test_master_down_and_reconnect(env):
    engine, sim, eqs, mid = env["engine"], env["sim"], env["eqs"], env["mid"]
    assert wait_for(lambda: engine.snapshot()["masters"][mid]["state"] == "online")
    port = sim.port
    sim.stop()
    assert wait_for(lambda: engine.snapshot()["masters"][mid]["state"] == "offline", timeout=15)
    assert all(eq_state(engine, e) == "offline" for e in eqs)
    sim2 = WyesSimulator({1: 2000, 2: 800, 3: 300}, port=port, seed=8).start()
    env["sim"] = sim2
    try:
        assert wait_for(lambda: engine.snapshot()["masters"][mid]["state"] == "online", timeout=40)
        assert wait_for(lambda: eq_state(engine, eqs[0]) == "on", timeout=10)
    finally:
        pass


def test_recording_survives_database_outage(env, monkeypatch):
    engine, repo, eqs = env["engine"], env["repo"], env["eqs"]
    assert wait_for(lambda: eq_state(engine, eqs[0]) == "on")
    real = repo.write_batch
    calls = {"n": 0}

    def broken(*a, **k):
        calls["n"] += 1
        raise RuntimeError("[08S01] Communication link failure")

    monkeypatch.setattr(engine.recorder.repo, "write_batch", broken)
    time.sleep(3)
    engine.recorder.close_all_windows()
    assert not engine.recorder.flush(force=True)
    assert engine.recorder.db_ok is False and engine.snapshot()["engine"]["db_ok"] is False
    pending = engine.recorder.pending_counts
    assert pending["readings"] >= 3 and pending["hours"] >= 3
    monkeypatch.setattr(engine.recorder.repo, "write_batch", real)
    assert engine.recorder.flush(force=True)
    assert engine.recorder.db_ok
    from sqlalchemy import func, select
    from predicteye.db import schema as s
    with env["db"].connect() as conn:
        n_read = conn.execute(select(func.count()).select_from(s.reading)).scalar()
        wh_read = conn.execute(select(func.sum(s.reading.c.energy_wh))).scalar() or 0
        wh_hour = conn.execute(select(func.sum(s.energy_hour.c.energy_wh))).scalar() or 0
    assert n_read >= 3
    # A energia por hora não pode ser contada em dobro depois da falha.
    assert wh_hour == pytest.approx(wh_read, rel=0.05, abs=0.05)
    msgs = [e["message"] for e in repo.list_events()]
    engine.recorder.flush(force=True)
    msgs = [e["message"] for e in repo.list_events()]
    assert any("restabelecida" in m for m in msgs)


def test_second_engine_is_refused(env):
    other = CollectorEngine(env["db"], mode="service")
    ok, msg = other.start()
    assert not ok and "já está rodando" in msg


def test_remote_command_through_database(env):
    engine, repo, eqs = env["engine"], env["repo"], env["eqs"]
    assert wait_for(lambda: eq_state(engine, eqs[2]) == "on")
    cid = repo.insert_command(eqs[2], "off", "remote", "tela-remota")
    assert wait_for(lambda: repo.get_command(cid)["status"] in ("ok", "failed"), timeout=10)
    assert repo.get_command(cid)["status"] == "ok"
    assert wait_for(lambda: eq_state(engine, eqs[2]) == "off")


def test_schedule_with_revert_and_misfire(env):
    engine, repo, eqs = env["engine"], env["repo"], env["eqs"]
    engine.auto_schedule = False   # o teste controla o relógio do agendador
    assert wait_for(lambda: eq_state(engine, eqs[0]) == "on")
    t = datetime.now().replace(second=0, microsecond=0) + timedelta(minutes=2)
    sc = Schedule(name="Teste revert", targets=[Target("equipment", eqs[0])],
                  rules=[Rule(action="off", kind="daily", at_time=dtime(t.hour, t.minute), revert_after_min=1)])
    repo.save_schedule(sc)
    engine.reload_now()
    assert wait_for(lambda: len(engine.scheduler.schedules) == 1, timeout=6)
    runner = engine.scheduler
    runner._cursor_loaded = True
    runner.cursor = t - timedelta(seconds=30)
    runner.tick(t + timedelta(seconds=5))
    assert wait_for(lambda: eq_state(engine, eqs[0]) == "off", timeout=8)
    pend = repo.list_pending_actions()
    assert len(pend) == 1 and pend[0]["action"] == "on"
    runner.tick(t + timedelta(minutes=1, seconds=5))
    assert wait_for(lambda: eq_state(engine, eqs[0]) == "on", timeout=8)
    assert repo.list_pending_actions() == []

    # Coletor "parado" por 2 horas: a execução atrasada além da tolerância é registrada, não executada.
    runner.cursor = t - timedelta(seconds=30)
    runner.tick(t + timedelta(hours=2))
    engine.recorder.flush(force=True)
    assert any("não foi executado" in e["message"] for e in repo.list_events())
    assert eq_state(engine, eqs[0]) == "on"

    # Relógio voltando não repete execução.
    runner.tick(t - timedelta(hours=1))
    assert runner.cursor == t - timedelta(hours=1)


def test_config_reload_adds_equipment_while_running(env):
    engine, repo, sim = env["engine"], env["repo"], env["sim"]
    new_id = repo.save_equipment(Equipment(name="Novo", line_id=env["line"], master_id=env["mid"], slave_no=9))
    assert wait_for(lambda: new_id in engine.snapshot()["equipment"], timeout=8)
    # slave 9 não existe no simulador → fica offline sem atrapalhar os outros
    assert wait_for(lambda: eq_state(engine, new_id) == "offline", timeout=10)
    assert eq_state(engine, env["eqs"][0]) in ("on", "off")
    repo.delete_equipment(new_id)
    assert wait_for(lambda: new_id not in engine.snapshot()["equipment"], timeout=8)


def test_commands_disabled_setting(env):
    engine, repo, eqs = env["engine"], env["repo"], env["eqs"]
    st = repo.get_settings()
    st.commands_enabled = False
    repo.save_settings(st)
    engine.reload_now()
    assert wait_for(lambda: not engine.settings.commands_enabled, timeout=6)
    [req] = engine.request_command([eqs[0]], "off")
    assert req.done.wait(5) and not req.ok and "desativados" in req.message


def test_alarm_on_overheat(env):
    engine, repo, sim, eqs = env["engine"], env["repo"], env["sim"], env["eqs"]
    e = [x for x in repo.list_equipment() if x.id == eqs[0]][0]
    e.alarm_temp_c = 20.0  # o simulador está acima disso
    repo.save_equipment(e)
    engine.reload_now()
    assert wait_for(lambda: "temp" in engine.snapshot()["equipment"][eqs[0]]["alarms"], timeout=8)
    engine.recorder.flush(force=True)
    assert any("Temperatura alta" in ev["message"] for ev in repo.list_events())
