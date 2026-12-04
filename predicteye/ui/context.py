"""Estado compartilhado da interface: banco, motor (local ou remoto), cadastro e ao vivo."""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from datetime import datetime

from PySide6.QtCore import QObject, QTimer, Signal

from ..config import LocalConfig
from ..db.reports import Reports
from ..db.repo import Repository
from ..device.profile import Profile
from ..engine.engine import CollectorEngine
from ..engine.state import consuming
from ..model import Equipment, Line, Master, Settings
from .tasks import run_bg

log = logging.getLogger(__name__)


class Topology:
    def __init__(self):
        self.lines: list[Line] = []
        self.masters: list[Master] = []
        self.equipment: list[Equipment] = []
        self.profiles: list[tuple[int, Profile]] = []
        self.rev = -1

    def line_name(self, line_id: int | None) -> str:
        for ln in self.lines:
            if ln.id == line_id:
                return ln.name
        return "Sem linha"

    def master(self, master_id: int | None) -> Master | None:
        return next((m for m in self.masters if m.id == master_id), None)

    def eq(self, eq_id: int | None) -> Equipment | None:
        return next((e for e in self.equipment if e.id == eq_id), None)

    def profile(self, profile_id: int | None) -> Profile | None:
        for pid, p in self.profiles:
            if pid == profile_id:
                return p
        return self.profiles[0][1] if self.profiles else None


