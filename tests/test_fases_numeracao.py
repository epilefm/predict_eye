"""Numeração dos endereços (começa em 0 ou em 1) e corrente em várias medições (equipamento trifásico).

Achados na fábrica: (1) o mapa digitado a partir do sistema antigo contava os registradores a partir
do 1, e o app lia o vizinho; (2) o forno trifásico tem uma medição de corrente por fase, e só a
primeira era lida (7–12 A em vez de 50–60 A).
"""

import copy
import math
import time

import pytest

from predicteye.device import discovery as D
from predicteye.device.profile import Point, Profile, RelayWrite, default_wyes_profile, plan_reads, with_relay_command
from predicteye.device.reader import combine_currents, derive_power, read_slave, write_relay
from predicteye.device.simulator import WyesSimulator
from predicteye.modbus.client import ModbusClient

FAST = dict(on_seconds=3.0, off_seconds=2.5, interval=0.25, settle_seconds=0.8, timeout=0.4)


def _base1(p: Profile) -> Profile:
    """O mesmo mapa, digitado na numeração que começa em 1 (como no manual / sistema antigo)."""
    q = copy.deepcopy(p)
    q.address_base = 1
    for pt in q.points.values():
        pt.address += 1
    q.relay.address += 1
    q.relay.unlock_address += 1
    return q


