"""Consultas de consumo e temperatura por período.

Minuto  → tabela pe_reading (janelas de gravação).
Hora+   → tabela pe_energy_hour (resumo horário, pequeno e rápido).
O agrupamento por período é feito no próprio banco (SQL Server ou SQLite).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import and_, case, func, literal_column, select
from sqlalchemy.engine import Engine

from . import schema as s

GRANULARITIES = {
    "minute": "Minuto",
    "hour": "Hora",
    "day": "Dia",
    "week": "Semana",
    "month": "Mês",
    "year": "Ano",
}


def bucket_expr(dialect: str, column_sql: str, granularity: str):
    """Expressão SQL que trunca a data/hora no início do período (semana começa na segunda)."""
    c = column_sql
    if dialect == "mssql":
        # 0 = 1900-01-01, que foi uma segunda-feira.
        expr = {
            "minute": f"DATEADD(minute, DATEDIFF(minute, 0, {c}), 0)",
            "hour": f"DATEADD(hour, DATEDIFF(hour, 0, {c}), 0)",
            "day": f"DATEADD(day, DATEDIFF(day, 0, {c}), 0)",
            "week": f"DATEADD(day, -(DATEDIFF(day, 0, {c}) % 7), DATEADD(day, DATEDIFF(day, 0, {c}), 0))",
            "month": f"DATEADD(month, DATEDIFF(month, 0, {c}), 0)",
            "year": f"DATEADD(year, DATEDIFF(year, 0, {c}), 0)",
        }[granularity]
    else:  # sqlite
        expr = {
            "minute": f"strftime('%Y-%m-%d %H:%M:00', {c})",
            "hour": f"strftime('%Y-%m-%d %H:00:00', {c})",
            "day": f"date({c})",
            "week": f"date({c}, 'weekday 0', '-6 days')",
            "month": f"strftime('%Y-%m-01', {c})",
            "year": f"strftime('%Y-01-01', {c})",
        }[granularity]
    return literal_column(expr)


def truncate(dt: datetime, granularity: str) -> datetime:
    if granularity == "minute":
        return dt.replace(second=0, microsecond=0)
    if granularity == "hour":
        return dt.replace(minute=0, second=0, microsecond=0)
    d = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if granularity == "day":
        return d
    if granularity == "week":
        return d - timedelta(days=d.weekday())
    if granularity == "month":
        return d.replace(day=1)
    if granularity == "year":
        return d.replace(month=1, day=1)
    raise ValueError(granularity)


def step(dt: datetime, granularity: str) -> datetime:
    if granularity == "minute":
        return dt + timedelta(minutes=1)
    if granularity == "hour":
        return dt + timedelta(hours=1)
    if granularity == "day":
        return dt + timedelta(days=1)
    if granularity == "week":
        return dt + timedelta(days=7)
    if granularity == "month":
        return dt.replace(year=dt.year + (dt.month // 12), month=dt.month % 12 + 1)
    if granularity == "year":
        return dt.replace(year=dt.year + 1)
    raise ValueError(granularity)


def bucket_label(dt: datetime, granularity: str) -> str:
    months = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
    if granularity == "minute":
        return dt.strftime("%H:%M")
    if granularity == "hour":
        return dt.strftime("%d/%m %Hh")
    if granularity == "day":
        return dt.strftime("%d/%m")
    if granularity == "week":
        return "sem. " + dt.strftime("%d/%m")
    if granularity == "month":
        return f"{months[dt.month - 1]}/{dt.year % 100:02d}"
    return str(dt.year)


def _to_dt(value) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    text = str(value)
    if len(text) == 10:
        return datetime.fromisoformat(text + " 00:00:00")
    return datetime.fromisoformat(text)


@dataclass
class Bucket:
    start: datetime
    energy_kwh: float = 0.0
    power_avg_w: float | None = None
    power_max_w: float | None = None
    temp_avg_c: float | None = None
    temp_max_c: float | None = None
    has_data: bool = False


@dataclass
class EquipmentTotal:
    equipment_id: int
    energy_kwh: float
    power_max_w: float | None
    temp_max_c: float | None
    temp_avg_c: float | None
    on_hours: float


class Reports:
    def __init__(self, engine: Engine):
        self.engine = engine

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name

    def timeseries(self, granularity: str, start: datetime, end: datetime,
                   equipment_ids: list[int] | None) -> list[Bucket]:
        """Série temporal com todos os períodos do intervalo (os vazios vêm zerados)."""
        if equipment_ids is not None and not equipment_ids:
            return self._fill([], granularity, start, end)
        if granularity == "minute":
            t = s.reading
            b = bucket_expr(self.dialect, "pe_reading.ts", "minute")
            q = select(
                b.label("b"),
                func.sum(t.c.energy_wh).label("e"),
                func.avg(t.c.power_w).label("pa"),
                func.max(t.c.power_max_w).label("pm"),
                func.avg(t.c.temp_c).label("ta"),
                func.max(t.c.temp_max_c).label("tm"),
                func.count(func.distinct(t.c.equipment_id)).label("neq"),
            ).where(and_(t.c.ts >= start, t.c.ts < end))
            if equipment_ids is not None:
                q = q.where(t.c.equipment_id.in_(equipment_ids))
            q = q.group_by(b).order_by(b)
        else:
            t = s.energy_hour
            b = bucket_expr(self.dialect, "pe_energy_hour.hour_start", granularity)
            q = select(
                b.label("b"),
                func.sum(t.c.energy_wh).label("e"),
                func.sum(t.c.power_sum_w).label("ps"),
                func.sum(t.c.power_n).label("pn"),
                func.max(t.c.power_max_w).label("pm"),
                func.sum(t.c.temp_sum_c).label("tsum"),
                func.sum(t.c.temp_n).label("tn"),
                func.max(t.c.temp_max_c).label("tm"),
            ).where(and_(t.c.hour_start >= start, t.c.hour_start < end))
            if equipment_ids is not None:
                q = q.where(t.c.equipment_id.in_(equipment_ids))
            q = q.group_by(b).order_by(b)
        with self.engine.connect() as conn:
            rows = conn.execute(q).mappings().all()
        out = []
        for r in rows:
            start_b = _to_dt(r["b"])
            energy_kwh = float(r["e"] or 0) / 1000.0
            if granularity == "minute":
                pa, ta = r["pa"], r["ta"]
            else:
                pa = (float(r["ps"]) / r["pn"]) if r["pn"] else None
                ta = (float(r["tsum"]) / r["tn"]) if r["tn"] else None
            if granularity == "minute":
                # Potência do conjunto = média por leitura × nº de equipamentos.
                # (Funciona mesmo se o intervalo de gravação for diferente de 1 min.)
                power_total_avg = float(pa) * int(r["neq"] or 0) if pa is not None else None
            else:
                # Potência média do conjunto no período = energia / duração
                dur_h = (step(start_b, granularity) - start_b).total_seconds() / 3600.0
                power_total_avg = energy_kwh * 1000.0 / dur_h if dur_h else pa
            out.append(Bucket(start_b, energy_kwh, power_total_avg, _f(r["pm"]), _f(ta), _f(r["tm"]), True))
        return self._fill(out, granularity, start, end)

    @staticmethod
    def _fill(rows: list[Bucket], granularity: str, start: datetime, end: datetime, cap: int = 5000) -> list[Bucket]:
        by_start = {b.start: b for b in rows}
        out = []
        cur = truncate(start, granularity)
        while cur < end and len(out) < cap:
            out.append(by_start.get(cur, Bucket(cur)))
            cur = step(cur, granularity)
        return out

    def by_equipment(self, start: datetime, end: datetime, equipment_ids: list[int] | None,
                     granularity: str = "hour", window_s: int = 60) -> list[EquipmentTotal]:
        """Totais por equipamento NO MESMO intervalo e na MESMA fonte da série.

        Por minuto: tabela pe_reading (como a série); hora ou mais: pe_energy_hour. Antes a tabela
        sempre usava o resumo horário com o início arredondado para a hora, e na visão "Última hora"
        mostrava um total diferente do gráfico.
        """
        if equipment_ids is not None and not equipment_ids:
            return []
        if granularity == "minute":
            t = s.reading
            q = select(
                t.c.equipment_id,
                func.sum(t.c.energy_wh).label("e"),
                func.max(t.c.power_max_w).label("pm"),
                func.max(t.c.temp_max_c).label("tm"),
                func.sum(t.c.temp_c).label("tsum"),
                func.count(t.c.temp_c).label("tn"),
                func.sum(case((t.c.relay_on.is_(True), 1), else_=0)).label("on_n"),
            ).where(and_(t.c.ts >= start, t.c.ts < end)).group_by(t.c.equipment_id)
        else:
            t = s.energy_hour
            q = select(
                t.c.equipment_id,
                func.sum(t.c.energy_wh).label("e"),
                func.max(t.c.power_max_w).label("pm"),
                func.max(t.c.temp_max_c).label("tm"),
                func.sum(t.c.temp_sum_c).label("tsum"),
                func.sum(t.c.temp_n).label("tn"),
                func.sum(t.c.on_seconds).label("on"),
            ).where(and_(t.c.hour_start >= start, t.c.hour_start < end)).group_by(t.c.equipment_id)
        if equipment_ids is not None:
            q = q.where(t.c.equipment_id.in_(equipment_ids))
        with self.engine.connect() as conn:
            rows = conn.execute(q).mappings().all()
        out = []
        for r in rows:
            on_s = float(r["on_n"] or 0) * window_s if granularity == "minute" else float(r["on"] or 0)
            out.append(EquipmentTotal(
                int(r["equipment_id"]), float(r["e"] or 0) / 1000.0, _f(r["pm"]), _f(r["tm"]),
                (float(r["tsum"]) / r["tn"]) if r["tn"] else None, on_s / 3600.0))
        out.sort(key=lambda x: x.energy_kwh, reverse=True)
        return out

    def total_kwh(self, start: datetime, end: datetime, ids: list[int] | None = None) -> float:
        """Consumo (kWh) no intervalo, pelos totais por hora (base dos relatórios)."""
        return self._total(start, end, ids, "hour")

    def _total(self, start: datetime, end: datetime, ids: list[int] | None, granularity: str) -> float:
        if ids is not None and not ids:
            return 0.0
        t = s.reading if granularity == "minute" else s.energy_hour
        col = t.c.ts if granularity == "minute" else t.c.hour_start
        q = select(func.sum(t.c.energy_wh)).where(and_(col >= start, col < end))
        if ids is not None:
            q = q.where(t.c.equipment_id.in_(ids))
        with self.engine.connect() as conn:
            return float(conn.execute(q).scalar() or 0) / 1000.0

    def _top(self, start: datetime, end: datetime, ids: list[int] | None, granularity: str, column: str):
        """(equipment_id, quando, valor) da maior leitura de `column` (power_max_w ou temp_max_c)."""
        if ids is not None and not ids:
            return None
        t = s.reading if granularity == "minute" else s.energy_hour
        when = t.c.ts if granularity == "minute" else t.c.hour_start
        col = t.c[column]
        q = (select(t.c.equipment_id, when.label("w"), col.label("v"))
             .where(and_(when >= start, when < end, col.is_not(None)))
             .order_by(col.desc()).limit(1))
        if ids is not None:
            q = q.where(t.c.equipment_id.in_(ids))
        with self.engine.connect() as conn:
            r = conn.execute(q).mappings().first()
        return (int(r["equipment_id"]), _to_dt(r["w"]), float(r["v"])) if r else None

    def summary(self, start: datetime, end: datetime, ids: list[int] | None, granularity: str,
                now: datetime | None = None) -> "Summary":
        """Números do Resumo, todos da mesma fonte da série e do mesmo intervalo."""
        now = now or datetime.now()
        eff_end = min(end, max(start, now))
        energy = self._total(start, end, ids, granularity)
        span = eff_end - start
        prev_start = start - (end - start)
        prev_end = prev_start + span
        src_prev = granularity
        prev = self._total(prev_start, prev_end, ids, src_prev) if span.total_seconds() > 0 else 0.0
        return Summary(
            energy_kwh=energy, prev_energy_kwh=prev, elapsed_h=max(span.total_seconds() / 3600.0, 0.0),
            prev_start=prev_start, prev_end=prev_end,
            peak=self._top(start, end, ids, granularity, "power_max_w"),
            temp=self._top(start, end, ids, granularity, "temp_max_c"))


@dataclass
class Summary:
    energy_kwh: float
    prev_energy_kwh: float
    elapsed_h: float
    prev_start: datetime
    prev_end: datetime
    peak: tuple[int, datetime, float] | None   # equipamento, quando, W
    temp: tuple[int, datetime, float] | None   # equipamento, quando, °C

    @property
    def delta_pct(self) -> float | None:
        if self.prev_energy_kwh <= 0.001:
            return None
        return (self.energy_kwh - self.prev_energy_kwh) / self.prev_energy_kwh * 100.0


def _f(v) -> float | None:
    return None if v is None else float(v)


def period_presets(now: datetime | None = None) -> dict[str, tuple[datetime, datetime, str]]:
    """Atalhos de período: nome → (início, fim exclusivo, granularidade sugerida)."""
    now = now or datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = today.replace(day=1)
    prev_month_end = month_start
    prev_month_start = (month_start - timedelta(days=1)).replace(day=1)
    year_start = today.replace(month=1, day=1)
    return {
        "Última hora": (now.replace(second=0, microsecond=0) - timedelta(hours=1),
                        now.replace(second=0, microsecond=0) + timedelta(minutes=1), "minute"),
        "Hoje": (today, today + timedelta(days=1), "hour"),
        "Ontem": (today - timedelta(days=1), today, "hour"),
        "Últimos 7 dias": (today - timedelta(days=6), today + timedelta(days=1), "day"),
        "Este mês": (month_start, today + timedelta(days=1), "day"),
        "Mês passado": (prev_month_start, prev_month_end, "day"),
        "Últimas 12 semanas": (truncate(today, "week") - timedelta(weeks=11), today + timedelta(days=1), "week"),
        "Este ano": (year_start, today + timedelta(days=1), "month"),
        "Últimos 5 anos": (year_start.replace(year=year_start.year - 4), today + timedelta(days=1), "year"),
    }
