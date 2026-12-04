"""Aprender com o sistema antigo: decodificação da escuta e dedução do comando."""

import json
import socket
import struct
import threading
import time

import pytest

from predicteye.device import learn as L
from predicteye.modbus.client import crc16

OLD = ("192.168.20.10", 51000)        # PC do sistema antigo (cliente)
MOD = ("192.168.20.214", 502)          # módulo


def ip_tcp(src, sport, dst, dport, payload: bytes) -> bytes:
    tcp = struct.pack(">HHIIBBHHH", sport, dport, 1, 1, 5 << 4, 0x18, 8192, 0, 0) + payload
    total = 20 + len(tcp)
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, total, 1, 0, 64, 6, 0, socket.inet_aton(src), socket.inet_aton(dst))
    return ip + tcp


def rtu(unit, pdu: bytes) -> bytes:
    body = bytes([unit]) + pdu
    return body + struct.pack("<H", crc16(body))


def mbap(unit, pdu: bytes, tid=1) -> bytes:
    return struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu


def req(payload):
    return ip_tcp(OLD[0], OLD[1], MOD[0], MOD[1], payload)


def resp(payload):
    return ip_tcp(MOD[0], MOD[1], OLD[0], OLD[1], payload)


def w6(addr, value):
    return struct.pack(">BHH", 6, addr, value)


def test_decode_rtu_writes_and_paired_reads():
    dec = L.Decoder([502])
    ev = dec.feed(req(rtu(1, w6(0, 1)) + rtu(1, w6(1, 0))), t=10.0)      # dois quadros no mesmo pacote
    assert [(e["kind"], e["addr"], e["value"], e["framing"]) for e in ev] == [
        ("write", 0, 1, "rtu"), ("write", 1, 0, "rtu")]
    assert ev[0]["module"] == "192.168.20.214:502" and ev[0]["unit"] == 1
    assert dec.feed(req(rtu(3, struct.pack(">BHH", 4, 6, 4))), t=11.0) == []   # pedido de leitura: guarda
    [r] = dec.feed(resp(rtu(3, bytes([4, 8]) + struct.pack(">4H", 355, 0, 1, 1))), t=11.1)
    assert (r["kind"], r["unit"], r["fc"], r["addr"], r["values"]) == ("read", 3, 4, 6, [355, 0, 1, 1])
    [a] = dec.feed(resp(rtu(1, w6(1, 0))), t=11.2)                         # eco da escrita
    assert a["kind"] == "write_ack" and a["addr"] == 1


def test_decode_modbus_tcp_and_coils_and_multi_write():
    dec = L.Decoder([502])
    ev = dec.feed(req(mbap(5, struct.pack(">BHH", 5, 7, 0x0000))), t=1.0)
    assert (ev[0]["fc"], ev[0]["addr"], ev[0]["value"], ev[0]["framing"]) == (5, 7, 0, "tcp")
    ev = dec.feed(req(mbap(5, struct.pack(">BHHB2H", 16, 40, 2, 4, 1, 0))), t=2.0)
    assert ev[0]["fc"] == 16 and ev[0]["values"] == [1, 0]


def test_garbage_and_other_ports_are_ignored():
    dec = L.Decoder([502])
    assert dec.feed(ip_tcp(OLD[0], OLD[1], MOD[0], 80, b"GET / HTTP/1.1\r\n\r\n")) == []
    bad = bytearray(rtu(1, w6(1, 0)))
    bad[-1] ^= 0xFF                                                          # CRC errado
    assert dec.feed(req(bytes(bad))) == []
    assert dec.feed(b"\x60" + b"\x00" * 39) == []                           # IPv6: fora
    assert dec.feed(b"") == []


def _ev(t, addr, value, fc=6, unit=1, module="192.168.20.214:502"):
    return {"kind": "write", "t": t, "module": module, "unit": unit, "fc": fc, "addr": addr, "value": value}


