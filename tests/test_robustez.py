"""Revisão de robustez (1.8.0): nada pode parar a coleta, travar a tela ou crescer sem limite."""

import os
import struct
import threading
import time
from datetime import datetime, timedelta

import pytest

from predicteye.config import DbConfig
from predicteye.db.database import ensure_schema, make_engine, set_query_timeout, QUERY_TIMEOUT_S
from predicteye.db.repo import Repository
from predicteye.device import learn as L
from predicteye.device.profile import Point, RelayWrite, default_wyes_profile, with_relay_command
from predicteye.device.simulator import WyesSimulator
from predicteye.engine.engine import CollectorEngine
from predicteye.engine.scheduler import ScheduleRunner
from predicteye.model import Equipment, Line, Master, Settings


def wait_for(pred, timeout=10.0, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


# -- coleta que se recupera sozinha ---------------------------------------------------------


@pytest.fixture()
def env(tmp_path):
    db = make_engine(DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "r.db")))
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings(poll_interval_s=1, store_interval_s=10, offline_after_failures=2, group_delay_ms=0))
    sim = WyesSimulator({1: 1500}, seed=71).start()
    pid = repo.list_profiles()[0][0]
    line = repo.save_line(Line(name="L"))
    mid = repo.save_master(Master(name="M", host="127.0.0.1", port=sim.port, profile_id=pid, timeout_ms=300))
    eq = repo.save_equipment(Equipment(name="E", line_id=line, master_id=mid, slave_no=1))
    engine = CollectorEngine(db, mode="app")
    assert engine.start()[0]
    yield dict(repo=repo, sim=sim, engine=engine, mid=mid, eq=eq)
    engine.stop()
    sim.stop()
    db.dispose()


def test_unexpected_error_in_a_cycle_does_not_stop_collection(env):
    """Antes: um erro inesperado matava a coleta daquele master até reiniciar o app."""
    engine, mid, eq = env["engine"], env["mid"], env["eq"]
    w = engine.workers[mid]
    assert wait_for(lambda: engine.snapshot()["equipment"][eq]["state"] == "on")
    orig = w._poll_cycle
    calls = {"n": 0}

    def boom():
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("dado estranho")
        return orig()

    w._poll_cycle = boom
    assert wait_for(lambda: calls["n"] > 3, 15)
    assert w.is_alive()                                          # a mesma thread seguiu viva
    [req] = engine.request_command([eq], "off")
    assert req.done.wait(10) and req.ok, req.message             # e o liga/desliga continua funcionando


def test_watchdog_revives_a_dead_collector(env):
    engine, mid = env["engine"], env["mid"]
    old = engine.workers[mid]
    old.stop()
    old.join(5)
    assert not old.is_alive()
    engine._revive_workers()
    assert engine.workers[mid] is not old and engine.workers[mid].is_alive()


# -- agendamento com nova tentativa ------------------------------------------------------------


class FakeReq:
    def __init__(self, eq_id, ok=None, msg="", age_s=60):
        self.equipment_id = eq_id
        self.ok = bool(ok)
        self.message = msg
        self.done = threading.Event()
        self.executed_at = datetime.now() - timedelta(seconds=age_s)
        if ok is not None:
            self.done.set()


class DummyRepo:
    def get_value(self, k):
        return None

    def set_value(self, k, v):
        pass

    def list_pending_actions(self):
        return []

    def add_pending_actions(self, rows):
        pass


def test_failed_scheduled_command_is_retried_until_it_works():
    sent, events = [], []

    def submit(ids, action, source, origin):
        sent.append((list(ids), action, origin))
        return [FakeReq(i, ok=True) for i in ids]

    sr = ScheduleRunner(DummyRepo(), submit, lambda lvl, kind, msg: events.append((lvl, msg)))
    sr.equipment = [Equipment(id=1, name="Forno"), Equipment(id=2, name="Esteira"), Equipment(id=3, name="Prensa")]
    now = datetime.now()
    sr._track([FakeReq(1, False, "O slave 1 não respondeu ao comando."),
               FakeReq(2, True, "Desligado"),
               FakeReq(3, False, "Este equipamento está marcado como 'não permitir ligar/desligar'.")],
              "off", "schedule", "Agendamento 'Almoço'", now + timedelta(minutes=10))
    sr.retry_failed(now)
    assert sent == [([1], "off", "Agendamento 'Almoço' (tentativa 2)")]      # só o que adianta repetir
    assert any("Prensa" in m and "não foi possível" in m for _, m in events)
    sr.retry_failed(now + timedelta(seconds=1))
    assert not sr._inflight                                                  # o retry deu certo: acabou


