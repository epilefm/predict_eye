"""Simulador de um master WYES IoT SSR com N slaves.

Usa o mesmo Profile do app para gravar os valores, então qualquer mapa de
registradores configurado pode ser simulado. Serve para demonstração, testes
automáticos e treinamento sem tocar nos equipamentos reais.
"""

from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass

from ..modbus.codec import encode
from ..modbus.server import ModbusServer
from .profile import Profile, default_wyes_profile


@dataclass
class SimSlave:
    slave_no: int
    nominal_w: float
    relay_on: bool = True
    energy_kwh: float = 0.0
    temp_c: float = 28.0
    power_w: float = 0.0
    voltage_v: float = 220.0
    current_a: float = 0.0
    pf: float = 0.92
    temp_target_on: float = 48.0
    overheat: bool = False  # injeta superaquecimento


class WyesSimulator:
    def __init__(
        self,
        slaves: dict[int, float],
        profile: Profile | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
        framing: str = "tcp",
        seed: int | None = None,
        time_scale: float = 1.0,
    ):
        self.profile = profile or default_wyes_profile()
        self.server = ModbusServer(host=host, port=port, framing=framing, max_connections=4)
        self.port = self.server.port
        self.host = host
        self.rand = random.Random(seed)
        self.time_scale = time_scale
        self.slaves = {n: SimSlave(n, w, energy_kwh=self.rand.uniform(100, 3000)) for n, w in slaves.items()}
        self.write_lock = False           # True: comando só vale se o registrador de destravar estiver aberto
        self.lock_address = 0
        self.lock_open_value = 1
        self._relay_shadow: dict[int, int] = {}
        self.server.on_write = self._on_write
        for s in self.slaves.values():
            unit = self.profile.unit_for(s.slave_no)
            mem = self.server.unit(unit)
            mem.max_address = max(mem.max_address, 2000)
            self._set_relay_memory(s)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last = time.monotonic()
        self.update()

    # -- ciclo de vida -----------------------------------------------------

    def start(self) -> "WyesSimulator":
        self.server.start()
        self._thread = threading.Thread(target=self._loop, name=f"wyes-sim-{self.port}", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self.server.stop()
        if self._thread:
            self._thread.join(2)

    def _loop(self) -> None:
        while not self._stop.wait(0.5):
            self.update()

    # -- falhas injetáveis -------------------------------------------------

    def set_silent(self, slave_no: int, silent: bool = True) -> None:
        unit = self.profile.unit_for(slave_no)
        if silent:
            self.server.silent_units.add(unit)
        else:
            self.server.silent_units.discard(unit)

    def _on_write(self, unit: int, kind: str, address: int, value: int) -> None:
        """Com a trava ligada, escrever no relé sem destravar antes não muda nada (o módulo ignora).
        Chamado pelo servidor com a memória do slave já travada (lock)."""
        r = self.profile.relay
        mem = self.server.units.get(unit)
        if mem is None or not self.write_lock:
            return
        slave = next((s for s in self.slaves.values() if self.profile.unit_for(s.slave_no) == unit), None)
        if slave is None or address != self.profile.address_for(slave.slave_no, r.address):
            return
        if mem.holding.get(self.lock_address, 0) != self.lock_open_value:
            # volta ao estado anterior: o comando foi "aceito" (ACK), mas não acionou nada
            if kind == "coil":
                mem.coils[address] = bool(r.on_value) if slave.relay_on else bool(r.off_value)
            else:
                mem.holding[address] = r.on_value if slave.relay_on else r.off_value

    # -- física simplificada ----------------------------------------------

    def _relay_from_memory(self, s: SimSlave) -> bool:
        r = self.profile.relay
        unit = self.profile.unit_for(s.slave_no)
        mem = self.server.unit(unit)
        addr = self.profile.address_for(s.slave_no, r.address)
        with mem.lock:
            if r.fc == 5:
                coil = mem.coils.get(addr, False)
                return coil == bool(r.on_value)
            return mem.holding.get(addr, r.off_value) == r.on_value

    def _set_relay_memory(self, s: SimSlave) -> None:
        r = self.profile.relay
        unit = self.profile.unit_for(s.slave_no)
        mem = self.server.unit(unit)
        addr = self.profile.address_for(s.slave_no, r.address)
        with mem.lock:
            if r.fc == 5:
                mem.coils[addr] = bool(r.on_value) if s.relay_on else bool(r.off_value)
            else:
                mem.holding[addr] = r.on_value if s.relay_on else r.off_value

    def update(self) -> None:
        now = time.monotonic()
        dt = (now - self._last) * self.time_scale
        self._last = now
        t = time.time()
        for s in self.slaves.values():
            s.relay_on = self._relay_from_memory(s)
            if s.relay_on:
                wave = 0.85 + 0.15 * math.sin(t / 37.0 + s.slave_no)
                s.power_w = max(0.0, s.nominal_w * wave * self.rand.uniform(0.95, 1.05))
                target = s.temp_target_on + (35 if s.overheat else 0)
            else:
                s.power_w = self.rand.uniform(0, 3)  # consumo residual
                target = 27.0
            s.voltage_v = 220.0 + self.rand.uniform(-3, 3)
            s.current_a = s.power_w / (s.voltage_v * s.pf) if s.power_w > 0 else 0.0
            s.temp_c += (target - s.temp_c) * min(1.0, dt / 90.0) + self.rand.uniform(-0.1, 0.1)
            s.energy_kwh += s.power_w * dt / 3_600_000.0
            self._write_values(s)

    def _write_values(self, s: SimSlave) -> None:
        # equipamento com uma medição de corrente por fase: a corrente se divide entre elas
        phases = [k for k in ("current", "current_2", "current_3")
                  if self.profile.points.get(k) is not None and self.profile.points[k].enabled]
        weights = {"current": 1.0, "current_2": 0.95, "current_3": 1.05}   # fases um pouco desequilibradas
        total_w = sum(weights[k] for k in phases) or 1.0
        values = {
            "voltage": s.voltage_v,
            "current": s.current_a,
            "power": s.power_w,
            "energy": s.energy_kwh,
            "temperature": s.temp_c,
            "power_factor": s.pf,
        }
        if len(phases) > 1:
            for k in phases:
                values[k] = s.current_a * weights[k] / total_w * self.rand.uniform(0.98, 1.02)
        unit = self.profile.unit_for(s.slave_no)
        mem = self.server.unit(unit)
        with mem.lock:
            for key, value in values.items():
                p = self.profile.points.get(key)
                if p is None or p.fc not in (3, 4):
                    continue
                raw = (value - p.offset) / (p.scale or 1.0)
                if p.type == "uint16":
                    raw = min(max(raw, 0), 0xFFFF)
                elif p.type == "int16":
                    raw = min(max(raw, -0x8000), 0x7FFF)
                elif p.type == "uint32":
                    raw = min(max(raw, 0), 0xFFFFFFFF)
                regs = encode(raw, p.type, p.word_order)
                store = mem.holding if p.fc == 3 else mem.input
                addr = self.profile.address_for(s.slave_no, p.address)
                for i, r in enumerate(regs):
                    store[addr + i] = r
            p = self.profile.points.get("relay_state")
            if p is not None and p.fc in (3, 4):
                addr = self.profile.address_for(s.slave_no, p.address)
                store = mem.holding if p.fc == 3 else mem.input
                cur = store.get(addr, 0)
                if p.type == "bit":
                    cur = (cur | (1 << p.bit)) if s.relay_on else (cur & ~(1 << p.bit))
                    store[addr] = cur
                else:
                    store[addr] = 1 if s.relay_on else 0
            elif p is not None and p.fc == 2:
                addr = self.profile.address_for(s.slave_no, p.address)
                mem.discrete[addr] = s.relay_on
