"""Liga/desliga em módulo com trava de escrita (write lock) e sem coils — o caso das linhas de módulo único."""

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from predicteye.config import DbConfig, LocalConfig
from predicteye.db.database import ensure_schema, make_engine
from predicteye.db.repo import Repository
from predicteye.device.profile import Point, Profile, RelayWrite, default_wyes_profile
from predicteye.device.reader import read_slave, write_relay
from predicteye.device.simulator import WyesSimulator
from predicteye.engine.engine import CollectorEngine
from predicteye.model import Equipment, Line, Master, Settings
from predicteye.modbus.client import ModbusClient


def wait_for(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def locked_module_map() -> Profile:
    """O módulo "real" do teste: RUN/STOP no registrador 1, trava de escrita no 0, temperatura FC04 6."""
    return Profile(
        name="módulo com trava",
        points={"temperature": Point(fc=4, address=6, type="int16", scale=0.1),
                "current": Point(fc=3, address=20, scale=0.01)},
        relay=RelayWrite(fc=6, address=1, on_value=1, off_value=0))


def locked_sim(**kw) -> WyesSimulator:
    sim = WyesSimulator({1: 1500}, profile=locked_module_map(), seed=41, **kw)
    sim.write_lock = True                      # sem destravar, o comando é aceito (ACK) e ignorado
    sim.lock_address, sim.lock_open_value = 0, 1
    sim.server.unsupported_functions = {1, 2, 5}   # sem coils
    return sim.start()


def test_without_unlock_the_command_is_acked_but_ignored_and_with_unlock_it_works():
    sim = locked_sim()
    try:
        cmd = locked_module_map()
        cmd.verify_after_write = False
        with ModbusClient("127.0.0.1", sim.port) as c:
            write_relay(c, cmd, 1, False)              # o módulo responde OK…
        time.sleep(0.8)
        assert sim.slaves[1].relay_on                  # …mas não desliga (o que aconteceu na fábrica)
        cmd.relay.unlock_enabled = True
        cmd.relay.unlock_address, cmd.relay.unlock_value = 0, 1
        with ModbusClient("127.0.0.1", sim.port) as c:
            write_relay(c, cmd, 1, False)
        assert wait_for(lambda: not sim.slaves[1].relay_on)
        with ModbusClient("127.0.0.1", sim.port) as c:
            write_relay(c, cmd, 1, True)
        assert wait_for(lambda: sim.slaves[1].relay_on)
    finally:
        sim.stop()


def test_module_without_coils_does_not_fail_the_command_or_the_readings():
    """Antes: o "estado do relé" na função 01 (que o módulo não tem) fazia o comando parecer falho e
    derrubava todas as leituras do ciclo — inclusive a temperatura."""
    sim = locked_sim()
    try:
        app = default_wyes_profile()
        app.points = {"temperature": Point(fc=4, address=6, type="int16", scale=0.1),
                      "relay_state": Point(fc=1, address=0, type="bool")}
        app.relay = RelayWrite(fc=6, address=1, on_value=1, off_value=0, unlock_enabled=True,
                               unlock_address=0, unlock_value=1)
        with ModbusClient("127.0.0.1", sim.port) as c:
            sample = read_slave(c, app, 1)
            assert 20 < sample["temp_c"] < 80                       # a temperatura chega mesmo assim
            assert sample["_unreadable"] == ["relay_state"]
            assert write_relay(c, app, 1, False) is None           # aceito, só sem confirmação pela leitura
        assert wait_for(lambda: not sim.slaves[1].relay_on)
    finally:
        sim.stop()


def test_unlock_validation():
    p = locked_module_map()
    p.relay.unlock_enabled = True
    p.relay.unlock_address = 1          # o mesmo endereço do comando
    assert any("destravar" in e.lower() for e in p.validate())
    p.relay.unlock_address = 0
    assert not p.validate()


# -- teste guiado na tela (Diagnóstico → passo 5) -------------------------------------------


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


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados"))
    cfg = LocalConfig(db=DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "g.db")), configured=True,
                      close_to_tray=False)
    db = make_engine(cfg.db)
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings(poll_interval_s=1, store_interval_s=10, offline_after_failures=2, group_delay_ms=0))
    sim = locked_sim()
    pid, prof = repo.list_profiles()[0]
    prof.points["temperature"] = Point(fc=4, address=6, type="int16", scale=0.1)
    repo.save_profile(pid, prof)                         # relé ainda no padrão (coil 0): não funciona
    line = repo.save_line(Line(name="Linha 14"))
    mid = repo.save_master(Master(name="SMD-14", host="127.0.0.1", port=sim.port, protocol="tcp",
                                  profile_id=pid, timeout_ms=400))
    eq = repo.save_equipment(Equipment(name="Loader 14", line_id=line, master_id=mid, slave_no=1))
    engine = CollectorEngine(db, mode="app")
    assert engine.start()[0]
    from predicteye.ui.context import AppContext

    ctx = AppContext(cfg, db, engine)
    ctx.start()
    yield dict(ctx=ctx, repo=repo, sim=sim, engine=engine, mid=mid, pid=pid, eq=eq)
    ctx.snap_timer.stop()
    ctx.topo_timer.stop()
    engine.stop()
    sim.stop()
    db.dispose()


