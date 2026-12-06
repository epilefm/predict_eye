"""Estado ao vivo de masters e equipamentos + geração de eventos e alarmes."""

from __future__ import annotations

import threading
from copy import deepcopy
from datetime import datetime
from typing import Callable

from ..model import Equipment, Line, Master, Settings

EventSink = Callable[[str, str, str, int | None, int | None], None]  # level, kind, msg, eq_id, master_id

STATE_LABELS = {
    "on": "Ligado",
    "off": "Desligado",
    "offline": "Sem comunicação",
    "error": "Erro de leitura",
    "unknown": "Aguardando leitura",
    "disabled": "Monitoramento desativado",
    "online": "Comunicando",
}

MASTER_STATE_LABELS = {
    "online": "Online",
    "offline": "Sem comunicação",
    "no_response": "Conectado, slaves sem resposta",
    "connecting": "Conectando…",
    "paused": "Pausado",
    "disabled": "Desativado",
}


# Abaixo disso é resíduo de medição (fuga do SSR desligado, ruído), não um equipamento funcionando.
CONSUMING_MIN_W = 30.0
CONSUMING_MIN_A = 0.15


def consuming(values: dict) -> bool | None:
    """O equipamento está consumindo energia agora? None = o módulo não mede corrente nem potência.

    Com potência e corrente, as duas precisam concordar (evita que um endereço errado no mapa,
    lendo um número qualquer, faça um equipamento desligado parecer ligado).
    """
    p, i = values.get("power_w"), values.get("current_a")
    checks = []
    if p is not None:
        checks.append(p >= CONSUMING_MIN_W)
    if i is not None:
        checks.append(i >= CONSUMING_MIN_A)
    if not checks:
        return None
    return all(checks)


def effective_state(relay: bool | None, cons: bool | None) -> str:
    """Ligado/desligado considerando o relé E o consumo.

    - relé ligado → ligado (mesmo sem consumo: a máquina pode estar parada, mas energizada);
    - relé desligado, mas consumindo → ligado (não existe consumo com o equipamento desligado:
      a leitura do relé é que está errada — veja relay_mismatch);
    - sem leitura do relé → decide pelo consumo.
    """
    if relay:
        return "on"
    if relay is False:
        return "on" if cons else "off"
    if cons is None:
        return "online"
    return "on" if cons else "off"


def _n(value: float, decimals: int = 1) -> str:
    return f"{value:.{decimals}f}".replace(".", ",")


