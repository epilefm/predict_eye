"""Descoberta automática do mapa, contra simuladores com mapas diferentes do padrão."""

import time
from datetime import datetime, timedelta

import pytest

from predicteye.device import discovery as D
from predicteye.device.profile import Point, Profile, RelayWrite, default_wyes_profile
from predicteye.device.reader import derive_power, read_slave
from predicteye.device.simulator import WyesSimulator
from predicteye.engine.energy import EnergyTracker
from predicteye.modbus.client import ModbusClient

FAST = dict(on_seconds=3.0, off_seconds=2.5, interval=0.25, settle_seconds=0.8, timeout=0.4)


class SimWithExtras(WyesSimulator):
    """Simulador com registradores "isca" (configurações fixas, contador de tempo…)."""

    def __init__(self, *a, extras=None, **kw):
        self.extras = extras or (lambda sim, slave, mem: None)
        self.t0 = time.monotonic()
        super().__init__(*a, **kw)

    def update(self):
        super().update()
        for s in self.slaves.values():
            mem = self.server.unit(self.profile.unit_for(s.slave_no))
            with mem.lock:
                self.extras(self, s, mem)


def wait_relay(sim, slave, on, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if sim.slaves[slave].relay_on == on:
            return True
        time.sleep(0.05)
    return False


def test_default_map_is_found_and_relay_is_restored():
    prof = default_wyes_profile()
    sim = WyesSimulator({1: 1500, 2: 700}, seed=1).start()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, prof, off_method="app", **FAST)
        assert cap.relay_restored is True
        assert wait_relay(sim, 1, True), "o equipamento precisa voltar a ficar ligado"
        res = D.analyze(cap, prof)
    finally:
        sim.stop()
    s = res.suggestions
    assert (s["voltage"].point.fc, s["voltage"].point.address, s["voltage"].point.scale) == (3, 0, 0.1)
    assert (s["current"].point.address, s["current"].point.scale) == (1, 0.01)
    assert (s["power"].point.address, s["power"].point.scale) == (2, 1.0)
    assert s["current"].confidence == "alta" and s["power"].confidence == "alta"
    assert (s["temperature"].point.address, s["temperature"].point.type) == (5, "int16")
    assert s["temperature"].confidence == "alta"          # é o endereço que o app já usava
    assert (s["relay_state"].point.fc, s["relay_state"].point.address) == (1, 0)
    assert s["power_factor"].point.address == 6
    assert res.off_effective is True
    assert any("desligar do app funcionou" in m for m in res.messages)
    # teste curto: o contador de 0,01 kWh não teve tempo de andar → não pode ser acusado de errado
    assert res.checks["energy"].verdict == "indefinido"
    assert not res.power_from_current and res.found_consumption


def _alt_profile() -> Profile:
    return Profile(
        name="outro fabricante",
        points={
            "voltage": Point(fc=4, address=20, type="float32", word_order="CDAB"),
            "current": Point(fc=4, address=10, type="uint16", scale=0.001),
            "power": Point(fc=4, address=30, type="float32", word_order="ABCD"),
            "energy": Point(fc=4, address=40, type="uint32", word_order="CDAB", scale=0.0001),
            "temperature": Point(fc=4, address=50, type="int16", scale=0.1),
            "relay_state": Point(fc=2, address=3, type="bool"),
        },
        relay=RelayWrite(fc=5, address=7),
    )


def _distractors(sim, s, mem):
    mem.input[60] = 220                                     # "tensão nominal" de configuração (fixa)
    mem.input[61] = 60                                      # limite de alarme de temperatura (fixo)
    mem.input[62] = int(time.monotonic() - sim.t0) & 0xFFFF  # relógio interno: sobe sempre


