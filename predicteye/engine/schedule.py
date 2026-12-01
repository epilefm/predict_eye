"""Lógica pura dos agendamentos (sem banco, sem rede) — fácil de testar.

Um Agendamento tem alvos (equipamentos/linhas) e regras. Cada regra diz
QUANDO executar uma ação (ligar/desligar) e, opcionalmente, em quanto tempo
desfazer (ex.: desligar segunda 05:00 e religar 3 h depois).
O modelo é por EVENTOS, como o Agendador de Tarefas do Windows: o sistema não
"briga" com o operador — se alguém religar na mão, o agendamento não desliga
de novo até o próximo horário programado.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from ..model import ACTIONS, LAST_DAY, WEEKDAYS_FULL, Equipment, Rule, Schedule, Target


def opposite(action: str) -> str:
    return "on" if action == "off" else "off"


def rule_applies_on(rule: Rule, day: date) -> bool:
    if rule.kind == "once":
        return rule.once_date == day
    if rule.kind == "daily":
        return True
    if rule.kind == "weekly":
        return bool(rule.weekdays >> day.weekday() & 1)
    if rule.kind == "monthly":
        last = calendar.monthrange(day.year, day.month)[1]
        if day.day in rule.month_days:
            return True
        return LAST_DAY in rule.month_days and day.day == last
    return False


def in_validity(sc: Schedule, day: date) -> bool:
    if sc.valid_from and day < sc.valid_from:
        return False
    if sc.valid_to and day > sc.valid_to:
        return False
    return True


def rule_occurrences(rule: Rule, sc: Schedule, start_excl: datetime, end_incl: datetime) -> list[datetime]:
    """Horários em que a regra dispara dentro de (start_excl, end_incl]."""
    if end_incl <= start_excl:
        return []
    out = []
    day = start_excl.date()
    last_day = end_incl.date()
    guard = 0
    while day <= last_day and guard < 4000:
        guard += 1
        if in_validity(sc, day) and rule_applies_on(rule, day):
            dt = datetime.combine(day, rule.at_time)
            if start_excl < dt <= end_incl:
                out.append(dt)
        day += timedelta(days=1)
    return out


@dataclass
class Run:
    when: datetime
    action: str
    schedule: Schedule
    rule: Rule
    is_revert: bool = False

    @property
    def label(self) -> str:
        verb = ACTIONS[self.action]
        return f"{verb} (retorno automático)" if self.is_revert else verb


def runs_between(schedules: list[Schedule], start_excl: datetime, end_incl: datetime,
                 include_reverts: bool = True, only_enabled: bool = True) -> list[Run]:
    runs: list[Run] = []
    for sc in schedules:
        if only_enabled and not sc.enabled:
            continue
        for rule in sc.rules:
            look_back = start_excl
            if include_reverts and rule.revert_after_min:
                look_back = start_excl - timedelta(minutes=rule.revert_after_min)
            for dt in rule_occurrences(rule, sc, look_back, end_incl):
                if dt > start_excl:
                    runs.append(Run(dt, rule.action, sc, rule))
                if include_reverts and rule.revert_after_min:
                    rdt = dt + timedelta(minutes=rule.revert_after_min)
                    if start_excl < rdt <= end_incl:
                        runs.append(Run(rdt, opposite(rule.action), sc, rule, True))
    runs.sort(key=lambda r: (r.when, r.is_revert, r.schedule.id or 0))
    return runs


def next_runs(schedules: list[Schedule], now: datetime, count: int = 10, horizon_days: int = 400,
              only_enabled: bool = True) -> list[Run]:
    out: list[Run] = []
    start = now
    chunk = timedelta(days=14)
    end_limit = now + timedelta(days=horizon_days)
    while len(out) < count and start < end_limit:
        end = min(start + chunk, end_limit)
        out.extend(runs_between(schedules, start, end, include_reverts=True, only_enabled=only_enabled))
        start = end
    return out[:count]


def week_bands(sc: Schedule, week_start: date) -> tuple[list[tuple[int, int, int]], list[tuple[int, int, str]]]:
    """Faixas "desligado por este agendamento" numa semana (seg→dom).

    Retorna (faixas, marcadores):
      faixas     = [(dia 0-6, minuto_início, minuto_fim)]
      marcadores = [(dia 0-6, minuto, "on"|"off")]
    O estado no início da semana é deduzido do último evento dos 14 dias anteriores.
    """
    ws = datetime.combine(week_start, time(0, 0))
    we = ws + timedelta(days=7)
    before = runs_between([sc], ws - timedelta(days=14), ws, only_enabled=False)
    state_off = bool(before) and before[-1].action == "off"
    events = runs_between([sc], ws - timedelta(seconds=1), we - timedelta(seconds=1), only_enabled=False)
    bands: list[tuple[int, int, int]] = []
    markers: list[tuple[int, int, str]] = []
    off_since: datetime | None = ws if state_off else None

    def add_band(a: datetime, b: datetime):
        cur = a
        while cur < b:
            day_end = datetime.combine(cur.date(), time(0, 0)) + timedelta(days=1)
            seg_end = min(b, day_end)
            d = (cur.date() - week_start).days
            if 0 <= d < 7:
                m0 = cur.hour * 60 + cur.minute
                m1 = 1440 if seg_end == day_end else seg_end.hour * 60 + seg_end.minute
                if m1 > m0:
                    bands.append((d, m0, m1))
            cur = seg_end

    for ev in events:
        d = (ev.when.date() - week_start).days
        if 0 <= d < 7:
            markers.append((d, ev.when.hour * 60 + ev.when.minute, ev.action))
        if ev.action == "off" and off_since is None:
            off_since = ev.when
        elif ev.action == "on" and off_since is not None:
            add_band(off_since, ev.when)
            off_since = None
    if off_since is not None:
        add_band(off_since, we)
    return bands, markers


def resolve_targets(targets: list[Target], equipment: list[Equipment]) -> list[int]:
    """Converte alvos (linha/equipamento/todos) em IDs, na hora da execução.

    Equipamentos novos numa linha entram automaticamente nos agendamentos da linha.
    """
    ids: list[int] = []
    seen = set()
    for t in targets:
        for e in equipment:
            if e.id is None or e.id in seen:
                continue
            if t.type == "all" or (t.type == "line" and e.line_id == t.id) or (t.type == "equipment" and e.id == t.id):
                seen.add(e.id)
                ids.append(e.id)
    return ids


def describe_rule(rule: Rule) -> str:
    verb = ACTIONS.get(rule.action, rule.action)
    hhmm = rule.at_time.strftime("%H:%M")
    if rule.kind == "once":
        when = f"em {rule.once_date.strftime('%d/%m/%Y') if rule.once_date else '?'}"
    elif rule.kind == "daily":
        when = "todo dia"
    elif rule.kind == "weekly":
        days = [WEEKDAYS_FULL[i] for i in range(7) if rule.weekdays >> i & 1]
        if rule.weekdays & 0x7F == 0b0011111:
            when = "de segunda a sexta"
        elif rule.weekdays & 0x7F == 0b1111111:
            when = "todo dia"
        elif rule.weekdays & 0x7F == 0b1100000:
            when = "sábado e domingo"
        elif len(days) == 1:
            when = f"toda {days[0]}" if days[0] not in ("sábado", "domingo") else f"todo {days[0]}"
        else:
            when = "toda " + ", ".join(days[:-1]) + " e " + days[-1]
    else:
        nums = sorted(d for d in rule.month_days if d != LAST_DAY)
        parts = [str(d) for d in nums]
        if LAST_DAY in rule.month_days:
            parts.append("último dia")
        when = "nos dias " + ", ".join(parts) + " de cada mês" if len(parts) > 1 else f"no dia {parts[0] if parts else '?'} de cada mês"
    text = f"{verb} {when} às {hhmm}"
    if rule.revert_after_min:
        text += f" · {ACTIONS[opposite(rule.action)].lower()} de novo após {format_duration(rule.revert_after_min)}"
    return text


def format_duration(minutes: int) -> str:
    d, rem = divmod(int(minutes), 1440)
    h, m = divmod(rem, 60)
    parts = []
    if d:
        parts.append(f"{d} dia" + ("s" if d > 1 else ""))
    if h:
        parts.append(f"{h} h")
    if m:
        parts.append(f"{m} min")
    return " ".join(parts) or "0 min"


def find_conflicts(schedules: list[Schedule], equipment: list[Equipment], now: datetime,
                   days: int = 14, editing: Schedule | None = None) -> list[str]:
    """Mesmo equipamento recebendo ligar E desligar no mesmo minuto, por agendamentos diferentes."""
    scheds = [sc for sc in schedules if sc.enabled and (editing is None or sc.id != editing.id)]
    if editing is not None:
        scheds.append(editing)
    runs = runs_between(scheds, now, now + timedelta(days=days))
    names = {e.id: e.name for e in equipment}
    seen: dict[tuple[datetime, int], tuple[str, str]] = {}
    conflicts: list[str] = []
    reported = set()
    for run in runs:
        minute = run.when.replace(second=0, microsecond=0)
        for eq_id in resolve_targets(run.schedule.targets, equipment):
            key = (minute, eq_id)
            prev = seen.get(key)
            if prev is None:
                seen[key] = (run.action, run.schedule.name)
            elif prev[0] != run.action:
                tag = (eq_id, prev[1], run.schedule.name, minute.strftime("%a %H:%M"))
                if tag in reported:
                    continue
                reported.add(tag)
                conflicts.append(
                    f"{names.get(eq_id, eq_id)}: '{prev[1]}' e '{run.schedule.name}' mandam ações opostas "
                    f"em {minute.strftime('%d/%m %H:%M')}."
                )
    return conflicts[:20]
