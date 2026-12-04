"""Uma thread por módulo master: mantém a conexão, lê os slaves e executa comandos.

Cada master tem UMA conexão TCP, usada só por esta thread. Isso importa porque
conversores como o ezTCP costumam aceitar uma única conexão por vez.
Comandos de liga/desliga entram numa fila e são atendidos entre uma leitura e
outra, então um comando nunca espera o ciclo inteiro terminar.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from ..device.profile import MEASUREMENTS, Profile
from ..device.reader import RelayVerifyError, read_slave, write_relay
from ..modbus.client import (
    ModbusClient,
    ModbusConnectionError,
    ModbusError,
    ModbusExceptionResponse,
    ModbusProtocolError,
    ModbusTimeout,
)
from ..model import Equipment, Master, Settings
from .state import consuming

log = logging.getLogger(__name__)


@dataclass
class CommandRequest:
    equipment_id: int
    action: str                     # "on" | "off"
    source: str = "manual"          # manual | schedule | revert | remote
    origin: str = ""
    requested_by: str = ""
    requested_at: datetime = field(default_factory=lambda: datetime.now().replace(microsecond=0))
    db_id: int | None = None        # comando pedido por tela remota (já existe no banco)
    batch: str | None = None
    # resultado
    done: threading.Event = field(default_factory=threading.Event)
    ok: bool = False
    message: str = ""
    executed_at: datetime | None = None

    def finish(self, ok: bool, message: str) -> None:
        self.ok = ok
        self.message = message
        self.executed_at = datetime.now().replace(microsecond=0)
        self.done.set()


@dataclass
class _EqRuntime:
    eq: Equipment
    failures: int = 0
    online: bool | None = None
    next_try: float = 0.0
    error: str = ""
    unreadable: tuple = ()      # medidas cujo endereço o módulo recusa (avisado uma vez no log)


Sink = Callable[[str, int, dict], None]


class MasterWorker(threading.Thread):
    def __init__(self, master: Master, profile: Profile, equipment: list[Equipment], settings: Settings, sink: Sink):
        super().__init__(name=f"master-{master.id}-{master.host}", daemon=True)
        self.master = master
        self.profile = profile
        self.settings = settings
        self.sink = sink
        self._eqs: dict[int, _EqRuntime] = {e.id: _EqRuntime(e) for e in equipment if e.id is not None}
        self._pending_config: tuple | None = None
        self._config_lock = threading.Lock()
        self._commands: "queue.Queue[CommandRequest]" = queue.Queue()
        self._stop_evt = threading.Event()
        self._wake = threading.Event()
        self._paused = False
        self._client: ModbusClient | None = None
        self._master_failures = 0
        self._master_state = "connecting"
        self._next_connect = 0.0
        self._next_poll = 0.0
        self._poll_now: set[int] = set()

    # -- controle externo (thread-safe) -------------------------------------

    def update_config(self, master: Master, profile: Profile, equipment: list[Equipment], settings: Settings) -> None:
        with self._config_lock:
            self._pending_config = (master, profile, equipment, settings)
        self._wake.set()

    def submit(self, cmd: CommandRequest) -> None:
        self._commands.put(cmd)
        self._wake.set()

    def stop(self) -> None:
        self._stop_evt.set()
        self._wake.set()

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self._wake.set()

    @property
    def paused(self) -> bool:
        return self._paused

    # -- laço principal -------------------------------------------------------

    def run(self) -> None:
        log.info("Worker iniciado: %s (%s)", self.master.name, self.master.address)
        errors = 0
        try:
            while not self._stop_evt.is_set():
                try:
                    self._iteration()
                    errors = 0
                except Exception:  # um erro inesperado nunca para a coleta deste master
                    errors += 1
                    if errors <= 3 or errors % 50 == 0:
                        log.exception("Erro inesperado no worker do master %s (%dª vez seguida); tentando de "
                                      "novo em instantes", self.master.name, errors)
                    try:
                        self._close()
                        self._emit_master("offline", "Erro interno no coletor (ver log). Tentando de novo…")
                    except Exception:  # noqa: BLE001
                        pass
                    self._wait(min(30.0, 2.0 * errors))
        finally:
            self._fail_pending_commands("Coletor parado.")
            self._close()
            log.info("Worker encerrado: %s", self.master.name)

    def _iteration(self) -> None:
        self._apply_config()
        if self._paused:
            self._close()
            self._fail_pending_commands("Coleta deste master pausada para diagnóstico.")
            self._emit_master("paused", "Pausado para diagnóstico")
            self._wait(0.5)
            return
        self._process_commands()
        now = time.monotonic()
        if now >= self._next_poll:
            self._next_poll = now + max(1, self.settings.poll_interval_s)
            self._poll_cycle()
        elif self._poll_now:
            self._poll_selected()
        self._wait(min(0.25, max(0.0, self._next_poll - time.monotonic())))

    def _wait(self, seconds: float) -> None:
        if seconds > 0:
            self._wake.wait(seconds)
        self._wake.clear()

    def _apply_config(self) -> None:
        with self._config_lock:
            cfg, self._pending_config = self._pending_config, None
        if cfg is None:
            return
        master, profile, equipment, settings = cfg
        reconnect = (master.host, master.port, master.protocol, master.timeout_ms) != (
            self.master.host, self.master.port, self.master.protocol, self.master.timeout_ms)
        self.master, self.profile, self.settings = master, profile, settings
        old = self._eqs
        self._eqs = {}
        for e in equipment:
            if e.id is None:
                continue
            rt = old.get(e.id)
            if rt is None or rt.eq.slave_no != e.slave_no:
                rt = _EqRuntime(e)
            else:
                rt.eq = e
            self._eqs[e.id] = rt
        if reconnect:
            self._close()
            self._master_failures = 0
            self._next_connect = 0.0
        self._next_poll = 0.0  # lê já com a configuração nova

    # -- conexão --------------------------------------------------------------

    def _ensure_client(self) -> ModbusClient | None:
        if self._client is not None and self._client.connected:
            return self._client
        now = time.monotonic()
        if now < self._next_connect:
            return None
        timeout_s = max(0.1, self.master.timeout_ms / 1000.0)
        client = ModbusClient(self.master.host, self.master.port, framing=self.master.protocol,
                              timeout=timeout_s, connect_timeout=max(2.0, timeout_s))
        try:
            client.connect()
        except ModbusConnectionError as exc:
            self._on_master_failure(str(exc))
            return None
        self._client = client
        return client

    def _close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _on_master_failure(self, message: str) -> None:
        self._close()
        self._master_failures += 1
        backoff = min(30.0, 2.0 ** min(self._master_failures, 5))
        self._next_connect = time.monotonic() + backoff
        if self._master_failures >= self.settings.offline_after_failures:
            self._emit_master("offline", message)
            for rt in self._eqs.values():
                if rt.online is not False:
                    rt.online = False
                    rt.error = "Master sem comunicação"
                    self.sink("eq_comm", rt.eq.id, {"state": "offline", "error": rt.error, "via_master": True})
        else:
            self._emit_master("connecting", f"Tentando reconectar… ({message})")

    def _emit_master(self, state: str, error: str = "", latency: float | None = None) -> None:
        self._master_state = state
        enabled = [rt for rt in self._eqs.values() if rt.eq.enabled]
        self.sink("master", self.master.id, {
            "state": state,
            "error": error,
            "latency_ms": latency,
            "slaves_online": sum(1 for rt in enabled if rt.online),
            "slaves_total": len(enabled),
        })

    # -- leitura ----------------------------------------------------------------

    def _poll_cycle(self) -> None:
        enabled = [rt for rt in self._eqs.values() if rt.eq.enabled]
        client = self._ensure_client()
        if client is None:
            return
        if not enabled:
            self._master_failures = 0
            self._emit_master("online", "Nenhum equipamento cadastrado neste master")
            return
        responded = 0
        polled = 0
        latencies = []
        now = time.monotonic()
        for rt in sorted(enabled, key=lambda r: r.eq.slave_no):
            if self._stop_evt.is_set() or self._pending_config is not None:
                return
            self._process_commands()
            if rt.online is False and now < rt.next_try:
                continue  # slave offline: tenta de novo só a cada offline_retry_s
            polled += 1
            result = self._read_one(rt)
            if result == "connection":
                return
            if result in ("ok", "map_error"):
                responded += 1
                if client.last_latency_ms is not None:
                    latencies.append(client.last_latency_ms)
        latency = sum(latencies) / len(latencies) if latencies else None
        if responded or polled == 0:
            self._master_failures = 0
            self._emit_master("online", "", latency)
        else:
            self._emit_master(
                "no_response",
                "Conectou na porta, mas nenhum slave respondeu. Confira o protocolo (TCP × RTU), "
                "os números dos slaves e o mapa de registradores.",
            )

    def _poll_selected(self) -> None:
        ids, self._poll_now = self._poll_now, set()
        if self._ensure_client() is None:
            return
        for eq_id in ids:
            rt = self._eqs.get(eq_id)
            if rt and rt.eq.enabled:
                if self._read_one(rt) == "connection":
                    return

    def _confirm_by_consumption(self, client: ModbusClient, rt: "_EqRuntime", on: bool) -> str:
        """Lê a medição logo após o comando. Retorna a medida que confirma, ou "" se não confirma."""
        for wait in (0.5, 1.5):
            time.sleep(wait)
            try:
                sample = read_slave(client, self.profile, rt.eq.slave_no)
            except ModbusError:
                return ""
            if consuming(sample) is on:
                p, i = sample.get("power_w"), sample.get("current_a")
                if p is not None:
                    return f"{p:.0f} W".replace(".", ",")
                return f"{(i or 0):.2f} A".replace(".", ",")
        return ""

    def _read_one(self, rt: _EqRuntime) -> str:
        client = self._client
        if client is None:
            return "connection"
        try:
            sample = read_slave(client, self.profile, rt.eq.slave_no)
        except ModbusConnectionError as exc:
            self._on_master_failure(str(exc))
            return "connection"
        except ModbusExceptionResponse as exc:
            self._mark_online(rt, error=f"Responde, mas a leitura falhou: {exc}")
            return "map_error"
        except ModbusProtocolError as exc:
            # Fluxo corrompido: reabre a conexão no próximo ciclo.
            self._close()
            self._mark_failure(rt, f"Resposta inválida: {exc}")
            return "error"
        except ModbusTimeout:
            self._mark_failure(rt, f"Slave {rt.eq.slave_no} não respondeu")
            return "timeout"
        except ModbusError as exc:
            self._mark_failure(rt, str(exc))
            return "error"
        sample["ts"] = datetime.now()
        bad = tuple(sample.get("_unreadable", ()))
        if bad and bad != rt.unreadable:
            log.warning("%s (slave %s): o módulo recusou o endereço de %s; as outras medidas seguem normais. "
                        "Confira o perfil.", rt.eq.name, rt.eq.slave_no,
                        ", ".join(MEASUREMENTS.get(k, (k,))[0].lower() for k in bad))
        rt.unreadable = bad
        self._mark_online(rt)
        self.sink("sample", rt.eq.id, sample)
        return "ok"

    def _mark_online(self, rt: _EqRuntime, error: str = "") -> None:
        rt.failures = 0
        changed = rt.online is not True or rt.error != error
        rt.online = True
        rt.error = error
        if changed:
            self.sink("eq_comm", rt.eq.id, {"state": "error" if error else "online", "error": error, "via_master": False})

    def _mark_failure(self, rt: _EqRuntime, message: str) -> None:
        rt.failures += 1
        rt.error = message
        if rt.failures >= self.settings.offline_after_failures:
            rt.next_try = time.monotonic() + self.settings.offline_retry_s
            if rt.online is not False:
                rt.online = False
                self.sink("eq_comm", rt.eq.id, {"state": "offline", "error": message, "via_master": False})

    # -- comandos ---------------------------------------------------------------

    def _process_commands(self) -> None:
        while True:
            try:
                cmd = self._commands.get_nowait()
            except queue.Empty:
                return
            self._execute(cmd)

    def _fail_pending_commands(self, message: str) -> None:
        while True:
            try:
                cmd = self._commands.get_nowait()
            except queue.Empty:
                return
            cmd.finish(False, message)

    def _execute(self, cmd: CommandRequest) -> None:
        rt = self._eqs.get(cmd.equipment_id)
        if rt is None:
            cmd.finish(False, "Equipamento não pertence a este master (cadastro mudou?).")
            return
        if not rt.eq.controllable:
            cmd.finish(False, "Este equipamento está marcado como 'não permitir ligar/desligar'.")
            return
        client = self._ensure_client()
        if client is None:
            cmd.finish(False, f"Sem comunicação com o master {self.master.name} ({self.master.address}).")
            return
        on = cmd.action == "on"
        try:
            state = write_relay(client, self.profile, rt.eq.slave_no, on)
        except RelayVerifyError as exc:
            # A leitura do relé não confirmou. Antes de dar como falha, confere pelo consumo: se o
            # equipamento parou (desligar) ou começou a consumir (ligar), o comando funcionou e o
            # endereço do "estado do relé" no perfil é que está errado.
            how = self._confirm_by_consumption(client, rt, on)
            self._poll_now.add(rt.eq.id)
            if how:
                cmd.finish(True, f"{'Ligado' if on else 'Desligado'} — confirmado pelo consumo ({how}). A leitura do "
                                 "estado do relé não confere: confira o mapa em Diagnóstico → Descobrir mapa.")
            elif on:
                cmd.finish(False, f"{exc} Se o equipamento ligou (e só não está consumindo agora), confira o "
                                  "endereço do 'estado do relé' no perfil.")
            else:
                cmd.finish(False, str(exc))
            return
        except ModbusConnectionError as exc:
            self._on_master_failure(str(exc))
            cmd.finish(False, f"Conexão perdida durante o comando: {exc}")
            return
        except ModbusTimeout:
            self._mark_failure(rt, f"Slave {rt.eq.slave_no} não respondeu")
            cmd.finish(False, f"O slave {rt.eq.slave_no} não respondeu ao comando.")
            return
        except ModbusError as exc:
            cmd.finish(False, f"Falha no comando: {exc}")
            return
        verb = "Ligado" if on else "Desligado"
        confirm = " e confirmado pela leitura do relé" if state is not None else " (sem leitura de confirmação)"
        cmd.finish(True, verb + confirm)
        self._poll_now.add(rt.eq.id)