def test_learn_unlock_plus_run_stop():
    events = [_ev(5.0, 0, 1), _ev(5.1, 1, 0),           # desligar: destrava e STOP
              _ev(15.0, 0, 1), _ev(15.1, 1, 1)]         # ligar: destrava e RUN
    lc = L.learn_command(events, (0, 10), (10, 20))
    assert (lc.fc, lc.address, lc.off_value, lc.on_value, lc.unlock, lc.confident) == (6, 1, 0, 1, (0, 1), True)
    assert "gravar 1 no endereço 0 (destravar)" in lc.explanation and "slave 1" in lc.explanation


def test_learn_coil_command_and_only_off():
    lc = L.learn_command([_ev(1, 3, 0, fc=5, unit=7), _ev(12, 3, 1, fc=5, unit=7)], (0, 10), (10, 20))
    assert (lc.fc, lc.address, lc.off_value, lc.on_value, lc.unit, lc.unlock) == (5, 3, 0, 1, 7, None)
    only_off = L.learn_command([_ev(1, 0, 1), _ev(1.1, 1, 0)], (0, 10), None)
    assert (only_off.address, only_off.off_value, only_off.on_value, only_off.unlock) == (1, 0, 1, (0, 1))
    assert not only_off.confident and "confira" in only_off.explanation


def test_learn_ignores_other_equipment_and_nothing_seen():
    events = [_ev(2, 1, 0, unit=4), _ev(2.1, 1, 0, unit=4), _ev(3, 9, 5, unit=8),   # o slave 4 foi o comandado
              _ev(12, 1, 1, unit=4)]
    lc = L.learn_command(events, (0, 10), (10, 20))
    assert (lc.unit, lc.address, lc.off_value, lc.on_value) == (4, 1, 0, 1)
    assert L.learn_command([], (0, 10), (10, 20)) is None
    acks = [dict(_ev(2, 1, 0), kind="write_ack"), dict(_ev(12, 1, 1), kind="write_ack")]
    assert L.learn_command(acks, (0, 10), (10, 20)).address == 1     # só os ecos do módulo bastam


def test_reads_summary():
    events = [{"kind": "read", "t": i, "module": "m:502", "unit": u, "fc": 4, "addr": 0, "count": 10,
               "values": list(range(10))} for i, u in enumerate([1, 2, 3, 1, 2, 3])]
    [line] = L.summarize_reads(events)
    assert "função 04, endereços 0–9, slaves 1–3 (6×)" in line


class FakeSock:
    def __init__(self, packets):
        self.packets = list(packets)
        self.exhausted = False

    def recv(self, n):
        if not self.packets:
            self.exhausted = True
            raise BlockingIOError
        return self.packets.pop(0)

    def close(self):
        pass


def test_capture_loop_writes_events_and_honors_stop_file(tmp_path):
    out = tmp_path / "escuta_teste.jsonl"
    stop = tmp_path / "parar.flag"
    sock = FakeSock([req(rtu(1, w6(0, 1))), req(rtu(1, w6(1, 0))), b"\x45" + b"\x00" * 10])
    threading.Timer(0.6, stop.touch).start()
    t0 = time.time()
    assert L.run_capture(out, stop, [502], 30, sources=[sock]) == 0
    assert time.time() - t0 < 5
    events, n = L.read_events(out)
    kinds = [e["kind"] for e in events]
    assert kinds[0] == "started" and kinds[-1] == "stopped"
    writes = [e for e in events if e["kind"] == "write"]
    assert [(w["addr"], w["value"]) for w in writes] == [(0, 1), (1, 0)]
    assert events[-1]["packets"] == 3 and events[-1]["modbus"] == 2


def test_capture_without_admin_explains_it(tmp_path):
    """Sem administrador, o Windows recusa a escuta: a mensagem tem de dizer o que fazer."""
    from predicteye.winutil import is_admin

    if is_admin():
        pytest.skip("rodando como administrador")
    out = tmp_path / "escuta_x.jsonl"
    code = L.run_capture(out, tmp_path / "stop", [502], 10)
    events, _ = L.read_events(out)
    assert code in (5, 6, 7)
    assert events[0]["kind"] == "error" and ("administrador" in events[0]["msg"] or "escutar" in events[0]["msg"])