def test_unknown_map_on_input_registers_with_decoys():
    """Mapa nada parecido com o padrão: função 04, float, 32 bits CDAB, escala 0,001 —
    e registradores que enganariam uma busca ingênua."""
    sim = SimWithExtras({1: 3000}, profile=_alt_profile(), seed=5, extras=_distractors).start()
    app_profile = default_wyes_profile()           # o que o app tem hoje (errado para este módulo)
    app_profile.relay = RelayWrite(fc=5, address=7)  # só o comando do relé está certo
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, app_profile, off_method="app",
                              **{**FAST, "on_seconds": 4.0})
        assert wait_relay(sim, 1, True)
        res = D.analyze(cap, app_profile)
    finally:
        sim.stop()
    s = res.suggestions
    v = s["voltage"].point
    assert (v.fc, v.address, v.type, v.word_order) == (4, 20, "float32", "CDAB")   # não a isca fixa em 60
    assert (s["current"].point.fc, s["current"].point.address, s["current"].point.scale) == (4, 10, 0.001)
    p = s["power"].point
    assert (p.address, p.type, p.word_order) == (30, "float32", "ABCD")
    e = s["energy"].point
    assert (e.fc, e.address, e.type, e.word_order, e.scale) == (4, 40, "uint32", "CDAB", 0.0001)  # não o relógio
    assert s["temperature"].point.address == 50                                     # não o limite fixo em 61
    assert (s["relay_state"].point.fc, s["relay_state"].point.address) == (2, 3)    # retorno separado do relé
    # o mapa antigo (função 03) lia zeros: isso tem que aparecer como errado
    assert res.checks["current"].verdict == "errado" and res.checks["power"].verdict == "errado"
    # aplicado, o perfil novo lê o módulo certo e o consumo aparece
    new = D.apply_to_profile(app_profile, res, {k: x.point for k, x in s.items()}, res.power_from_current)
    assert not new.validate()
    assert new.relay.address == 7 and "descoberto automaticamente" in new.notes


def test_current_only_module_gets_calculated_power_and_consumption():
    only_current = Profile(
        name="só corrente",
        points={"current": Point(fc=3, address=1, scale=0.01),
                "temperature": Point(fc=3, address=5, type="int16", scale=0.1),
                "relay_state": Point(fc=1, address=0, type="bool")},
        relay=RelayWrite(fc=5, address=0))
    sim = WyesSimulator({1: 1800}, profile=only_current, seed=2).start()
    app_profile = default_wyes_profile()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, app_profile, off_method="app", **FAST)
        res = D.analyze(cap, app_profile)
        assert "power" not in res.suggestions
        cur = res.suggestions["current"]
        assert (cur.point.address, cur.ambiguous_with) == (1, "power")
        assert res.power_from_current
        assert any("calcular a potência pela corrente" in m for m in res.messages)
        new = D.apply_to_profile(app_profile, res, {k: x.point for k, x in res.suggestions.items()},
                                 True, 220.0, 1.0)
        assert new.derives_power() and not new.validate()
        assert wait_relay(sim, 1, True)
        time.sleep(0.6)
        with ModbusClient("127.0.0.1", sim.port) as c:
            sample = read_slave(c, new, 1)
    finally:
        sim.stop()
    assert sample["power_w"] == pytest.approx(sample["current_a"] * 220.0, rel=1e-6)
    assert sample["power_w"] > 500
    tr = EnergyTracker()
    t0 = datetime(2026, 12, 2, 8, 0)
    tr.update(t0, sample["power_w"], None)
    assert tr.update(t0 + timedelta(seconds=60), sample["power_w"], None) > 5  # consumo deixa de ser zero


def test_without_switching_off_current_and_power_still_pair():
    prof = default_wyes_profile()
    sim = WyesSimulator({1: 2200}, seed=4).start()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, prof, off_method="none",
                              **{**FAST, "on_seconds": 4.0})
        res = D.analyze(cap, prof)
    finally:
        sim.stop()
    assert cap.relay_restored is None              # nada foi desligado
    s = res.suggestions
    assert (s["current"].point.address, s["power"].point.address) == (1, 2)
    assert s["current"].confidence == "média"      # sem a prova do desligamento
    assert "relay_state" not in s
    assert res.off_effective is None


def test_module_with_few_registers():
    """Módulo que só tem os endereços 0 a 8: a busca acha a borda sem travar."""
    prof = default_wyes_profile()
    sim = WyesSimulator({1: 1200}, seed=6)
    sim.server.unit(1).max_address = 8
    sim.start()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, prof, off_method="app", **FAST)
        res = D.analyze(cap, prof)
    finally:
        sim.stop()
    regs = [r for r in cap.ranges if r.fc == 3]
    assert regs and regs[0].start == 0 and regs[-1].end == 8
    assert res.suggestions["power"].point.address == 2


def test_module_that_refuses_big_reads():
    """Aparelho que só aceita até 60 registradores por pedido: as leituras grandes não podem
    derrubar a coleta da descoberta."""
    prof = default_wyes_profile()
    sim = WyesSimulator({1: 1300}, seed=12)
    sim.server.max_read_registers = 60
    sim.start()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, prof, off_method="app", **FAST)
        res = D.analyze(cap, prof)
    finally:
        sim.stop()
    assert all(r.count <= 60 for r in cap.ranges if r.fc in (3, 4))
    assert len(cap.phase("on")) >= 2 and len(cap.phase("off")) >= 2
    assert res.suggestions["power"].point.address == 2