def _wait_relay(sim, slave, on, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if sim.slaves[slave].relay_on == on:
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------------------
# Numeração dos endereços
# ---------------------------------------------------------------------------


def test_base_1_reads_and_commands_the_same_registers():
    zero = default_wyes_profile()
    one = _base1(zero)
    assert [(b.fc, b.start, b.count) for b in plan_reads(one, 1)] == \
           [(b.fc, b.start, b.count) for b in plan_reads(zero, 1)]
    sim = WyesSimulator({1: 1500}, seed=3).start()
    try:
        with ModbusClient("127.0.0.1", sim.port, timeout=1.0) as c:
            s = read_slave(c, one, 1)
            assert 210 <= s["voltage_v"] <= 230
            assert 20 <= s["temp_c"] <= 80
            assert s["relay_on"] is True and s["power_w"] > 500
            write_relay(c, one, 1, False)
        assert _wait_relay(sim, 1, False)
    finally:
        sim.stop()


def test_typing_base_1_numbers_in_a_base_0_profile_reads_the_neighbour():
    """O defeito visto na fábrica: o número do manual (base 1) num perfil base 0 lê o registrador seguinte."""
    zero = default_wyes_profile()
    wrong = _base1(zero)
    wrong.address_base = 0
    assert wrong.address_for(1, wrong.points["temperature"].address) == zero.points["temperature"].address + 1
    wrong.address_base = 1            # a troca na tela corrige sem redigitar nada
    assert wrong.address_for(1, wrong.points["temperature"].address) == zero.points["temperature"].address


def test_validation_by_numbering():
    p = default_wyes_profile()
    p.address_base = 1
    errs = p.validate()
    assert any("não existe o endereço 0" in e for e in errs)          # a tensão continuou no 0
    p = _base1(default_wyes_profile())
    assert p.validate() == []
    p.points["temperature"].address = 65536
    assert p.validate() == []                                          # = registrador 65535 do protocolo
    p.address_base = 0
    assert any("Temperatura" in e and "fora da faixa" in e for e in p.validate())
    p = _base1(default_wyes_profile())
    p.points["current_2"] = Point(fc=3, address=0, enabled=False)      # linha desmarcada não incomoda
    assert p.validate() == []


def test_with_relay_command_converts_from_the_packet_numbering():
    one = _base1(default_wyes_profile())
    p = with_relay_command(one, 6, 1, 1, 0, unlock=(0, 1))
    assert (p.relay.address, p.relay.unlock_address) == (2, 1)
    assert p.address_for(1, p.relay.address) == 1 and p.address_for(1, p.relay.unlock_address) == 0
    assert (p.points["relay_state"].fc, p.points["relay_state"].address) == (3, 2)
    assert p.validate() == []
    blk = Profile(name="bloco", addressing="block", fixed_unit=1, block_stride=20, address_base=1,
                  points={"temperature": Point(fc=3, address=6, type="int16", scale=0.1)})
    q = with_relay_command(blk, 6, 41, 1, 0, slave_no=3)   # slave 3: endereço 41 no pacote
    assert q.relay.address == 2 and q.address_for(3, q.relay.address) == 41
    assert blk.slave_for_unit(9) == 1
    assert default_wyes_profile().slave_for_unit(7) == 7


def test_old_profiles_load_as_base_0_single_phase():
    import json

    d = json.loads(default_wyes_profile().to_json())
    d.pop("address_base")
    d.pop("three_phase")
    p = Profile.from_dict(d)            # perfil salvo por uma versão anterior
    assert p.address_base == 0 and p.three_phase is False
    assert p.address_for(1, 5) == 5


# ---------------------------------------------------------------------------
# Corrente em várias medições
# ---------------------------------------------------------------------------


def _three_phase_profile(**kw) -> Profile:
    p = default_wyes_profile()
    p.points["current_2"] = Point(fc=3, address=7, type="uint16", scale=0.01)
    p.points["current_3"] = Point(fc=3, address=8, type="uint16", scale=0.01)
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def test_three_measurements_are_summed():
    truth = _three_phase_profile()
    sim = WyesSimulator({1: 9000}, profile=truth, seed=4).start()
    try:
        with ModbusClient("127.0.0.1", sim.port, timeout=1.0) as c:
            s = read_slave(c, truth, 1)
            only_first = default_wyes_profile()
            s1 = read_slave(c, only_first, 1)
            expected = sim.slaves[1].current_a
    finally:
        sim.stop()
    parts = s["current_parts"]
    assert len(parts) == 3 and all(p > 5 for p in parts)
    assert s["current_a"] == pytest.approx(sum(parts))
    assert s["current_a"] == pytest.approx(expected, rel=0.15)
    assert s1["current_a"] < 0.5 * s["current_a"]          # lendo só a medição 1: ~1/3 do real
    assert "current_parts" not in s1 and "current_2_a" not in s


def test_power_from_three_phase_currents():
    p = Profile(name="forno", points={k: Point(fc=3, address=i) for i, k in
                                      enumerate(("current", "current_2", "current_3"))},
                power_from_current=True, nominal_voltage_v=220.0, nominal_pf=1.0, three_phase=True)
    s = {"current_a": 10.0, "current_2_a": 11.0, "current_3_a": 9.0}
    combine_currents(s, p)
    derive_power(s, p)
    assert s["current_a"] == pytest.approx(30.0) and s["current_parts"] == [10.0, 11.0, 9.0]
    assert s["power_w"] == pytest.approx(math.sqrt(3) * 220 * 10.0)
    # uma fase não lida: o total fica parcial, a potência usa a média das que vieram
    s = {"current_a": 10.0, "current_3_a": 9.0}
    combine_currents(s, p)
    derive_power(s, p)
    assert s["current_parts"] == [10.0, None, 9.0] and s["current_a"] == pytest.approx(19.0)
    assert s["power_w"] == pytest.approx(math.sqrt(3) * 220 * 9.5)
    # monofásico de sempre: nada muda
    mono = Profile(name="m", points={"current": Point(fc=3, address=1)}, power_from_current=True,
                   nominal_voltage_v=220.0, nominal_pf=0.9)
    s = {"current_a": 10.0}
    combine_currents(s, mono)
    derive_power(s, mono)
    assert "current_parts" not in s and s["power_w"] == pytest.approx(220 * 10 * 0.9)


def test_power_from_current_accepts_any_current_measurement():
    p = Profile(name="x", points={"current_2": Point(fc=3, address=3)}, power_from_current=True)
    assert p.validate() == []
    p.points["current_2"].enabled = False
    assert any("ative a leitura da corrente" in e for e in p.validate())


def test_live_state_keeps_the_parts_for_the_screen():
    from predicteye.engine.state import StateStore
    from predicteye.model import Equipment, Line, Master, Settings

    st = StateStore(lambda *a: None)
    st.set_topology([Line(id=1, name="L")], [Master(id=1, name="M", host="10.0.0.1")],
                    [Equipment(id=5, name="Forno", line_id=1, master_id=1, slave_no=1)], Settings())
    st.on_sample(5, {"ts": None, "relay_on": True, "current_a": 55.0, "current_parts": [18.0, 19.0, 18.0],
                     "power_w": 12000.0})
    assert st.equipment[5]["current_parts"] == [18.0, 19.0, 18.0] and st.equipment[5]["state"] == "on"
    st.on_sample(5, {"ts": None, "relay_on": True, "current_a": 10.0, "power_w": 2000.0})
    assert st.equipment[5]["current_parts"] is None        # perfil voltou a ter uma medição só


# ---------------------------------------------------------------------------
# Descoberta do mapa
# ---------------------------------------------------------------------------


def _oven_truth() -> Profile:
    """Forno trifásico: uma corrente por fase (10, 11, 12), sem potência medida."""
    return Profile(
        name="forno",
        points={
            "voltage": Point(fc=3, address=0, type="uint16", scale=0.1),
            "current": Point(fc=3, address=10, type="uint16", scale=0.01),
            "current_2": Point(fc=3, address=11, type="uint16", scale=0.01),
            "current_3": Point(fc=3, address=12, type="uint16", scale=0.01),
            "temperature": Point(fc=3, address=5, type="int16", scale=0.1),
            "relay_state": Point(fc=1, address=0, type="bool"),
        },
        relay=RelayWrite(fc=5, address=0),
    )


def test_discovery_finds_the_three_phases_of_an_oven():
    truth = _oven_truth()
    app = default_wyes_profile()          # o mapa que o app tinha: corrente só no endereço 1 (errado)
    sim = WyesSimulator({1: 9000}, profile=truth, seed=11).start()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, app, off_method="app", **{**FAST, "on_seconds": 4.0})
        assert _wait_relay(sim, 1, True)
        res = D.analyze(cap, app)
        s = res.suggestions
        assert {s[k].point.address for k in ("current", "current_2", "current_3")} == {10, 11, 12}
        assert all(s[k].point.scale == 0.01 and s[k].confidence in ("alta", "média")
                   for k in ("current", "current_2", "current_3"))
        assert s["current"].ambiguous_with is None
        assert "power" not in s
        assert res.three_phase and res.power_from_current and res.found_consumption
        assert any("trifásico" in m for m in res.messages)
        assert "trifásico" in D.report_text(res)
        chosen = {k: x.point for k, x in s.items() if x.confidence in ("alta", "média")}
        new = D.apply_to_profile(app, res, chosen, True, 220.0, 1.0, three_phase=True)
        assert new.validate() == [] and new.three_phase and new.power_from_current
        with ModbusClient("127.0.0.1", sim.port, timeout=1.0) as c:
            sample = read_slave(c, new, 1)
            expected = sim.slaves[1].current_a
        assert sample["current_a"] == pytest.approx(expected, rel=0.15)
        assert sample["power_w"] > 0
    finally:
        sim.stop()