def test_guided_test_undo_then_save_and_engine_uses_the_command(app, world, monkeypatch):
    import predicteye.ui.pages.diagnostics as dg

    monkeypatch.setattr(dg, "confirm", lambda *a, **k: True)
    w = world
    ctx, sim = w["ctx"], w["sim"]
    assert pump(app, lambda: ctx.topo.master(w["mid"]) is not None, 10)
    page = dg.DiagnosticsPage(ctx)
    page._fill_masters()
    page.select_master(w["mid"])
    # 1) com o comando padrão (coil): o módulo recusa a função 05
    page._write(False)
    assert pump(app, lambda: page.out4.text().startswith("✖"), 10)
    assert "recusou" in page.out4.text()
    # 2) modelo "trava + RUN/STOP", DESLIGAR → o app guarda os valores e pergunta
    page._preset_lock_runstop()
    page._write(False)
    assert pump(app, lambda: not page.ask.isHidden(), 10), page.out4.text()
    assert "Antes: end. 0 = 0, end. 1 = 1" in page.out4.text()
    assert wait_for(lambda: not sim.slaves[1].relay_on)
    assert not w["engine"].workers[w["mid"]].paused          # a coleta voltou depois do teste
    # 3) "não obedeceu" → desfaz: tudo volta como estava (inclusive a trava)
    page._undo()
    assert pump(app, lambda: page.out4.text().startswith("↩"), 10), page.out4.text()
    assert wait_for(lambda: sim.slaves[1].relay_on)
    assert sim.server.unit(1).holding.get(0) == 0
    # 4) de novo, agora "obedeceu" → salvar no perfil
    page._write(False)
    assert pump(app, lambda: not page.ask.isHidden(), 10)
    page._worked()
    assert not page.save_row.isHidden()
    page._save_command()
    assert pump(app, lambda: "Salvo" in page.out4.text(), 10), page.out4.text()
    prof = w["repo"].get_profile(w["pid"])
    assert (prof.relay.fc, prof.relay.address, prof.relay.unlock_enabled, prof.relay.unlock_address) == (6, 1, True, 0)
    assert (prof.points["relay_state"].fc, prof.points["relay_state"].address) == (3, 1)
    # 5) o Monitoramento/agendamentos (motor) liga e desliga com o comando salvo
    assert wait_for(lambda: w["engine"].workers[w["mid"]].profile.relay.unlock_enabled, 15)
    [req] = w["engine"].request_command([w["eq"]], "on")
    assert req.done.wait(10) and req.ok, req.message
    assert wait_for(lambda: sim.slaves[1].relay_on)
    [req] = w["engine"].request_command([w["eq"]], "off")
    assert req.done.wait(10) and req.ok, req.message
    assert "confirmado pela leitura do relé" in req.message
    assert wait_for(lambda: not sim.slaves[1].relay_on)


def test_assign_profile_to_many_masters(app, world):
    from PySide6.QtCore import Qt

    from predicteye.ui.pages.registry import AssignProfileDialog

    w = world
    repo, ctx = w["repo"], w["ctx"]
    new_pid = repo.save_profile(None, locked_module_map())
    extra = [repo.save_master(Master(name=f"SMD-{n:02d}", host=f"10.0.0.{n}", port=502, profile_id=w["pid"]))
             for n in (2, 3, 4)]
    ctx.reload_topology()
    assert pump(app, lambda: ctx.topo.master(extra[-1]) is not None and ctx.topo.profile(new_pid), 10)
    dlg = AssignProfileDialog(None, ctx, new_pid)
    dlg._mark(True)
    dlg._save()
    assert pump(app, lambda: all(m.profile_id == new_pid for m in repo.list_masters()), 10), dlg.error.text()
    # desmarcar um: ele volta para outro perfil (nunca fica sem perfil)
    ctx.reload_topology()
    assert pump(app, lambda: all(m.profile_id == new_pid for m in ctx.topo.masters), 10)
    dlg = AssignProfileDialog(None, ctx, new_pid)
    item = next(dlg.list.item(i) for i in range(dlg.list.count())
                if dlg.list.item(i).data(Qt.ItemDataRole.UserRole) == extra[0])
    item.setCheckState(Qt.CheckState.Unchecked)
    dlg._save()
    assert pump(app, lambda: {m.id: m.profile_id for m in repo.list_masters()}[extra[0]] == w["pid"], 10)