def test_cli_only_writes_the_capture_file(tmp_path):
    assert L.capture_cli([str(tmp_path / "qualquer.txt"), "x", "502", "10"]) == 2
    assert L.capture_cli(["x"]) == 2



# -- tela -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def app():
    import sys

    from PySide6.QtWidgets import QApplication

    a = QApplication.instance() or QApplication(sys.argv)
    from predicteye.ui import theme

    theme.apply_light_theme(a)
    yield a


def pump(app, cond=None, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond is not None and cond():
            return True
        time.sleep(0.02)
    return cond is None


def test_learn_dialog_end_to_end_with_simulated_old_system(app, tmp_path, monkeypatch):
    """Sem administrador aqui: um "lançador" falso grava o que a escuta veria."""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados"))
    from predicteye import paths

    paths.reset_cache()
    from predicteye.config import DbConfig, LocalConfig
    from predicteye.db.database import ensure_schema, make_engine
    from predicteye.db.repo import Repository
    from predicteye.device.simulator import WyesSimulator
    from predicteye.engine.engine import CollectorEngine
    from predicteye.model import Master, Settings
    from predicteye.ui.context import AppContext
    from predicteye.ui.learn_dialog import LearnDialog

    cfg = LocalConfig(db=DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "l.db")), configured=True,
                      close_to_tray=False)
    db = make_engine(cfg.db)
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings(poll_interval_s=1, offline_after_failures=2))
    sim = WyesSimulator({1: 900}, seed=61).start()
    pid = repo.list_profiles()[0][0]
    mid = repo.save_master(Master(name="SMD-14", host="127.0.0.1", port=sim.port, profile_id=pid, timeout_ms=300))
    engine = CollectorEngine(db, mode="app")
    assert engine.start()[0]
    ctx = AppContext(cfg, db, engine)
    ctx.start()
    assert pump(app, lambda: ctx.topo.master(mid) is not None, 10)
    module = f"127.0.0.1:{sim.port}"
    state = {}

    def fake_launcher(out, stop, ports, seconds):
        state["ports"] = ports
        with open(out, "a", encoding="utf-8") as f:
            f.write(json.dumps({"kind": "started", "t": time.time(), "interfaces": 1}) + "\n")
        while not stop.exists():
            with open(out, "a", encoding="utf-8") as f:
                f.write(json.dumps({"kind": "stat", "t": time.time(), "packets": 50, "modbus": 4}) + "\n")
            time.sleep(0.2)
        return 0

    def old_system_writes(out, pairs):
        with open(out, "a", encoding="utf-8") as f:
            for addr, value in pairs:
                f.write(json.dumps({"kind": "write", "t": time.time(), "module": module, "unit": 1, "fc": 6,
                                    "addr": addr, "value": value, "framing": "rtu"}) + "\n")

    dlg = LearnDialog(None, ctx, launcher=fake_launcher)
    dlg._start()
    assert pump(app, lambda: engine.workers[mid].paused, 5)                 # coleta pausada
    assert sim.port in state.get("ports", []) or pump(app, lambda: sim.port in state.get("ports", []), 3)
    old_system_writes(dlg.out, [(0, 1), (1, 0)])                            # o sistema antigo DESLIGA
    assert pump(app, lambda: dlg.live.count() == 2, 5)
    dlg._mark_off()
    time.sleep(0.5)
    old_system_writes(dlg.out, [(0, 1), (1, 1)])                            # e LIGA
    assert pump(app, lambda: dlg.live.count() == 4, 5)
    dlg._mark_on()
    assert pump(app, lambda: dlg.stack.currentIndex() == 2, 10)
    assert not engine.workers[mid].paused                                    # coleta retomada
    lc = dlg.learned
    assert (lc.fc, lc.address, lc.off_value, lc.on_value, lc.unlock) == (6, 1, 0, 1, (0, 1))
    assert "destravar" in dlg.res_text.text() and dlg.save_btn.isEnabled()
    dlg._save()
    assert pump(app, lambda: dlg.saved, 10), dlg.res_error.text()
    prof = repo.get_profile(pid)
    assert (prof.relay.fc, prof.relay.address, prof.relay.unlock_enabled) == (6, 1, True)
    ctx.snap_timer.stop()
    ctx.topo_timer.stop()
    engine.stop()
    sim.stop()
    db.dispose()
    paths.reset_cache()