def test_busy_connection_points_to_the_old_system(monkeypatch):
    from predicteye.modbus.client import ModbusConnectionError

    def busy(self, *a, **k):
        raise ModbusConnectionError("conexão recusada: porta fechada ou já em uso por outro programa")

    monkeypatch.setattr(ModbusClient, "read", busy)
    with pytest.raises(D.DiscoveryError, match="sistema antigo"):
        D.run_discovery("127.0.0.1", 502, "tcp", 1, default_wyes_profile(), **FAST)


def test_silent_slave_fails_fast_with_clear_message():
    prof = default_wyes_profile()
    sim = WyesSimulator({1: 1000}, seed=7).start()
    sim.set_silent(1)
    t0 = time.time()
    try:
        with pytest.raises(D.DiscoveryError, match="não respondeu"):
            D.run_discovery("127.0.0.1", sim.port, "tcp", 1, prof, **FAST)
    finally:
        sim.stop()
    assert time.time() - t0 < 6


def test_no_master_at_address_is_reported():
    with pytest.raises(D.DiscoveryError, match="conexão"):
        D.run_discovery("127.0.0.1", 1, "tcp", 1, default_wyes_profile(), **FAST)


def test_relay_is_switched_back_on_when_cancelled_while_off():
    prof = default_wyes_profile()
    sim = WyesSimulator({1: 1000}, seed=8).start()
    state = {}

    def cancelled():
        cap = state.get("cap")
        return bool(cap and cap.relay_switched_off and cap.phase("off"))

    orig = D.DiscoverySession.__init__

    def spy(self, *a, **k):
        orig(self, *a, **k)
        state["cap"] = self.capture

    try:
        D.DiscoverySession.__init__ = spy
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, prof, off_method="app",
                              cancelled=cancelled, **FAST)
    finally:
        D.DiscoverySession.__init__ = orig
    try:
        assert cap.relay_restored is True
        assert wait_relay(sim, 1, True)
    finally:
        sim.stop()


def test_relay_is_switched_back_on_after_an_error(monkeypatch):
    prof = default_wyes_profile()
    sim = WyesSimulator({1: 1000}, seed=9).start()
    orig = D.DiscoverySession.sample

    def failing(self, phase, *a, **k):
        if phase == "off":
            raise D.DiscoveryError("rede caiu")
        return orig(self, phase, *a, **k)

    monkeypatch.setattr(D.DiscoverySession, "sample", failing)
    try:
        with pytest.raises(D.DiscoveryError, match="rede caiu"):
            D.run_discovery("127.0.0.1", sim.port, "tcp", 1, prof, off_method="app", **FAST)
        assert wait_relay(sim, 1, True)
    finally:
        sim.stop()


def test_equipment_not_consuming_is_explained():
    prof = default_wyes_profile()
    sim = WyesSimulator({1: 1000}, seed=10)
    sim.slaves[1].relay_on = False
    sim._set_relay_memory(sim.slaves[1])
    sim.start()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, prof, off_method="none", **FAST)
        res = D.analyze(cap, prof)
    finally:
        sim.stop()
    assert "current" not in res.suggestions and "power" not in res.suggestions
    assert not res.found_consumption
    assert any("estava funcionando" in m for m in res.messages)


def test_report_has_summary_and_raw_values():
    prof = default_wyes_profile()
    sim = WyesSimulator({1: 1500}, seed=11).start()
    try:
        cap = D.run_discovery("127.0.0.1", sim.port, "tcp", 1, prof, off_method="app", **FAST)
        res = D.analyze(cap, prof)
    finally:
        sim.stop()
    txt = D.report_text(res, "Master Linha 01", "Forno", "1.3.0")
    assert "Forno" in txt and "Potência [alta]" in txt and "LEITURAS CRUAS" in txt
    assert "religado pelo app: sim" in txt
    assert "    1: " in txt and "sempre 0:" in txt


# -- potência calculada pela corrente ---------------------------------------------


