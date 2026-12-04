"""Procurar módulos na rede (o "Search" do ezTCP Manager dentro do app)."""

import os
import socket
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from predicteye.config import DbConfig, LocalConfig
from predicteye.db.database import ensure_schema, make_engine
from predicteye.db.repo import Repository
from predicteye.device import netscan
from predicteye.device.simulator import WyesSimulator
from predicteye.model import Master, Settings


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_parse_range_formats_and_errors():
    assert netscan.parse_range("192.168.20.1-3") == ["192.168.20.1", "192.168.20.2", "192.168.20.3"]
    assert len(netscan.parse_range("192.168.20.0/24")) == 254
    assert netscan.parse_range("10.0.0.5-10.0.0.6, 10.0.0.9") == ["10.0.0.5", "10.0.0.6", "10.0.0.9"]
    for bad in ("", "192.168.20.300", "192.168.20.9-2", "abc"):
        with pytest.raises(ValueError):
            netscan.parse_range(bad)
    with pytest.raises(ValueError, match="grande demais"):
        netscan.parse_range("10.0.0.0/16")
    assert netscan.default_range().endswith(".1-254")


@pytest.fixture()
def sims():
    tcp = WyesSimulator({1: 900, 2: 500, 3: 300}, seed=51).start()
    rtu = WyesSimulator({1: 1200}, framing="rtu", seed=52).start()
    yield tcp, rtu
    tcp.stop()
    rtu.stop()


def test_scan_finds_modules_protocol_and_slaves(sims):
    tcp, rtu = sims
    closed = free_port()
    t0 = time.time()
    found = netscan.scan_network(["127.0.0.1"], ports=[tcp.port, rtu.port, closed], max_slave=4, timeout=0.3)
    by_port = {m.port: m for m in found}
    assert set(by_port) == {tcp.port, rtu.port}                # a porta fechada não aparece
    assert by_port[tcp.port].framing == "tcp" and by_port[tcp.port].units == [1, 2, 3]
    assert by_port[rtu.port].framing == "rtu" and by_port[rtu.port].units == [1]
    assert time.time() - t0 < 20


def test_scan_skips_masters_already_registered(sims):
    tcp, rtu = sims
    found = netscan.scan_network(["127.0.0.1"], ports=[tcp.port, rtu.port], count_slaves=False,
                                 skip={f"127.0.0.1:{tcp.port}"}, timeout=0.3)
    by_port = {m.port: m for m in found}
    assert by_port[tcp.port].note == "já cadastrado" and by_port[tcp.port].framing is None
    assert by_port[rtu.port].framing == "rtu" and by_port[rtu.port].units == []


def test_open_port_that_is_not_modbus_is_reported():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    try:
        [m] = netscan.scan_network(["127.0.0.1"], ports=[port], count_slaves=False, timeout=0.3)
        assert m.framing is None and "não respondeu Modbus" in m.note
    finally:
        srv.close()


# -- tela ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def app():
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


def test_dialog_registers_lines_masters_and_equipment(app, sims, tmp_path, monkeypatch):
    tcp, rtu = sims
    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados"))
    cfg = LocalConfig(db=DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "n.db")), configured=True,
                      close_to_tray=False)
    db = make_engine(cfg.db)
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings())
    pid = repo.list_profiles()[0][0]
    repo.save_master(Master(name="Já existia", host="127.0.0.1", port=rtu.port, profile_id=pid))
    from predicteye.ui.context import AppContext
    from predicteye.ui.netscan_dialog import NetworkScanDialog

    ctx = AppContext(cfg, db, None)
    ctx.reload_topology()
    assert pump(app, lambda: bool(ctx.topo.masters) and bool(ctx.topo.profiles), 10)
    dlg = NetworkScanDialog(None, ctx, hosts_text="127.0.0.1", ports=[tcp.port, rtu.port], timeout=0.3)
    dlg.count.setChecked(True)
    dlg._start()
    assert pump(app, lambda: dlg.save_btn.isEnabled(), 30), dlg.status.text()
    assert dlg.table.rowCount() == 2
    assert "1 módulo(s) novo(s)" in dlg.status.text() and "1 já cadastrado" in dlg.status.text()
    dlg.pattern.setText("SMD-{final}")
    dlg._save()
    assert pump(app, lambda: dlg.created == 1, 10), dlg.error.text()
    masters = {m.name: m for m in repo.list_masters()}
    smd = masters["SMD-1"]                                     # 127.0.0.1 → final "1"
    assert smd.port == tcp.port and smd.protocol == "tcp"
    lines = {ln.name: ln.id for ln in repo.list_lines()}
    assert "SMD-1" in lines
    eqs = [e for e in repo.list_equipment() if e.master_id == smd.id]
    assert sorted(e.slave_no for e in eqs) == [1, 2, 3] and all(e.line_id == lines["SMD-1"] for e in eqs)
    ctx.snap_timer.stop()
    ctx.topo_timer.stop()
    db.dispose()