def test_learn_dialog_reports_capture_error(app, tmp_path, monkeypatch):
    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados2"))
    from predicteye import paths

    paths.reset_cache()
    from predicteye.config import DbConfig, LocalConfig
    from predicteye.db.database import ensure_schema, make_engine
    from predicteye.ui.context import AppContext
    from predicteye.ui.learn_dialog import LearnDialog
    from predicteye.winutil import ElevationCancelled

    cfg = LocalConfig(db=DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "e.db")), configured=True)
    db = make_engine(cfg.db)
    ensure_schema(db)
    ctx = AppContext(cfg, db, None)

    def refused(*a):
        raise ElevationCancelled("A permissão de administrador foi recusada.")

    dlg = LearnDialog(None, ctx, launcher=refused)
    dlg._start()
    assert pump(app, lambda: dlg.stack.currentIndex() == 0 and not dlg.prep_error.isHidden(), 5)
    assert "administrador" in dlg.prep_error.label.text()
    dlg.close()
    db.dispose()
    paths.reset_cache()


def test_learn_dialog_blocks_when_collection_runs_elsewhere_and_detects_timeout(app, tmp_path, monkeypatch):
    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados3"))
    from predicteye import paths

    paths.reset_cache()
    from predicteye.config import DbConfig, LocalConfig
    from predicteye.db.database import ensure_schema, make_engine
    from predicteye.db.repo import Repository
    from predicteye.device.simulator import WyesSimulator
    from predicteye.engine.engine import CollectorEngine
    from predicteye.model import Master, Settings
    from predicteye.ui.context import AppContext
    from predicteye.ui.learn_dialog import LearnDialog

    cfg = LocalConfig(db=DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "t.db")), configured=True)
    db = make_engine(cfg.db)
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings())
    # 1) coleta "como serviço": viva, mas fora desta janela → não dá para pausar → começo bloqueado
    remote = AppContext(cfg, db, None)
    remote.snapshot = {"engine": {"alive": True}}
    dlg = LearnDialog(None, remote, launcher=lambda *a: 0)
    assert not dlg.start_btn.isEnabled() and not dlg.remote_warn.isHidden()
    dlg.close()
    # 2) a escuta acaba sozinha (tempo máximo) sem a pessoa terminar → avisa e devolve a coleta
    sim = WyesSimulator({1: 500}, seed=63).start()
    pid = repo.list_profiles()[0][0]
    mid = repo.save_master(Master(name="M", host="127.0.0.1", port=sim.port, profile_id=pid, timeout_ms=300))
    engine = CollectorEngine(db, mode="app")
    assert engine.start()[0]
    ctx = AppContext(cfg, db, engine)
    ctx.reload_topology()
    assert pump(app, lambda: ctx.topo.master(mid) is not None, 10)
    dlg = LearnDialog(None, ctx, launcher=lambda *a: (time.sleep(0.5), 0)[1])
    dlg._start()
    assert pump(app, lambda: engine.workers[mid].paused, 5)
    assert pump(app, lambda: dlg.stack.currentIndex() == 0 and not dlg.prep_error.isHidden(), 10)
    assert "terminou sozinha" in dlg.prep_error.label.text()
    assert pump(app, lambda: not engine.workers[mid].paused, 5)
    dlg.close()
    ctx.snap_timer.stop()
    ctx.topo_timer.stop()
    engine.stop()
    sim.stop()
    db.dispose()
    paths.reset_cache()