def test_derived_power_rules_and_validation():
    p = default_wyes_profile()
    p.points["power"].enabled = False
    p.power_from_current = True
    p.nominal_voltage_v = 127.0
    p.nominal_pf = 0.9
    s = {"current_a": 10.0, "voltage_v": 221.0, "pf": 0.95}
    derive_power(s, p)
    assert s["power_w"] == pytest.approx(10 * 221 * 0.95)      # usa o que o módulo mede
    s = {"current_a": 10.0, "voltage_v": 0.0, "pf": None}
    derive_power(s, p)
    assert s["power_w"] == pytest.approx(10 * 127 * 0.9)       # tensão implausível → nominal
    s = {"current_a": None}
    derive_power(s, p)
    assert "power_w" not in s
    p.points["power"].enabled = True                            # potência lida tem prioridade
    s = {"current_a": 10.0, "power_w": 500.0}
    derive_power(s, p)
    assert s["power_w"] == 500.0
    bad = default_wyes_profile()
    bad.power_from_current = True
    bad.points["current"].enabled = False
    bad.nominal_voltage_v = 0
    errs = " ".join(bad.validate())
    assert "ative a leitura da corrente" in errs and "Tensão da rede" in errs


def test_old_profile_json_still_loads():
    old = default_wyes_profile().to_json().replace('"power_from_current": false,', "")
    assert "power_from_current" not in old
    p = Profile.from_json(old)
    assert p.power_from_current is False and p.nominal_voltage_v == 220.0


# -- dados reais da fábrica ---------------------------------------------------------


def _capture_from_report(path) -> D.Capture:
    """Remonta a captura a partir das "leituras cruas" de um relatório do assistente."""
    import re

    cap = D.Capture("10.0.0.1", 502, "rtu", 1, 1)
    blocks: dict[tuple[int, int], dict[int, tuple[list, list]]] = {}
    zeros: dict[tuple[int, int], list[int]] = {}
    fc, base = 3, 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("-- função"):
            fc = int(re.search(r"função (\d+)", line).group(1))
            base = 125 if "125" in line else 0
            continue
        m = re.match(r"\s*(\d+): (.*)", line)
        if m:
            on, off = (part.split() for part in m.group(2).split("|"))
            blocks.setdefault((fc, base), {})[int(m.group(1))] = (on, off)
            continue
        m = re.match(r"\s*sempre 0: (.*)", line)
        if m:
            for part in m.group(1).split(","):
                a, _, b = part.strip().partition("–")
                zeros.setdefault((fc, base), []).extend(range(int(a), int(b or a) + 1))
    n_on, n_off = 121, 21
    for i in range(n_on + n_off):
        phase, k = ("on", i) if i < n_on else ("off", i - n_on)
        values: dict[int, dict[int, int]] = {}
        for (bfc, base), regs in blocks.items():
            seq = [(addr, (on if phase == "on" else off)[k]) for addr, (on, off) in regs.items()]
            if all(tok == "·" for _, tok in seq):
                continue                                  # a leitura desta faixa falhou nesta rodada
            dest = values.setdefault(bfc, {})
            for addr, tok in seq:
                if tok != "·":
                    dest[addr] = int(tok)
            for addr in zeros.get((bfc, base), []):
                dest[addr] = 0
        cap.snapshots.append(D.Snapshot(float(i), phase, values))
    cap.ranges = [D.ReadRange(3, 0, 125), D.ReadRange(4, 0, 125), D.ReadRange(4, 125, 75)]
    cap.off_method = "manual"
    return cap


def test_real_single_module_readings_are_not_misread():
    """Na fábrica (v1.4.0) o assistente "achou" corrente/potência em lixo esporádico (o mesmo 4 e 600
    em 3 de 121 leituras), tensão num byte de configuração (25344↔25600 = 99↔100) e fator de
    potência na cópia da temperatura (FC04 131). Com os mesmos dados, nada disso pode se repetir."""
    import pathlib

    cap = _capture_from_report(pathlib.Path(__file__).parent / "data" / "leituras_modulo_real_unico.txt")
    prof = default_wyes_profile()
    prof.points["temperature"] = Point(fc=4, address=6, type="int16", scale=0.1)
    res = D.analyze(cap, prof)
    s = res.suggestions
    assert "current" not in s and "power" not in s, {k: v.point for k, v in s.items()}
    assert "voltage" not in s and "power_factor" not in s
    t = s["temperature"].point
    assert (t.fc, t.address, s["temperature"].confidence) == (4, 6, "alta")   # a temperatura real
    assert res.off_effective is False                       # nada caiu ao desligar na máquina
    assert any("nenhuma medida caiu para zero" in m for m in res.messages)
    assert any("corrente nem a potência" in m for m in res.messages)
    # a conferência do mapa não pode chamar de "inexistente" um endereço que só falhou numa rodada
    prof.points["voltage"] = Point(fc=3, address=48, type="uint16", scale=0.01)
    res2 = D.analyze(cap, prof)
    assert res2.checks["voltage"].verdict != "sem dados"
