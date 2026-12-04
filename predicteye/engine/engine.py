"""Motor de coleta: o "gathering" do sistema, feito do jeito certo.

Roda dentro do app (com a janela ou na bandeja) ou sozinho como serviço
(`python -m predicteye --servico`). Só UM motor fala com os módulos por vez:
a exclusividade é garantida por um registro no banco (pe_engine) renovado a
cada 5 s. Telas abertas em outros PCs viram "clientes" e mandam comandos pela
tabela pe_command.
"""

from __future__ import annotations

import logging
import os
import queue
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta

from sqlalchemy.engine import Engine as SAEngine

from .. import __version__
from ..db.database import explain_db_error
from ..db.repo import Repository
from ..device.profile import Profile, default_wyes_profile
from ..model import ACTIONS, Equipment, Line, Master, Schedule, Settings
from .recorder import Recorder
from .scheduler import ScheduleRunner
from .state import StateStore
from .worker import CommandRequest, MasterWorker

log = logging.getLogger(__name__)

LEASE_STALE_S = 30


class CollectorEngine:
    def __init__(self, db: SAEngine, mode: str = "app", requested_by: str = ""):
        self.repo = Repository(db)
        self.mode = mode
        self.host = socket.gethostname()
        self.pid = os.getpid()
        self.token = uuid.uuid4().hex
        self.user = requested_by or _windows_user()
        self.recorder = Recorder(self.repo)
        self.state = StateStore(self._event)
        self.scheduler = ScheduleRunner(self.repo, self._submit_group, self._sched_event)
        self.auto_schedule = True   # testes que controlam o relógio desligam o agendador automático
        self.workers: dict[int, MasterWorker] = {}
        self.settings = Settings()
        self.lines: list[Line] = []
        self.masters: list[Master] = []
        self.equipment: list[Equipment] = []
        self.profiles: dict[int, Profile] = {}
        self.schedules: list[Schedule] = []
        self._eq_by_id: dict[int, Equipment] = {}
        self._config_rev = -1
        self._cmd_queue: "queue.Queue[CommandRequest]" = queue.Queue()
        self._queued_keys: set[tuple[int, str]] = set()
        self._queued_lock = threading.Lock()
        self._recent_results: list[dict] = []
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.running = False
        self.lease_lost = False
        self.started_at: datetime | None = None
        self.last_error = ""
        self._paused_masters: set[int] = set()

    # =====================================================================
    # Ciclo de vida
    # =====================================================================

    def start(self) -> tuple[bool, str]:
        try:
            ok, holder = self.repo.acquire_lease(self.host, self.pid, self.token, self.mode, __version__, LEASE_STALE_S)
        except Exception as exc:
            return False, f"Banco indisponível: {explain_db_error(exc)}"
        if not ok:
            if holder:
                return False, (f"A coleta já está rodando em {holder['host']} (modo {holder['mode']}, "
                               f"processo {holder['pid']}). Esta tela fica como visualização e controle.")
            return False, "Outro computador assumiu a coleta neste instante. Tente de novo."
        try:
            self._load_config(force=True)
        except Exception as exc:
            self.repo.release_lease(self.token)
            return False, f"Não foi possível ler o cadastro: {explain_db_error(exc)}"
        self._stop.clear()
        self.running = True
        self.lease_lost = False
        self.started_at = datetime.now()
        self._event("info", "system", f"Coleta iniciada em {self.host} ({'serviço' if self.mode == 'service' else 'app'}).")
        for target, name in ((self._housekeeping_loop, "housekeeping"), (self._dispatch_loop, "dispatcher"),
                             (self._scheduler_loop, "agendador")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        return True, "Coleta iniciada neste computador."

    def stop(self, reason: str = "") -> None:
        if not self.running:
            return
        self.running = False
        self._stop.set()
        for w in list(self.workers.values()):
            w.stop()
        for w in list(self.workers.values()):
            w.join(5)
        self.workers.clear()
        for t in self._threads:
            t.join(5)
        self._threads.clear()
        self.recorder.close_all_windows()
        self._event("info", "system", f"Coleta encerrada em {self.host}. {reason}".strip())
        self._publish_live()
        for _ in range(3):
            if self.recorder.flush(force=True):
                break
            time.sleep(0.5)
        try:
            self.repo.release_lease(self.token)
        except Exception:
            pass

    # =====================================================================
    # Configuração (cadastro) — recarrega sozinho quando muda no banco
    # =====================================================================

    def _load_config(self, force: bool = False) -> bool:
        rev = self.repo.config_rev()
        if not force and rev == self._config_rev:
            return False
        settings = self.repo.get_settings()
        lines = self.repo.list_lines()
        masters = self.repo.list_masters()
        equipment = self.repo.list_equipment()
        profiles = dict(self.repo.list_profiles())
        schedules = self.repo.list_schedules()
        self.settings, self.lines, self.masters, self.equipment = settings, lines, masters, equipment
        self.profiles, self.schedules = profiles, schedules
        self._eq_by_id = {e.id: e for e in equipment}
        self.recorder.configure(settings.store_interval_s, settings.poll_interval_s)
        self.state.set_topology(lines, masters, equipment, settings)
        self.scheduler.configure(schedules, equipment, settings)
        self._sync_workers()
        self._config_rev = rev
        log.info("Configuração carregada (rev %s): %d masters, %d equipamentos, %d agendamentos",
                 rev, len(masters), len(equipment), len(schedules))
        return True

    def _profile_for(self, m: Master) -> Profile:
        if m.profile_id in self.profiles:
            return self.profiles[m.profile_id]
        if self.profiles:
            return next(iter(self.profiles.values()))
        return default_wyes_profile()

    def _sync_workers(self) -> None:
        wanted = {m.id: m for m in self.masters if m.enabled}
        for mid in list(self.workers):
            if mid not in wanted:
                self.workers.pop(mid).stop()
        for mid, m in wanted.items():
            eqs = [e for e in self.equipment if e.master_id == mid]
            profile = self._profile_for(m)
            w = self.workers.get(mid)
            if w is None or not w.is_alive():
                w = MasterWorker(m, profile, eqs, self.settings, self._sink)
                if mid in self._paused_masters:
                    w.set_paused(True)
                self.workers[mid] = w
                w.start()
            else:
                w.update_config(m, profile, eqs, self.settings)

    def _revive_workers(self) -> None:
        """Vigia: recria a coleta de qualquer master cuja thread tenha parado."""
        dead = [mid for mid, w in self.workers.items() if not w.is_alive() and not self._stop.is_set()]
        if dead:
            log.warning("Coleta de %d master(s) tinha parado; reiniciando.", len(dead))
            self._sync_workers()

    def reload_now(self) -> None:
        self._config_rev = -1

    # =====================================================================
    # Entrada dos workers
    # =====================================================================

    def _sink(self, kind: str, ident: int, data: dict) -> None:
        if kind == "sample":
            self.state.on_sample(ident, data)
            self.recorder.add_sample(ident, data)
        elif kind == "eq_comm":
            self.state.on_eq_comm(ident, data)
            if data.get("state") == "offline":
                self.recorder.mark_offline(ident)
        elif kind == "master":
            self.state.on_master(ident, data)

    def _event(self, level: str, kind: str, message: str, equipment_id: int | None = None,
               master_id: int | None = None) -> None:
        log.log(logging.WARNING if level in ("warning", "alarm", "error") else logging.INFO, "%s", message)
        self.recorder.add_event(level, kind, message, equipment_id, master_id)

    def _sched_event(self, level: str, kind: str, message: str) -> None:
        self._event(level, kind, message)

    # =====================================================================
    # Comandos
    # =====================================================================

    def request_command(self, equipment_ids: list[int], action: str, source: str = "manual",
                        origin: str = "", requested_by: str = "") -> list[CommandRequest]:
        """Enfileira comandos (em grupo, executados um a um com pausa entre eles)."""
        if action not in ACTIONS:
            raise ValueError("Ação inválida")
        batch = uuid.uuid4().hex if len(equipment_ids) > 1 else None
        reqs = []
        for eq_id in equipment_ids:
            req = CommandRequest(eq_id, action, source, origin, requested_by or self.user, batch=batch)
            reqs.append(req)
            self._enqueue(req)
        return reqs

    def _submit_group(self, equipment_ids: list[int], action: str, source: str, origin: str) -> list[CommandRequest]:
        return self.request_command(equipment_ids, action, source, origin, requested_by="Agendador")

    def _enqueue(self, req: CommandRequest) -> None:
        key = (req.equipment_id, req.action)
        if not self.running:
            req.finish(False, "A coleta não está rodando neste computador.")
            self._record_command(req)
            return
        if not self.settings.commands_enabled:
            req.finish(False, "Comandos de ligar/desligar estão desativados nas Configurações.")
            self._record_command(req)
            return
        with self._queued_lock:
            if key in self._queued_keys:
                req.finish(False, "Já existe um comando igual aguardando na fila.")
                self._record_command(req)
                return
            self._queued_keys.add(key)
        self._cmd_queue.put(req)

    def _dispatch_loop(self) -> None:
        last_batch: str | None = None
        while not self._stop.is_set():
            try:
                req = self._cmd_queue.get(timeout=0.3)
            except queue.Empty:
                last_batch = None
                continue
            try:
                if req.batch and req.batch == last_batch and self.settings.group_delay_ms:
                    # Pausa entre equipamentos do mesmo grupo: evita pico de partida na rede elétrica.
                    if self._stop.wait(self.settings.group_delay_ms / 1000.0):
                        req.finish(False, "Coleta encerrada antes da execução.")
                        continue
                last_batch = req.batch
                self._execute(req)
            finally:
                with self._queued_lock:
                    self._queued_keys.discard((req.equipment_id, req.action))
                self._record_command(req)

    def _execute(self, req: CommandRequest) -> None:
        if not self.settings.commands_enabled:
            req.finish(False, "Comandos de ligar/desligar estão desativados nas Configurações.")
            return
        eq = self._eq_by_id.get(req.equipment_id)
        if eq is None:
            req.finish(False, "Equipamento não encontrado no cadastro.")
            return
        if not eq.enabled:
            req.finish(False, "Equipamento com monitoramento desativado no cadastro.")
            return
        worker = self.workers.get(eq.master_id)
        if worker is None:
            req.finish(False, "O master deste equipamento está desativado ou não existe.")
            return
        worker.submit(req)
        if not req.done.wait(30):
            req.finish(False, "Sem resposta do coletor em 30 s (master travado ou rede muito lenta).")

    def _record_command(self, req: CommandRequest) -> None:
        if not req.done.is_set():
            return
        label = self.state.eq_label(req.equipment_id)
        verb = ACTIONS.get(req.action, req.action).lower()
        who = req.requested_by or "?"
        src = {"manual": "manual", "schedule": "agendamento", "revert": "retorno automático",
               "remote": "tela remota"}.get(req.source, req.source)
        if req.ok:
            self._event("info", "command", f"{label}: {verb} — {req.message} ({src}, {who}).", req.equipment_id)
        else:
            self._event("error", "command", f"{label}: falha ao {verb} — {req.message} ({src}, {who}).",
                        req.equipment_id)
        result = {"equipment_id": req.equipment_id, "action": req.action, "ok": req.ok, "message": req.message,
                  "at": req.executed_at, "source": req.source}
        self._recent_results = (self._recent_results + [result])[-50:]
        if req.db_id:
            for _ in range(3):
                try:
                    self.repo.finish_command(req.db_id, req.ok, req.message)
                    return
                except Exception:
                    time.sleep(0.5)
            return
        self.recorder.add_command({
            "equipment_id": req.equipment_id, "action": req.action, "source": req.source, "origin": req.origin[:200],
            "requested_by": who[:120], "requested_at": req.requested_at, "status": "ok" if req.ok else "failed",
            "result": req.message[:400], "executed_at": req.executed_at})

    def pause_master(self, master_id: int, paused: bool) -> None:
        if paused:
            self._paused_masters.add(master_id)
        else:
            self._paused_masters.discard(master_id)
        w = self.workers.get(master_id)
        if w:
            w.set_paused(paused)

    # =====================================================================
    # Rotina de manutenção (heartbeat, recarga, comandos remotos, agendador)
    # =====================================================================

    def _scheduler_loop(self) -> None:
        """Agendamentos numa linha própria: banco lento ou fora do ar na gravação das leituras não
        atrasa um desligamento programado."""
        while True:
            if self.auto_schedule:
                self._safe(self.scheduler.tick)
            if self._stop.wait(5.0):
                break

    def _housekeeping_loop(self) -> None:
        next_beat = next_cfg = next_remote = next_live = next_flush = next_watch = 0.0
        next_purge = time.monotonic() + 60
        while not self._stop.wait(0.2):
            now = time.monotonic()
            try:
                if now >= next_beat:
                    next_beat = now + 5
                    self._heartbeat()
                    if not self.running:
                        return
                if now >= next_cfg:
                    next_cfg = now + 3
                    self._safe(self._load_config)
                if now >= next_remote:
                    next_remote = now + 1
                    self._safe(self._claim_remote)
                if now >= next_live:
                    next_live = now + 5
                    self.recorder.close_due_windows()
                    self._publish_live()
                if now >= next_flush:
                    next_flush = now + 2
                    self.recorder.flush()
                if now >= next_watch:
                    next_watch = now + 15
                    self._safe(self._revive_workers)
                if now >= next_purge:
                    next_purge = now + 6 * 3600
                    self._safe(lambda: self.repo.purge_old(self.settings.retention_days))
            except Exception:
                log.exception("Erro na rotina de manutenção do coletor")

    def _safe(self, fn) -> None:
        try:
            fn()
            self.last_error = ""
        except Exception as exc:
            self.last_error = explain_db_error(exc)
            log.debug("Operação adiada (banco?): %s", exc)

    def _heartbeat(self) -> None:
        try:
            still_mine = self.repo.heartbeat(self.token)
        except Exception as exc:
            # Banco fora: continua coletando e guardando em memória.
            self.last_error = explain_db_error(exc)
            return
        if not still_mine:
            self.lease_lost = True
            log.error("Outro computador assumiu a coleta. Parando este coletor.")
            self._event("warning", "system",
                        f"A coleta em {self.host} foi encerrada porque outro computador assumiu.")
            threading.Thread(target=self.stop, kwargs={"reason": "Outro coletor assumiu."}, daemon=True).start()

    def _claim_remote(self) -> None:
        for row in self.repo.claim_pending_commands():
            req = CommandRequest(row["equipment_id"], row["action"], "remote", row.get("origin") or "",
                                 row.get("requested_by") or "", row.get("requested_at") or datetime.now(),
                                 db_id=row["id"])
            if not self.running:
                req.finish(False, "Coleta parando.")
                self._record_command(req)
                continue
            self._enqueue(req)

    def _publish_live(self) -> None:
        eqs, ms = self.state.copy()
        now = datetime.now().replace(microsecond=0)
        live = [{
            "equipment_id": eid, "ts": now, "state": st["state"], "relay_on": st["relay_on"],
            "voltage_v": st["voltage_v"], "current_a": st["current_a"], "power_w": st["power_w"],
            "energy_kwh": st["energy_kwh"], "temp_c": st["temp_c"], "pf": st["pf"],
            "alarms": ",".join(st["alarms"] + (["relay_mismatch"] if st.get("relay_mismatch") else []))[:400],
            "error": (st["error"] or "")[:400],
            "last_ok_at": st["last_ok_at"].replace(microsecond=0) if st["last_ok_at"] else None,
        } for eid, st in eqs.items()]
        masters = [{
            "master_id": mid, "ts": now, "state": st["state"], "latency_ms": st["latency_ms"],
            "slaves_online": st["slaves_online"], "slaves_total": st["slaves_total"],
            "error": (st["error"] or "")[:400],
            "last_ok_at": st["last_ok_at"].replace(microsecond=0) if st["last_ok_at"] else None,
        } for mid, st in ms.items()]
        self.recorder.set_live(live, masters)

    # =====================================================================
    # Para a interface
    # =====================================================================

    def snapshot(self) -> dict:
        eqs, ms = self.state.copy()
        for mid in self._paused_masters:
            if mid in ms:
                ms[mid]["state"] = "paused"
        counts = self.recorder.pending_counts
        return {
            "ts": datetime.now(),
            "source": "local",
            "engine": {
                "running": self.running,
                "host": self.host,
                "mode": self.mode,
                "started_at": self.started_at,
                "db_ok": self.recorder.db_ok and not self.last_error,
                "db_error": self.recorder.db_error or self.last_error,
                "buffered": counts["readings"] + counts["events"] + counts["commands"],
                "queue": self._cmd_queue.qsize(),
                "lease_lost": self.lease_lost,
                "schedules_paused": self.settings.schedules_paused,
                "commands_enabled": self.settings.commands_enabled,
                "alive": self.running,
            },
            "masters": ms,
            "equipment": eqs,
            "results": list(self._recent_results),
        }


def _windows_user() -> str:
    try:
        import getpass

        return f"{getpass.getuser()}@{socket.gethostname()}"
    except Exception:
        return socket.gethostname()
