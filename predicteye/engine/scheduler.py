"""Execução dos agendamentos no tempo real (usa a lógica pura de schedule.py)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Callable

from ..db.repo import Repository
from ..model import ACTIONS, Equipment, Schedule, Settings
from .schedule import describe_rule, opposite, resolve_targets, runs_between

log = logging.getLogger(__name__)

CURSOR_KEY = "scheduler.cursor"

# submit(equipment_ids, action, source, origin) → None
Submit = Callable[[list[int], str, str, str], None]
EventFn = Callable[[str, str, str], None]  # level, kind, message


class ScheduleRunner:
    def __init__(self, repo: Repository, submit: Submit, event: EventFn):
        self.repo = repo
        self.submit = submit
        self.event = event
        self.schedules: list[Schedule] = []
        self.equipment: list[Equipment] = []
        self.settings = Settings()
        self.cursor: datetime | None = None
        self._cursor_loaded = False
        self._unsaved_pending: list[dict] = []
        self._memory_pending: list[dict] = []   # usado quando o banco está fora
        self._handled_ids: set[int] = set()      # evita repetir se não deu para marcar no banco

    def configure(self, schedules: list[Schedule], equipment: list[Equipment], settings: Settings) -> None:
        self.schedules = schedules
        self.equipment = equipment
        self.settings = settings

    def _targets(self, sc: Schedule) -> list[int]:
        allowed = {e.id for e in self.equipment if e.enabled and e.controllable}
        return [i for i in resolve_targets(sc.targets, self.equipment) if i in allowed]

    def _load_cursor(self, now: datetime) -> None:
        if self._cursor_loaded:
            return
        try:
            raw = self.repo.get_value(CURSOR_KEY)
            self.cursor = datetime.fromisoformat(raw) if raw else None
        except Exception:
            self.cursor = None
        self._cursor_loaded = True

    def _save_cursor(self) -> None:
        try:
            self.repo.set_value(CURSOR_KEY, self.cursor.isoformat(timespec="seconds") if self.cursor else None)
        except Exception as exc:
            log.debug("Cursor do agendador não salvo (banco fora?): %s", exc)

    def tick(self, now: datetime | None = None) -> None:
        now = (now or datetime.now()).replace(microsecond=0)
        self._load_cursor(now)
        if self.cursor is None:
            self.cursor = now
            self._save_cursor()
            return
        if now < self.cursor - timedelta(seconds=90):
            # Relógio do PC voltou (ajuste de hora). Não repete o que já foi executado.
            self.event("warning", "schedule",
                       f"O relógio do computador voltou de {self.cursor:%d/%m %H:%M} para {now:%d/%m %H:%M}. "
                       "Agendamentos desse intervalo não serão repetidos.")
            self.cursor = now
            self._save_cursor()
            return
        if now <= self.cursor:
            return

        paused = self.settings.schedules_paused
        grace = timedelta(minutes=self.settings.misfire_grace_min)
        for run in runs_between(self.schedules, self.cursor, now, include_reverts=False):
            sc, rule = run.schedule, run.rule
            what = describe_rule(rule)
            if paused:
                self.event("info", "schedule", f"Agendamento '{sc.name}' não executado (agendamentos pausados): {what}.")
                continue
            if now - run.when > grace:
                self.event("warning", "schedule",
                           f"Agendamento '{sc.name}' das {run.when:%d/%m %H:%M} não foi executado: o coletor "
                           f"estava parado e o atraso passou da tolerância de {self.settings.misfire_grace_min} min.")
                continue
            ids = self._targets(sc)
            if not ids:
                self.event("warning", "schedule", f"Agendamento '{sc.name}': nenhum equipamento ativo nos alvos.")
                continue
            origin = f"Agendamento '{sc.name}'"
            self.submit(ids, rule.action, "schedule", origin)
            self.event("info", "schedule",
                       f"Agendamento '{sc.name}': {ACTIONS[rule.action].lower()} {len(ids)} equipamento(s) "
                       f"({run.when:%H:%M}).")
            if rule.revert_after_min:
                due = run.when + timedelta(minutes=rule.revert_after_min)
                self._unsaved_pending.extend({
                    "equipment_id": i, "action": opposite(rule.action), "due_at": due,
                    "origin": f"{origin} (retorno automático)", "schedule_id": sc.id} for i in ids)
        self.cursor = now
        self._save_cursor()
        self._persist_pending()
        self._run_pending(now)

    def _persist_pending(self) -> None:
        if not self._unsaved_pending:
            return
        rows = self._unsaved_pending
        try:
            self.repo.add_pending_actions(rows)
            self._unsaved_pending = []
        except Exception as exc:
            log.warning("Ações pendentes guardadas em memória (banco fora): %s", exc)
            self._memory_pending.extend(rows)
            self._unsaved_pending = []

    def _run_pending(self, now: datetime) -> None:
        try:
            pending = self.repo.list_pending_actions()
            db_ok = True
        except Exception:
            pending = []
            db_ok = False
        if db_ok and self._memory_pending:
            try:
                self.repo.add_pending_actions(self._memory_pending)
                self._memory_pending = []
                pending = self.repo.list_pending_actions()
            except Exception:
                pass
        due = [p for p in pending if p["due_at"] <= now and p["id"] not in self._handled_ids]
        due += [dict(p, id=None) for p in self._memory_pending if p["due_at"] <= now]
        if not due:
            return
        self._memory_pending = [p for p in self._memory_pending if p["due_at"] > now]
        allowed = {e.id for e in self.equipment if e.enabled and e.controllable}
        late_limit = timedelta(hours=self.settings.revert_grace_h)
        groups: dict[tuple[str, str], list[int]] = {}
        for p in due:
            status = "done"
            if self.settings.schedules_paused:
                status = "skipped"
                self.event("info", "schedule", f"Retorno automático não executado (agendamentos pausados): "
                                               f"{p['origin']}.")
            elif now - p["due_at"] > late_limit:
                status = "expired"
                self.event("warning", "schedule",
                           f"Retorno automático das {p['due_at']:%d/%m %H:%M} não executado: atraso maior que "
                           f"{self.settings.revert_grace_h} h. {p['origin']}.")
            elif p["equipment_id"] not in allowed:
                status = "skipped"
            else:
                groups.setdefault((p["action"], p["origin"]), []).append(p["equipment_id"])
            if p.get("id"):
                self._handled_ids.add(p["id"])
                try:
                    self.repo.set_pending_status(p["id"], status)
                except Exception:
                    pass
        for (action, origin), ids in groups.items():
            self.submit(ids, action, "revert", origin)
            self.event("info", "schedule", f"{origin}: {ACTIONS[action].lower()} {len(ids)} equipamento(s).")
