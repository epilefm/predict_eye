"""Entidades do domínio (independentes de banco e de interface)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time


@dataclass
class Line:
    id: int | None = None
    name: str = ""
    description: str = ""
    sort_order: int = 0


@dataclass
class Master:
    id: int | None = None
    name: str = ""
    host: str = ""
    port: int = 502
    protocol: str = "tcp"          # "tcp" (Modbus TCP) ou "rtu" (RTU sobre TCP)
    profile_id: int | None = None
    timeout_ms: int = 1000
    enabled: bool = True
    notes: str = ""

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"


@dataclass
class Equipment:
    id: int | None = None
    name: str = ""
    code: str = ""
    line_id: int | None = None
    master_id: int | None = None
    slave_no: int = 1
    enabled: bool = True           # monitorar
    controllable: bool = True      # permite ligar/desligar
    alarm_current_a: float | None = None
    alarm_temp_c: float | None = None
    sort_order: int = 0
    notes: str = ""


ACTIONS = {"on": "Ligar", "off": "Desligar"}
RULE_KINDS = {"once": "Uma vez", "daily": "Todo dia", "weekly": "Dias da semana", "monthly": "Dias do mês"}
WEEKDAYS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]
WEEKDAYS_FULL = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
LAST_DAY = 32  # marcador de "último dia do mês" em month_days


@dataclass
class Rule:
    id: int | None = None
    action: str = "off"            # "on" | "off"
    kind: str = "weekly"           # "once" | "daily" | "weekly" | "monthly"
    at_time: time = time(18, 0)
    weekdays: int = 0b0011111      # bit 0 = segunda ... bit 6 = domingo
    month_days: list[int] = field(default_factory=list)
    once_date: date | None = None
    revert_after_min: int | None = None  # executa a ação oposta depois de N minutos


@dataclass
class Target:
    type: str = "equipment"        # "all" | "line" | "equipment"
    id: int | None = None


@dataclass
class Schedule:
    id: int | None = None
    name: str = ""
    enabled: bool = True
    valid_from: date | None = None
    valid_to: date | None = None
    notes: str = ""
    rules: list[Rule] = field(default_factory=list)
    targets: list[Target] = field(default_factory=list)


@dataclass
class Settings:
    poll_interval_s: int = 5             # leitura ao vivo
    store_interval_s: int = 60           # gravação no histórico
    offline_after_failures: int = 3      # falhas seguidas até marcar offline
    offline_retry_s: int = 30            # com que frequência tenta um slave offline
    group_delay_ms: int = 1000           # pausa entre equipamentos em comandos em grupo
    misfire_grace_min: int = 10          # atraso tolerado para agendamentos
    revert_grace_h: int = 12             # atraso tolerado para "religar após X"
    tariff_kwh: float = 0.75             # R$/kWh
    default_alarm_temp_c: float = 70.0
    default_alarm_current_a: float = 0.0  # 0 = sem alarme de corrente padrão
    retention_days: int = 365            # histórico detalhado (o horário fica para sempre)
    commands_enabled: bool = True
    schedules_paused: bool = False
    notify_offline: bool = True

    LIMITS = {
        "poll_interval_s": (1, 3600),
        "store_interval_s": (10, 86400),
        "offline_after_failures": (1, 50),
        "offline_retry_s": (5, 3600),
        "group_delay_ms": (0, 60000),
        "misfire_grace_min": (0, 1440),
        "revert_grace_h": (0, 720),
        "tariff_kwh": (0, 100),
        "default_alarm_temp_c": (0, 500),
        "default_alarm_current_a": (0, 10000),
        "retention_days": (7, 3650),
    }

    def validate(self) -> list[str]:
        errors = []
        for key, (lo, hi) in self.LIMITS.items():
            v = getattr(self, key)
            if not lo <= v <= hi:
                errors.append(f"{key}: valor {v} fora da faixa {lo}–{hi}")
        if self.store_interval_s < self.poll_interval_s:
            errors.append("O intervalo de gravação não pode ser menor que o de leitura.")
        return errors