def test_retry_waits_between_attempts_and_gives_up_after_the_tolerance():
    sent, events = [], []

    def submit(ids, action, source, origin):
        sent.append(list(ids))
        return [FakeReq(i, False, "O slave não respondeu.", age_s=0) for i in ids]

    sr = ScheduleRunner(DummyRepo(), submit, lambda lvl, kind, msg: events.append(msg))
    now = datetime.now()
    sr._track([FakeReq(7, False, "Sem comunicação com o master.", age_s=5)], "off", "schedule", "Ag", now + timedelta(minutes=10))
    sr.retry_failed(now)
    assert sent == []                                       # falhou há 5 s: espera os 30 s
    sr.retry_failed(now + timedelta(seconds=30))
    assert sent == [[7]]
    sr.retry_failed(now + timedelta(minutes=11))            # passou da tolerância: desiste e avisa
    assert not sr._inflight and any("não foi possível" in m for m in events)


def test_duplicate_command_is_not_retried_nor_reported():
    sr = ScheduleRunner(DummyRepo(), lambda *a: [], lambda *a: pytest.fail("não deveria avisar"))
    sr._track([FakeReq(1, False, "Já existe um comando igual aguardando na fila.")], "off", "schedule", "Ag",
              datetime.now() + timedelta(minutes=10))
    sr.retry_failed(datetime.now())
    assert not sr._inflight


def test_scheduled_off_survives_a_communication_glitch(env):
    """Ponta a ponta: o módulo não responde na hora do agendamento, volta 1 s depois → desliga mesmo assim."""
    engine, sim, eq = env["engine"], env["sim"], env["eq"]
    assert wait_for(lambda: engine.snapshot()["equipment"][eq]["state"] == "on")
    engine.scheduler.retry_after_s = 1.0
    sim.set_silent(1, True)
    reqs = engine._submit_group([eq], "off", "schedule", "Agendamento 'Teste'")
    engine.scheduler._track(reqs, "off", "schedule", "Agendamento 'Teste'", datetime.now() + timedelta(minutes=5))
    assert reqs[0].done.wait(10) and not reqs[0].ok
    sim.set_silent(1, False)
    assert wait_for(lambda: (engine.scheduler.retry_failed(), not sim.slaves[1].relay_on)[1], 30)


# -- comando do relé -------------------------------------------------------------------------


def test_relay_state_rules_when_saving_a_command():
    base = default_wyes_profile()                                        # estado no coil 0 (padrão)
    p = with_relay_command(base, 5, 3, on_value=0, off_value=1)          # coil com polaridade invertida
    assert not p.points["relay_state"].enabled                           # nunca mostra o estado ao contrário
    base.points["relay_state"] = Point(fc=2, address=10, type="bool")    # retorno real já mapeado
    p = with_relay_command(base, 6, 1, 1, 0, (0, 1))
    assert (p.points["relay_state"].fc, p.points["relay_state"].address) == (2, 10)
    p = with_relay_command(default_wyes_profile(), 16, 40, 1, 0)
    assert p.relay.fc == 16 and not p.validate() and p.points["relay_state"].address == 40


def test_function_16_command_reaches_the_module():
    from predicteye.device.reader import write_relay
    from predicteye.modbus.client import ModbusClient

    prof = default_wyes_profile()
    prof.relay = RelayWrite(fc=16, address=1, on_value=1, off_value=0)
    prof.verify_after_write = False
    sim_prof = default_wyes_profile()
    sim_prof.relay = RelayWrite(fc=6, address=1, on_value=1, off_value=0)
    sim = WyesSimulator({1: 900}, profile=sim_prof, seed=72).start()
    try:
        with ModbusClient("127.0.0.1", sim.port) as c:
            write_relay(c, prof, 1, False)
        assert wait_for(lambda: not sim.slaves[1].relay_on, 3)
    finally:
        sim.stop()


