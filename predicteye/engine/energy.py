"""Cálculo do consumo (Wh) entre leituras, resistente a falhas do contador.

Preferência: diferença do contador de energia do módulo (kWh acumulado),
porque ele continua contando mesmo quando a rede cai. Se o contador zerar,
der salto absurdo ou não existir, usa a integração da potência no tempo.

Contador PARADO: se a potência mostra consumo (mais de `stuck_wh`) e o contador
não sai do lugar, ele está errado (endereço do mapa que não é energia, módulo
que não conta). O consumo passa a vir da potência, inclusive o que ficou para
trás desde a última mudança do contador. Se ele voltar a andar, o salto não é
somado (já foi contado pela potência) e ele volta a ser usado.
"""

from __future__ import annotations

from datetime import datetime


class EnergyTracker:
    def __init__(self, max_gap_s: float = 120.0, stuck_wh: float = 250.0):
        self.max_gap_s = max_gap_s
        self.stuck_wh = stuck_wh
        self.last_ts: datetime | None = None
        self.last_counter: float | None = None
        self.last_power: float | None = None
        self.resets = 0
        self.glitches = 0
        self.counter_stuck = False
        self.stuck_events = 0
        self._wh_since_change = 0.0   # consumo pela potência desde a última mudança do contador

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
                # Contador de pouca resolução (ex.: 0,1 kWh) anda em degraus: o degrau corresponde ao
                # consumo acumulado desde a última vez que ele andou, não só ao desta leitura.
                plausible_max = ref_w * 5 * dt / 3600.0 + 50.0 + 5 * (self._wh_since_change + integrated)
                if self.counter_stuck:
                    delta_wh = integrated
                    if abs(diff_wh) > 1e-6:    # voltou a andar: o salto já foi contado pela potência
                        self.counter_stuck = False
                        self._wh_since_change = 0.0
                elif diff_wh < -0.5:
                    self.resets += 1           # contador zerou / trocou o módulo
                    delta_wh = integrated
                    self._wh_since_change = 0.0
                elif diff_wh > plausible_max:
                    self.glitches += 1         # salto impossível: leitura corrompida
                    delta_wh = integrated
                    self._wh_since_change = 0.0
                else:
                    delta_wh = max(0.0, diff_wh)
                    if diff_wh > 0:
                        self._wh_since_change = 0.0
                    else:
                        self._wh_since_change += integrated
                        if self._wh_since_change >= self.stuck_wh:
                            self.counter_stuck = True
                            self.stuck_events += 1
                            delta_wh = self._wh_since_change  # credita o que ficou para trás
                            self._wh_since_change = 0.0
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