class StateStore:
    def __init__(self, on_event: EventSink):
        self._lock = threading.RLock()
        self._on_event = on_event
        self.equipment: dict[int, dict] = {}
        self.masters: dict[int, dict] = {}
        self._eq_meta: dict[int, Equipment] = {}
        self._master_meta: dict[int, Master] = {}
        self._line_names: dict[int, str] = {}
        self.settings = Settings()

    # -- topologia --------------------------------------------------------

    def set_topology(self, lines: list[Line], masters: list[Master], equipment: list[Equipment], settings: Settings) -> None:
        with self._lock:
            self.settings = settings
            self._line_names = {ln.id: ln.name for ln in lines}
            self._master_meta = {m.id: m for m in masters}
            self._eq_meta = {e.id: e for e in equipment}
            for m in masters:
                st = self.masters.setdefault(m.id, _blank_master())
                if not m.enabled:
                    st.update(state="disabled", error="")
                elif st["state"] == "disabled":
                    st.update(state="connecting")
            for mid in list(self.masters):
                if mid not in self._master_meta:
                    del self.masters[mid]
            for e in equipment:
                st = self.equipment.setdefault(e.id, _blank_equipment())
                master = self._master_meta.get(e.master_id)
                if not e.enabled or (master is not None and not master.enabled):
                    st.update(state="disabled", alarms=[], error="")
                elif st["state"] == "disabled":
                    st.update(state="unknown")
            for eid in list(self.equipment):
                if eid not in self._eq_meta:
                    del self.equipment[eid]

    def eq_label(self, eq_id: int) -> str:
        e = self._eq_meta.get(eq_id)
        if not e:
            return f"Equipamento #{eq_id}"
        line = self._line_names.get(e.line_id)
        return f"{e.name} ({line})" if line else e.name

    def master_label(self, master_id: int) -> str:
        m = self._master_meta.get(master_id)
        return f"{m.name} ({m.address})" if m else f"Master #{master_id}"

    # -- entradas vindas dos workers -----------------------------------------

    def on_sample(self, eq_id: int, sample: dict) -> None:
        with self._lock:
            st = self.equipment.get(eq_id)
            if st is None or st["state"] == "disabled":
                return
            for key in ("voltage_v", "current_a", "power_w", "energy_kwh", "temp_c", "pf"):
                if key in sample:
                    st[key] = sample[key]
            parts = sample.get("current_parts")
            st["current_parts"] = list(parts) if parts else None   # medições por fase (só para a tela)
            relay = sample.get("relay_on")
            st["relay_on"] = relay
            st["unreadable"] = list(sample.get("_unreadable", []))
            st["ts"] = sample["ts"]
            st["last_ok_at"] = sample["ts"]
            cons = consuming(st)
            st["consuming"] = cons
            mismatch = relay is False and cons is True
            if mismatch and not st.get("relay_mismatch"):
                master_id = self._eq_meta[eq_id].master_id if eq_id in self._eq_meta else None
                power = st.get("power_w")
                how = f"{_n(power, 0)} W" if power is not None else f"{_n(st.get('current_a') or 0, 2)} A"
                self._on_event(
                    "warning", "relay",
                    f"{self.eq_label(eq_id)}: o relé aparece DESLIGADO, mas o equipamento está consumindo ({how}). "
                    "Ele é mostrado como ligado. A leitura do estado do relé no perfil provavelmente está no "
                    "endereço errado: rode Diagnóstico → Descobrir mapa.", eq_id, master_id)
            st["relay_mismatch"] = mismatch
            if not st["error"]:
                st["state"] = effective_state(relay, cons)
            self._check_alarms(eq_id, st)

    def on_eq_comm(self, eq_id: int, info: dict) -> None:
        with self._lock:
            st = self.equipment.get(eq_id)
            if st is None or st["state"] == "disabled":
                return
            prev = st["state"]
            state = info["state"]
            st["error"] = info.get("error", "")
            st["ts"] = datetime.now()
            label = self.eq_label(eq_id)
            master_id = self._eq_meta[eq_id].master_id if eq_id in self._eq_meta else None
            if state == "offline":
                st["state"] = "offline"
                for k in ("power_w", "current_a", "current_parts"):
                    st[k] = None
                if prev != "offline" and not info.get("via_master"):
                    self._on_event("warning", "offline", f"{label} parou de responder: {st['error']}", eq_id, master_id)
            elif state == "error":
                st["state"] = "error"
                self._on_event("warning", "offline", f"{label}: {st['error']}", eq_id, master_id)
            else:  # online
                if prev == "offline":
                    self._on_event("info", "online", f"{label} voltou a responder.", eq_id, master_id)
                elif prev == "error":
                    self._on_event("info", "online", f"{label}: leitura normalizada.", eq_id, master_id)
                if st["state"] in ("offline", "error", "unknown"):
                    st["state"] = effective_state(st.get("relay_on"), st.get("consuming"))

    def on_master(self, master_id: int, info: dict) -> None:
        with self._lock:
            st = self.masters.get(master_id)
            if st is None:
                return
            prev = st["state"]
            state = info["state"]
            st.update(state=state, error=info.get("error", ""), ts=datetime.now(),
                      slaves_online=info.get("slaves_online", 0), slaves_total=info.get("slaves_total", 0))
            if info.get("latency_ms") is not None:
                st["latency_ms"] = info["latency_ms"]
            if state == "online":
                st["last_ok_at"] = datetime.now()
            label = self.master_label(master_id)
            if state == prev:
                return
            if state == "offline":
                n = info.get("slaves_total", 0)
                self._on_event("alarm", "offline",
                               f"{label} sem comunicação — {n} equipamento(s) sem leitura. {st['error']}",
                               None, master_id)
            elif state == "no_response":
                self._on_event("warning", "offline", f"{label}: {st['error']}", None, master_id)
            elif state == "online" and prev in ("offline", "no_response"):
                self._on_event("info", "online", f"{label} voltou a comunicar.", None, master_id)

    # -- alarmes --------------------------------------------------------------

    def _limits(self, eq_id: int) -> tuple[float | None, float | None]:
        e = self._eq_meta.get(eq_id)
        temp = e.alarm_temp_c if e and e.alarm_temp_c else (self.settings.default_alarm_temp_c or None)
        cur = e.alarm_current_a if e and e.alarm_current_a else (self.settings.default_alarm_current_a or None)
        return temp, cur

    def _check_alarms(self, eq_id: int, st: dict) -> None:
        temp_lim, cur_lim = self._limits(eq_id)
        active = set(st["alarms"])
        label = self.eq_label(eq_id)
        master_id = self._eq_meta[eq_id].master_id if eq_id in self._eq_meta else None

        def handle(key: str, value, limit, clear_at, text_on, text_off):
            if value is None or limit is None:
                return
            if key not in active and value > limit:
                active.add(key)
                self._on_event("alarm", "alarm", text_on, eq_id, master_id)
            elif key in active and value < clear_at:
                active.discard(key)
                self._on_event("info", "alarm", text_off, eq_id, master_id)

        t = st.get("temp_c")
        if temp_lim:
            handle("temp", t, temp_lim, temp_lim - 2.0,
                   f"Temperatura alta em {label}: {_n(t)} °C (limite {_n(temp_lim, 0)} °C)." if t is not None else "",
                   f"Temperatura normalizada em {label}: {_n(t)} °C." if t is not None else "")
        a = st.get("current_a")
        if cur_lim:
            handle("current", a, cur_lim, cur_lim * 0.95,
                   f"Corrente alta em {label}: {_n(a, 2)} A (limite {_n(cur_lim)} A)." if a is not None else "",
                   f"Corrente normalizada em {label}: {_n(a, 2)} A." if a is not None else "")
        st["alarms"] = sorted(active)

    # -- leitura para tela ------------------------------------------------------

    def copy(self) -> tuple[dict, dict]:
        with self._lock:
            return deepcopy(self.equipment), deepcopy(self.masters)


def _blank_equipment() -> dict:
    return {"state": "unknown", "relay_on": None, "voltage_v": None, "current_a": None, "power_w": None,
            "energy_kwh": None, "temp_c": None, "pf": None, "alarms": [], "error": "", "ts": None,
            "last_ok_at": None, "consuming": None, "relay_mismatch": False, "unreadable": [],
            "current_parts": None}


def _blank_master() -> dict:
    return {"state": "connecting", "error": "", "latency_ms": None, "slaves_online": 0, "slaves_total": 0,
            "ts": None, "last_ok_at": None}