# -- escuta do sistema antigo ------------------------------------------------------------------


def _ip_tcp(src, sport, dst, dport, payload):
    import socket

    tcp = struct.pack(">HHIIBBHHH", sport, dport, 1, 1, 5 << 4, 0x18, 8192, 0, 0) + payload
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp), 1, 0, 64, 6, 0, socket.inet_aton(src),
                     socket.inet_aton(dst))
    return ip + tcp


def test_odd_packets_never_crash_the_decoder():
    dec = L.Decoder([502])
    odd = [
        _ip_tcp("10.0.0.2", 502, "10.0.0.1", 5000, struct.pack(">HHHB", 1, 0, 2, 1) + b"\x03"),  # MBAP curto
        b"\x45\x00\x00\x28" + b"\x00" * 5 + b"\x06" + b"\x00" * 10,          # IP sem TCP inteiro
        b"\x4f" + b"\x00" * 30,                                               # cabeçalho IP absurdo
        _ip_tcp("10.0.0.1", 5000, "10.0.0.2", 502, b"\x01"),                  # 1 byte
    ]
    for pkt in odd:
        dec.feed(pkt)   # não pode levantar exceção


def test_modbus_tcp_responses_out_of_order_are_matched_by_transaction():
    dec = L.Decoder([502])
    cli, mod = ("10.0.0.1", 5000), ("10.0.0.2", 502)
    req = lambda tid, addr, n: _ip_tcp(*cli, *mod, struct.pack(">HHHBBHH", tid, 0, 6, 1, 3, addr, n))  # noqa: E731
    resp = lambda tid, vals: _ip_tcp(*mod, *cli, struct.pack(">HHHBBB", tid, 0, 3 + 2 * len(vals), 1, 3, 2 * len(vals))  # noqa: E731
                                     + struct.pack(f">{len(vals)}H", *vals))
    dec.feed(req(1, 0, 4))
    dec.feed(req(2, 100, 2))
    [r2] = dec.feed(resp(2, [7, 8]))
    [r1] = dec.feed(resp(1, [1, 2, 3, 4]))
    assert (r2["addr"], r2["values"]) == (100, [7, 8]) and (r1["addr"], r1["values"]) == (0, [1, 2, 3, 4])


def _w(t, addr, value, fc=6, values=None):
    return {"kind": "write", "t": t, "module": "m:502", "unit": 1, "fc": fc, "addr": addr, "value": value,
            "values": values}


def test_periodic_heartbeat_writes_are_not_taken_as_the_command():
    events = [_w(i, 100, i) for i in range(0, 20)]                     # contador de vida a cada 1 s
    events += [_w(5.0, 0, 1), _w(5.1, 1, 0), _w(15.0, 0, 1), _w(15.1, 1, 1)]
    lc = L.learn_command(events, (0, 10), (10, 20))
    assert (lc.address, lc.off_value, lc.on_value, lc.unlock) == (1, 0, 1, (0, 1))


def test_multi_register_write_keeps_function_16():
    events = [_w(5, 40, None, fc=16, values=[0]), _w(15, 40, None, fc=16, values=[1])]
    lc = L.learn_command(events, (0, 10), (10, 20))
    assert (lc.fc, lc.address, lc.off_value, lc.on_value, lc.confident) == (16, 40, 0, 1, True)
    events = [_w(5, 40, None, fc=16, values=[0, 9]), _w(15, 40, None, fc=16, values=[1, 9])]
    lc = L.learn_command(events, (0, 10), (10, 20))
    assert lc.fc == 16 and not lc.confident and "registradores juntos" in lc.explanation


def test_read_events_keeps_partial_lines_and_bad_bytes_for_later(tmp_path):
    f = tmp_path / "escuta_x.jsonl"
    f.write_bytes(b'{"kind": "stat", "packets": 1}\n{"kind": "wri')
    evs, off = L.read_events(f, 0)
    assert [e["kind"] for e in evs] == ["stat"]
    with open(f, "ab") as fh:
        fh.write(b'te", "msg": "\xc3"}\n')                                  # termina a linha (byte UTF-8 cortado)
    evs, off2 = L.read_events(f, off)
    assert [e["kind"] for e in evs] == ["write"] and off2 > off