class _Sim127(WyesSimulator):
    """Monofásico em 127 V: corrente, potência e fator de potência têm números PARECIDOS, e o fator de
    potência cai para 0 com o equipamento desligado — não pode virar "três fases"."""

    def update(self):
        super().update()
        for s in self.slaves.values():
            pf = s.pf
            s.voltage_v = 127.0 + self.rand.uniform(-1, 1)
            s.current_a = s.power_w / (s.voltage_v * pf) if s.relay_on else 0.0
            if not s.relay_on:
                s.pf = 0.0
            self._write_values(s)
            s.pf = pf


def test_single_phase_127v_is_not_mistaken_for_three_phases():
    app = default_wyes_profile()
    sim = _Sim127({1: 1000}, seed=21).start()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, app, off_method="app", **{**FAST, "on_seconds": 4.0})
        assert _wait_relay(sim, 1, True)
        res = D.analyze(cap, app)
    finally:
        sim.stop()
    s = res.suggestions
    assert "current_2" not in s and "current_3" not in s and not res.three_phase
    assert (s["current"].point.address, s["power"].point.address) == (1, 2)


def test_discovery_with_a_base_1_profile_suggests_base_1_numbers():
    app = _base1(default_wyes_profile())
    sim = WyesSimulator({1: 1500}, seed=1).start()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, app, off_method="app", **FAST)
        assert _wait_relay(sim, 1, True)
        res = D.analyze(cap, app)
    finally:
        sim.stop()
    s = res.suggestions
    assert (s["current"].point.address, s["power"].point.address) == (2, 3)     # 1 e 2 no protocolo
    assert s["temperature"].point.address == 6 and s["temperature"].confidence == "alta"
    assert res.checks["temperature"].verdict == "ok"
    assert res.address_base == 1 and "começa em 1" in D.report_text(res)
    new = D.apply_to_profile(app, res, {k: x.point for k, x in s.items()}, False)
    assert new.address_base == 1 and new.validate() == []
