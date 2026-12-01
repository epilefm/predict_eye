"""Cálculo do consumo (Wh) entre leituras, resistente a falhas do contador.

Preferência: diferença do contador de energia do módulo (kWh acumulado),
porque ele continua contando mesmo quando a rede cai. Se o contador zerar,
der salto absurdo ou não existir, usa a integração da potência no tempo.
"""

from __future__ import annotations

from datetime import datetime


class EnergyTracker:
    def __init__(self, max_gap_s: float = 120.0):
        self.max_gap_s = max_gap_s
        self.last_ts: datetime | None = None
        self.last_counter: float | None = None
        self.last_power: float | None = None
        self.resets = 0
        self.glitches = 0

    def update(self, ts: datetime, power_w: float | None, counter_kwh: float | None) -> float:
        """Retorna os Wh consumidos desde a última leitura válida."""
        delta_wh = 0.0
        if self.last_ts is not None:
            dt = (ts - self.last_ts).total_seconds()
            if dt <= 0:
                return 0.0  # leitura repetida ou relógio voltou: ignora
            integrated = self._integrate(power_w, dt)
            if counter_kwh is not None and self.last_counter is not None:
                diff_wh = (counter_kwh - self.last_counter) * 1000.0
                # Limite físico: potência máxima observada (com folga) × tempo decorrido.
                ref_w = max(power_w or 0.0, self.last_power or 0.0, 500.0)
                plausible_max = ref_w * 5 * dt / 3600.0 + 50.0
                if diff_wh < -0.5:
                    self.resets += 1           # contador zerou / trocou o módulo
                    delta_wh = integrated
                elif diff_wh > plausible_max:
                    self.glitches += 1         # salto impossível: leitura corrompida
                    delta_wh = integrated
                else:
                    delta_wh = max(0.0, diff_wh)
            else:
                delta_wh = integrated
        self.last_ts = ts
        if counter_kwh is not None:
            self.last_counter = counter_kwh
        if power_w is not None:
            self.last_power = power_w
        return delta_wh

    def _integrate(self, power_w: float | None, dt: float) -> float:
        if dt > self.max_gap_s:
            return 0.0  # ficou sem leitura: não inventa consumo
        p0 = self.last_power
        p1 = power_w
        if p0 is None and p1 is None:
            return 0.0
        if p0 is None:
            p0 = p1
        if p1 is None:
            p1 = p0
        return max(0.0, (p0 + p1) / 2.0) * dt / 3600.0

    def mark_offline(self) -> None:
        """Ao ficar offline, a próxima leitura não integra o buraco."""
        self.last_power = None
        self.last_ts = None if self.last_counter is None else self.last_ts