def test_repeated_reads_are_throttled_in_the_capture_file(tmp_path):
    class Src:
        def __init__(self, pkts):
            self.pkts = pkts

        def recv(self, n):
            if not self.pkts:
                raise BlockingIOError
            return self.pkts.pop(0)

        def close(self):
            pass

    cli, mod = ("10.0.0.1", 5000), ("10.0.0.2", 502)
    pkts = []
    for i in range(200):                                                   # 200 leituras iguais
        pkts.append(_ip_tcp(*cli, *mod, struct.pack(">HHHBBHH", i, 0, 6, 1, 3, 0, 1)))
        pkts.append(_ip_tcp(*mod, *cli, struct.pack(">HHHBBBH", i, 0, 5, 1, 3, 2, 42)))
    out, stop = tmp_path / "escuta_t.jsonl", tmp_path / "stop"
    threading.Timer(0.8, stop.touch).start()
    L.run_capture(out, stop, [502], 30, sources=[Src(pkts)])
    evs, _ = L.read_events(out)
    assert len([e for e in evs if e["kind"] == "read"]) == 1
    assert evs[-1]["modbus"] == 200


def test_unusable_network_adapter_is_skipped(monkeypatch):
    import socket

    class FakeSock:
        def __init__(self, *a):
            self.closed = False

        def bind(self, addr):
            if addr[0] == "10.9.9.9":
                raise OSError(10022, "VPN não suporta")

        def setsockopt(self, *a):
            pass

        def ioctl(self, *a):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr(socket, "socket", FakeSock)
    socks, problems = L.open_sniffers(["10.9.9.9", "192.168.20.10"])
    assert len(socks) == 1 and problems and "10.9.9.9" in problems[0]


# -- banco de dados ------------------------------------------------------------------------------


def test_every_sql_server_connection_gets_a_query_timeout():
    class Conn:
        timeout = 0

    c = Conn()
    set_query_timeout(c)
    assert c.timeout == QUERY_TIMEOUT_S > 0
    from sqlalchemy import event

    from predicteye.db.database import installed_sql_drivers

    if not installed_sql_drivers():
        pytest.skip("sem driver ODBC do SQL Server neste PC")
    eng = make_engine(DbConfig(backend="mssql", server="127.0.0.1,1", database="x"))
    assert event.contains(eng, "connect", set_query_timeout)
    assert eng.pool.timeout() == 20


def test_get_commands_in_one_query(tmp_path):
    db = make_engine(DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "c.db")))
    ensure_schema(db)
    repo = Repository(db)
    ids = [repo.insert_command(i, "off", "remote", "x", "t") for i in (1, 2, 3)]
    rows = repo.get_commands(ids + [999])
    assert set(rows) == set(ids) and all(r["status"] == "pending" for r in rows.values())
    db.dispose()


def test_old_reports_are_cleaned(tmp_path, monkeypatch):
    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados"))
    from predicteye import logsetup, paths

    paths.reset_cache()
    logs = paths.logs_dir()
    old = logs / "escuta_antigo.jsonl"
    new = logs / "descoberta_novo.txt"
    keep = logs / "app.log"
    for f in (old, new, keep):
        f.write_text("x")
    past = time.time() - 90 * 86400
    os.utime(old, (past, past))
    os.utime(keep, (past, past))
    assert logsetup.cleanup_old_reports(60) == 1
    assert not old.exists() and new.exists() and keep.exists()
    paths.reset_cache()


# -- tela ---------------------------------------------------------------------------------------


def test_long_jobs_use_their_own_thread_and_the_pool_has_a_minimum():
    import sys

    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from predicteye.ui.tasks import run_bg

    pool = QThreadPool.globalInstance()
    names, res = [], []

    def job():
        names.append(threading.current_thread().name)
        return 1

    run_bg(job, on_ok=res.append, long=True)
    end = time.time() + 5
    while not res and time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    assert res == [1] and names[0].startswith("tarefa-longa")
    assert pool.maxThreadCount() >= 8