class AppContext(QObject):
    topology_changed = Signal()
    snapshot_updated = Signal(dict)
    settings_changed = Signal()
    notify = Signal(str, str)          # texto, tom (para toast/bandeja)

    def __init__(self, cfg: LocalConfig, db, engine: CollectorEngine | None, demo: bool = False):
        super().__init__()
        self.cfg = cfg
        self.db = db
        self.repo = Repository(db)
        self.reports = Reports(db)
        self.engine = engine
        self.demo = demo
        self.topo = Topology()
        self.settings = Settings()
        self.snapshot: dict = {"equipment": {}, "masters": {}, "engine": {}}
        self.history: dict[int, dict[str, deque]] = defaultdict(lambda: {"power": deque(maxlen=180),
                                                                         "temp": deque(maxlen=180)})
        self.busy: dict[int, float] = {}     # equipamentos com comando em andamento
        self._snap_inflight = False
        self._topo_inflight = False
        self._prev_states: dict[int, str] = {}
        self._prev_master: dict[int, str] = {}
        self._prev_alarms: dict[int, tuple] = {}
        self._first_snapshot = True
        self.remote_info: dict | None = None
        self.snap_timer = QTimer(self)
        self.snap_timer.timeout.connect(self.poll_snapshot)
        self.topo_timer = QTimer(self)
        self.topo_timer.timeout.connect(self.poll_topology)

    # -- modo ------------------------------------------------------------

    @property
    def local(self) -> bool:
        return self.engine is not None and self.engine.running

    def start(self) -> None:
        self.reload_topology()
        self.snap_timer.start(1000 if self.local else 2000)
        self.topo_timer.start(4000)

    def set_engine(self, engine: CollectorEngine | None) -> None:
        self.engine = engine
        self.snap_timer.setInterval(1000 if self.local else 2000)

    # -- cadastro ---------------------------------------------------------

    def reload_topology(self) -> None:
        if self._topo_inflight:
            return
        self._topo_inflight = True

        def load():
            r = self.repo
            return (r.config_rev(), r.list_lines(), r.list_masters(), r.list_equipment(), r.list_profiles(),
                    r.get_settings())

        def done(res):
            self._topo_inflight = False
            rev, lines, masters, eqs, profiles, settings = res
            self.topo.rev, self.topo.lines, self.topo.masters = rev, lines, masters
            self.topo.equipment, self.topo.profiles = eqs, profiles
            self.settings = settings
            self.topology_changed.emit()
            self.settings_changed.emit()

        def fail(exc):
            self._topo_inflight = False
            log.warning("Falha ao carregar cadastro: %s", exc)

        run_bg(load, on_ok=done, on_err=fail)

    def poll_topology(self) -> None:
        if self._topo_inflight:
            return

        def done(rev):
            if rev != self.topo.rev:
                self.reload_topology()

        run_bg(self.repo.config_rev, on_ok=done, on_err=lambda e: None)

    # -- ao vivo ----------------------------------------------------------

    def poll_snapshot(self) -> None:
        if self.local:
            self._apply_snapshot(self.engine.snapshot())
            return
        if self._snap_inflight:
            return
        self._snap_inflight = True

        def load():
            snap = self.repo.live_snapshot()
            lease = self.repo.lease_info()
            return snap, lease

        def done(res):
            self._snap_inflight = False
            snap, lease = res
            alive = bool(lease and lease["age_s"] < 30)
            self.remote_info = lease
            for st in snap["equipment"].values():
                flags = [a for a in (st.get("alarms") or "").split(",") if a]
                st["relay_mismatch"] = "relay_mismatch" in flags
                st["alarms"] = [a for a in flags if a != "relay_mismatch"]
                st["consuming"] = consuming(st)
                if not alive:
                    # Coleta parada: não mostra "ligado" com dado velho.
                    when = st.get("ts")
                    st["state"] = "unknown"
                    st["alarms"] = []
                    st["error"] = "Coleta parada — último dado de " + (when.strftime("%d/%m %H:%M") if when else "?")
            if not alive:
                for st in snap["masters"].values():
                    st["state"] = "connecting"
                    st["error"] = "Coleta parada"
            snap["source"] = "remote"
            snap["engine"] = {
                "running": False, "alive": alive, "host": lease["host"] if lease else "",
                "mode": lease["mode"] if lease else "", "db_ok": True, "db_error": "",
                "schedules_paused": self.settings.schedules_paused,
                "commands_enabled": self.settings.commands_enabled, "buffered": 0, "queue": 0,
            }
            self._apply_snapshot(snap)

        def fail(exc):
            self._snap_inflight = False
            from .tasks import error_text

            snap = dict(self.snapshot)
            snap["engine"] = dict(snap.get("engine", {}), db_ok=False, db_error=error_text(exc), alive=False)
            self.snapshot = snap
            self.snapshot_updated.emit(snap)

        run_bg(load, on_ok=done, on_err=fail)

    def _apply_snapshot(self, snap: dict) -> None:
        for eq_id, st in snap.get("equipment", {}).items():
            h = self.history[eq_id]
            h["power"].append(st.get("power_w"))
            h["temp"].append(st.get("temp_c"))
        self._detect_changes(snap)
        self.snapshot = snap
        self.snapshot_updated.emit(snap)

    def _detect_changes(self, snap: dict) -> None:
        if not self.settings.notify_offline:
            self._first_snapshot = False
            return
        names = {e.id: e.name for e in self.topo.equipment}
        mnames = {m.id: m.name for m in self.topo.masters}
        went_off, alarms = [], []
        for eq_id, st in snap.get("equipment", {}).items():
            state = st.get("state")
            prev = self._prev_states.get(eq_id)
            if prev is not None and state == "offline" and prev not in ("offline", "disabled"):
                went_off.append(names.get(eq_id, f"#{eq_id}"))
            self._prev_states[eq_id] = state
            al = tuple(st.get("alarms") or [])
            pal = self._prev_alarms.get(eq_id, ())
            if al and set(al) - set(pal) and not self._first_snapshot:
                alarms.append(names.get(eq_id, f"#{eq_id}"))
            self._prev_alarms[eq_id] = al
        master_off = []
        for mid, st in snap.get("masters", {}).items():
            state = st.get("state")
            prev = self._prev_master.get(mid)
            if prev is not None and state == "offline" and prev != "offline":
                master_off.append(mnames.get(mid, f"#{mid}"))
            self._prev_master[mid] = state
        if not self._first_snapshot:
            if master_off:
                self.notify.emit(f"Master sem comunicação: {', '.join(master_off)}", "danger")
            elif went_off:
                extra = f" e mais {len(went_off) - 3}" if len(went_off) > 3 else ""
                self.notify.emit(f"Sem comunicação: {', '.join(went_off[:3])}{extra}", "danger")
            if alarms:
                self.notify.emit(f"Alarme em: {', '.join(alarms[:3])}", "danger")
        self._first_snapshot = False

    # -- comandos ---------------------------------------------------------

    def send_command(self, eq_ids: list[int], action: str, on_done=None) -> None:
        """Liga/desliga. Local: direto no motor. Remoto: pela fila do banco."""
        now = time.monotonic()
        for i in eq_ids:
            self.busy[i] = now
        engine = self.engine if self.local else None
        repo = self.repo

        def work():
            results = []
            if engine is not None:
                reqs = engine.request_command(eq_ids, action, "manual")
                deadline = time.monotonic() + 30 + len(eq_ids) * 5
                for r in reqs:
                    r.done.wait(max(0.1, deadline - time.monotonic()))
                    results.append((r.equipment_id, r.done.is_set() and r.ok, r.message or "Sem resposta"))
                return results
            from ..engine.engine import _windows_user

            user = _windows_user()
            ids = [(i, repo.insert_command(i, action, "remote", user, "Tela remota")) for i in eq_ids]
            deadline = time.monotonic() + 30 + len(eq_ids) * 5
            pending = dict(ids)
            final: dict[int, tuple[bool, str]] = {}
            while pending and time.monotonic() < deadline:
                try:
                    rows = repo.get_commands(list(pending.values()))   # uma consulta para todos
                except Exception:  # noqa: BLE001 - banco oscilou: tenta de novo no próximo ciclo
                    rows = {}
                for eq_id, cid in list(pending.items()):
                    row = rows.get(cid)
                    if row and row["status"] in ("ok", "failed"):
                        final[eq_id] = (row["status"] == "ok", row["result"])
                        del pending[eq_id]
                time.sleep(1.0)
            for eq_id in pending:
                final[eq_id] = (False, "O coletor não respondeu. Ele está rodando?")
            return [(i, *final[i]) for i, _ in ids]

        def done(results):
            for i in eq_ids:
                self.busy.pop(i, None)
            if on_done:
                on_done(results)

        def fail(exc):
            for i in eq_ids:
                self.busy.pop(i, None)
            if on_done:
                on_done([(i, False, str(exc)) for i in eq_ids])

        # espera as respostas (até ~2 min numa linha grande): linha própria, não ocupa as da tela
        run_bg(work, on_ok=done, on_err=fail, long=True)

    def is_busy(self, eq_id: int) -> bool:
        t = self.busy.get(eq_id)
        return t is not None and time.monotonic() - t < 120

    # -- utilidades ---------------------------------------------------------

    def eq_live(self, eq_id: int) -> dict:
        return self.snapshot.get("equipment", {}).get(eq_id) or {}

    def commands_enabled(self) -> bool:
        eng = self.snapshot.get("engine", {})
        if not self.local and not eng.get("alive"):
            return False
        return bool(self.settings.commands_enabled)

    def now(self) -> datetime:
        return datetime.now()