def test_guided_test_and_reader_in_base_1_numbering(app, world, monkeypatch):
    """Perfil que conta os endereços a partir do 1 (manual / sistema antigo): a tela mostra e pede os
    números do perfil, o pacote leva o do protocolo e o comando salvo funciona no motor."""
    import predicteye.ui.pages.diagnostics as dg

    monkeypatch.setattr(dg, "confirm", lambda *a, **k: True)
    w = world
    ctx, sim, repo = w["ctx"], w["sim"], w["repo"]
    prof = repo.get_profile(w["pid"])
    prof.address_base = 1
    for pt in prof.points.values():
        pt.address += 1
    prof.relay.address += 1
    repo.save_profile(w["pid"], prof)
    ctx.reload_topology()
    assert pump(app, lambda: (ctx.topo.profile(w["pid"]) or prof).address_base == 1
                and ctx.topo.master(w["mid"]) is not None, 10)
    page = dg.DiagnosticsPage(ctx)
    page._fill_masters()
    page.select_master(w["mid"])
    assert page._base() == 1
    # leitor: "começa em 1" → o endereço 1 da tela é o 0 do pacote
    page.r_fc.setCurrentIndex(page.r_fc.findData(4))
    page.r_start.setValue(1)
    page.r_count.setValue(8)
    page._read()
    assert pump(app, lambda: page.regs.rowCount() == 8, 10), page.out3.text()
    assert page.regs.item(0, 0).text() == "1" and page.regs.item(6, 0).text() == "7"
    assert "No protocolo" in page.regs.item(6, 0).toolTip()
    temp_raw = page.regs.item(6, 1).text()                 # FC04 endereço 6 do protocolo = temperatura
    assert 150 <= int(temp_raw) <= 900
    # trocar a numeração na tela só muda os números: os mesmos registradores continuam na tabela
    page.addr_base.setCurrentIndex(page.addr_base.findData(0))
    assert page.regs.item(6, 0).text() == "6" and page.regs.item(6, 1).text() == temp_raw
    assert page.r_start.value() == 0
    page.addr_base.setCurrentIndex(page.addr_base.findData(1))
    assert page.r_start.value() == 1
    page.r_start.setValue(0)
    page._read()
    assert "primeiro endereço é o 1" in page.out3.text()
    # teste guiado com o modelo "trava + RUN/STOP": na tela 1 e 2, no pacote 0 e 1
    page._preset_lock_runstop()
    assert (page.w_unlock_addr.value(), page.w_addr.value()) == (1, 2)
    page._write(False)
    assert pump(app, lambda: not page.ask.isHidden(), 10), page.out4.text()
    assert "Antes: end. 1 = 0, end. 2 = 1" in page.out4.text()
    assert wait_for(lambda: not sim.slaves[1].relay_on)
    page._worked()
    page._save_command()
    assert pump(app, lambda: "Salvo" in page.out4.text(), 10), page.out4.text()
    saved = repo.get_profile(w["pid"])
    assert (saved.relay.address, saved.relay.unlock_address, saved.address_base) == (2, 1, 1)
    assert (saved.points["relay_state"].fc, saved.points["relay_state"].address) == (3, 2)
    assert wait_for(lambda: w["engine"].workers[w["mid"]].profile.relay.address == 2, 15)
    [req] = w["engine"].request_command([w["eq"]], "on")
    assert req.done.wait(10) and req.ok, req.message
    assert wait_for(lambda: sim.slaves[1].relay_on)


def test_profile_editor_numbering_and_three_phase_fields(app, world):
    from predicteye.ui.pages.registry import ProfileEditor

    w = world
    ctx = w["ctx"]
    assert pump(app, lambda: ctx.topo.profile(w["pid"]) is not None, 10)
    ed = ProfileEditor(ctx)
    ed.refresh()
    assert {"current_2", "current_3"} <= set(ed.rows)
    ed.addr_base.setCurrentIndex(ed.addr_base.findData(1))
    p = ed._collect()
    assert p.address_base == 1
    assert any("não existe o endereço 0" in e for e in p.validate())    # a tensão segue no 0
    for key, addr in (("current", 11), ("current_2", 12), ("current_3", 13)):
        ed.rows[key]["enabled"].setChecked(True)
        ed.rows[key]["address"].setValue(addr)
    ed.derive.setChecked(True)
    ed.d_three.setChecked(True)
    p = ed._collect()
    assert p.current_keys() == ["current", "current_2", "current_3"] and p.three_phase and p.power_from_current
    ed._load(p)
    assert ed.d_three.isChecked() and ed.addr_base.currentData() == 1
    assert ed.rows["current_3"]["address"].value() == 13
