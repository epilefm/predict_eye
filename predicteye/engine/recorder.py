"""Agrega as leituras e grava no banco em lotes, sem perder dados se o banco cair.

* Cada leitura ao vivo entra num acumulador por equipamento.
* A cada "intervalo de gravação" (padrão 1 min, alinhado no relógio) vira uma
  linha em pe_reading com médias, máximos e o consumo (Wh) daquela janela.
* O consumo também é somado por hora em pe_energy_hour (base dos relatórios).
* Se o banco estiver fora, tudo fica em memória e é gravado quando voltar.
  Um único lote por transação: ou grava tudo, ou nada (sem contar em dobro).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..db.database import explain_db_error
from ..db.repo import Repository
from .energy import EnergyTracker

log = logging.getLogger(__name__)

MAX_READINGS = 300_000
MAX_EVENTS = 20_000
MAX_COMMANDS = 20_000


@dataclass
class _Window:
    start: datetime
    n: int = 0
    sums: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    power_max: float | None = None
    temp_max: float | None = None
    energy_wh: float = 0.0
    counter: float | None = None
    relay: bool | None = None

    def add(self, key: str, value):
        if value is None:
            return
        self.sums[key] = self.sums.get(key, 0.0) + float(value)
        self.counts[key] = self.counts.get(key, 0) + 1

    def avg(self, key: str):
        n = self.counts.get(key)
        return self.sums[key] / n if n else None


def _floor(ts: datetime, interval_s: int) -> datetime:
    epoch = datetime(2000, 1, 3)  # uma segunda-feira, para alinhar janelas longas
    secs = int((ts - epoch).total_seconds())
    return epoch + timedelta(seconds=secs - secs % interval_s)


class Recorder:
    def __init__(self, repo: Repository, store_interval_s: int = 60, poll_interval_s: int = 5):
        self.repo = repo
        self.store_interval_s = store_interval_s
        self.poll_interval_s = poll_interval_s
        self._lock = threading.Lock()
        self._windows: dict[int, _Window] = {}
        self._trackers: dict[int, EnergyTracker] = {}
        self._last_sample_ts: dict[int, datetime] = {}
        self._readings: deque[dict] = deque()
        self._hours: dict[tuple[int, datetime], dict] = {}
        self._events: deque[dict] = deque()
        self._commands: deque[dict] = deque()
        self._live: list[dict] = []
        self._masters: list[dict] = []
        self.dropped = 0
        self.db_ok = True
        self.db_error = ""
        self.last_flush_ok: datetime | None = None
        self._fail_streak = 0
        self._next_try = 0.0
        self._db_down_since: datetime | None = None

    def configure(self, store_interval_s: int, poll_interval_s: int) -> None:
        with self._lock:
            self.store_interval_s = max(10, int(store_interval_s))
            self.poll_interval_s = max(1, int(poll_interval_s))

    # -- entradas -----------------------------------------------------------

    def add_sample(self, eq_id: int, s: dict) -> None:
        ts: datetime = s["ts"]
        with self._lock:
            tracker = self._trackers.setdefault(eq_id, EnergyTracker(max_gap_s=max(120, self.poll_interval_s * 6)))
            was_stuck = tracker.counter_stuck
            delta_wh = tracker.update(ts, s.get("power_w"), s.get("energy_kwh"))
            if tracker.counter_stuck and not was_stuck:
                log.warning("Equipamento %s: o contador de energia ficou parado em %s enquanto a potência mostrava "
                            "consumo. O consumo passa a ser calculado pela potência. Confira o endereço da energia "
                            "no perfil (Diagnóstico → Descobrir mapa).", eq_id, s.get("energy_kwh"))
            prev_ts = self._last_sample_ts.get(eq_id)
            self._last_sample_ts[eq_id] = ts

            w = self._windows.get(eq_id)
            ws = _floor(ts, self.store_interval_s)
            if w is not None and w.start != ws:
                self._close_window(eq_id, w)
                w = None
            if w is None:
                w = self._windows[eq_id] = _Window(ws)
            w.n += 1
            for key in ("voltage_v", "current_a", "power_w", "temp_c", "pf"):
                w.add(key, s.get(key))
            p, t = s.get("power_w"), s.get("temp_c")
            if p is not None:
                w.power_max = p if w.power_max is None else max(w.power_max, p)
            if t is not None:
                w.temp_max = t if w.temp_max is None else max(w.temp_max, t)
            w.energy_wh += delta_wh
            if s.get("energy_kwh") is not None:
                w.counter = s["energy_kwh"]
            if s.get("relay_on") is not None:
                w.relay = bool(s["relay_on"])

            hour = ts.replace(minute=0, second=0, microsecond=0)
            h = self._hours.setdefault((eq_id, hour), {
                "equipment_id": eq_id, "hour_start": hour, "energy_wh": 0.0, "power_sum_w": 0.0, "power_n": 0,
                "power_max_w": None, "temp_sum_c": 0.0, "temp_n": 0, "temp_max_c": None, "current_max_a": None,
                "on_seconds": 0})
            h["energy_wh"] += delta_wh
            if p is not None:
                h["power_sum_w"] += p
                h["power_n"] += 1
                h["power_max_w"] = p if h["power_max_w"] is None else max(h["power_max_w"], p)
            if t is not None:
                h["temp_sum_c"] += t
                h["temp_n"] += 1
                h["temp_max_c"] = t if h["temp_max_c"] is None else max(h["temp_max_c"], t)
            a = s.get("current_a")
            if a is not None:
                h["current_max_a"] = a if h["current_max_a"] is None else max(h["current_max_a"], a)
            if s.get("relay_on") and prev_ts is not None:
                gap = (ts - prev_ts).total_seconds()
                if 0 < gap <= self.poll_interval_s * 4:
                    h["on_seconds"] += int(round(gap))

    def mark_offline(self, eq_id: int) -> None:
        with self._lock:
            tr = self._trackers.get(eq_id)
            if tr:
                tr.mark_offline()
            self._last_sample_ts.pop(eq_id, None)

    def add_event(self, level: str, kind: str, message: str, equipment_id: int | None = None,
                  master_id: int | None = None) -> None:
        with self._lock:
            if len(self._events) >= MAX_EVENTS:
                self._events.popleft()
                self.dropped += 1
            self._events.append({"ts": datetime.now().replace(microsecond=0), "level": level, "kind": kind,
                                 "message": message, "equipment_id": equipment_id, "master_id": master_id})

    def add_command(self, row: dict) -> None:
        with self._lock:
            if len(self._commands) >= MAX_COMMANDS:
                self._commands.popleft()
            self._commands.append(row)

    def set_live(self, equipment_rows: list[dict], master_rows: list[dict]) -> None:
        with self._lock:
            self._live = equipment_rows
            self._masters = master_rows

    # -- janelas ------------------------------------------------------------

    def _close_window(self, eq_id: int, w: _Window) -> None:
        if w.n == 0:
            return
        if len(self._readings) >= MAX_READINGS:
            self._readings.popleft()
            self.dropped += 1
        self._readings.append({
            "equipment_id": eq_id, "ts": w.start,
            "voltage_v": _r(w.avg("voltage_v")), "current_a": _r(w.avg("current_a"), 3),
            "power_w": _r(w.avg("power_w")), "power_max_w": _r(w.power_max),
            "energy_wh": round(w.energy_wh, 3), "energy_kwh": w.counter,
            "temp_c": _r(w.avg("temp_c")), "temp_max_c": _r(w.temp_max),
            "pf": _r(w.avg("pf"), 3), "relay_on": w.relay, "samples": w.n,
        })

    def close_due_windows(self, now: datetime | None = None) -> None:
        """Fecha janelas cujo período já terminou (ex.: equipamento ficou offline)."""
        now = now or datetime.now()
        with self._lock:
            for eq_id, w in list(self._windows.items()):
                if now >= w.start + timedelta(seconds=self.store_interval_s + self.poll_interval_s * 2):
                    self._close_window(eq_id, w)
                    del self._windows[eq_id]

    def close_all_windows(self) -> None:
        with self._lock:
            for eq_id, w in list(self._windows.items()):
                self._close_window(eq_id, w)
            self._windows.clear()

    # -- gravação -----------------------------------------------------------

    @property
    def pending_counts(self) -> dict:
        with self._lock:
            return {"readings": len(self._readings), "events": len(self._events),
                    "commands": len(self._commands), "hours": len(self._hours)}

    def flush(self, force: bool = False) -> bool:
        if not force and time.monotonic() < self._next_try:
            return False
        with self._lock:
            readings = list(self._readings)
            hours = [dict(h) for h in self._hours.values()]
            hour_keys = list(self._hours.keys())
            events = list(self._events)
            commands = list(self._commands)
            live, masters = self._live, self._masters
            self._live, self._masters = [], []
        if not (readings or hours or events or commands or live or masters):
            return True
        try:
            self.repo.write_batch(readings, hours, live, masters, events, commands)
        except Exception as exc:  # banco fora, timeout, deadlock...
            self._fail_streak += 1
            self._next_try = time.monotonic() + min(60.0, 2.0 * self._fail_streak)
            if self.db_ok:
                log.error("Falha ao gravar no banco: %s", exc)
                self._db_down_since = datetime.now()
            self.db_ok = False
            self.db_error = explain_db_error(exc)
            with self._lock:  # devolve o estado ao vivo que não foi gravado (se nada mais novo chegou)
                if not self._live:
                    self._live = live
                if not self._masters:
                    self._masters = masters
            return False
        with self._lock:
            # Só este método remove do início das filas; o que foi descartado por
            # excesso (popleft em add_*) já saiu, então removemos no máximo o enviado.
            for q, sent in ((self._readings, readings), (self._events, events), (self._commands, commands)):
                for item in sent:
                    if q and q[0] is item:
                        q.popleft()
            for key, sent in zip(hour_keys, hours):
                cur = self._hours.get(key)
                if cur is None:
                    continue
                # Subtrai o que foi gravado; o que chegou durante a gravação continua pendente.
                rest = {
                    "energy_wh": cur["energy_wh"] - sent["energy_wh"],
                    "power_sum_w": cur["power_sum_w"] - sent["power_sum_w"],
                    "power_n": cur["power_n"] - sent["power_n"],
                    "temp_sum_c": cur["temp_sum_c"] - sent["temp_sum_c"],
                    "temp_n": cur["temp_n"] - sent["temp_n"],
                    "on_seconds": cur["on_seconds"] - sent["on_seconds"],
                }
                if rest["power_n"] == 0 and rest["temp_n"] == 0 and abs(rest["energy_wh"]) < 1e-9 \
                        and rest["on_seconds"] == 0:
                    del self._hours[key]
                else:
                    cur.update(rest)
            if self._db_down_since is not None:
                downtime = datetime.now() - self._db_down_since
                msg = (f"Conexão com o banco restabelecida após {int(downtime.total_seconds())} s. "
                       f"Os dados guardados em memória foram gravados.")
                if self.dropped:
                    msg += f" {self.dropped} registro(s) mais antigos foram descartados por falta de espaço."
                self._events.append({"ts": datetime.now().replace(microsecond=0), "level": "warning" if self.dropped
                                     else "info", "kind": "system", "message": msg,
                                     "equipment_id": None, "master_id": None})
                self._db_down_since = None
                self.dropped = 0
        self.db_ok = True
        self.db_error = ""
        self._fail_streak = 0
        self._next_try = 0.0
        self.last_flush_ok = datetime.now()
        return True


def _r(v, nd: int = 2):
    return None if v is None else round(float(v), nd)
