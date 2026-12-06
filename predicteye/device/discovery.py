"""Descoberta automática do mapa de registradores.

O fabricante não publica o mapa do WYES IoT SSR. Em vez de procurar endereço por
endereço, o assistente:

1. descobre quais faixas de endereços o slave responde (funções 03/04 e bits 01/02);
2. lê tudo várias vezes com o equipamento LIGADO e, se possível, DESLIGADO;
3. procura, pelo comportamento dos números, o que é tensão, corrente, potência,
   contador de energia, temperatura, fator de potência e estado do relé.

Regras usadas (as mesmas que um técnico usaria):
- tensão: fica perto de 127/220/380 V e quase não varia;
- corrente e potência: caem para ~0 quando o equipamento desliga, e a potência
  acompanha tensão × corrente (a razão entre elas é o fator de potência, 0,45 a 1);
- contador de energia: só aumenta, aumenta enquanto o equipamento consome e o
  ritmo bate com a potência (é isso que define a escala: Wh, 0,01 kWh…);
- temperatura: entre 5 e 130 °C, estável.

Nada é gravado no módulo, a não ser o comando de desligar/religar quando o
usuário escolhe essa opção. O relé é sempre religado no final, inclusive se a
descoberta for cancelada ou der erro.
"""

from __future__ import annotations

import copy
import math
import statistics
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from ..modbus.client import (
    ModbusClient,
    ModbusConnectionError,
    ModbusError,
    ModbusExceptionResponse,
    ModbusProtocolError,
    ModbusTimeout,
)
from ..modbus.codec import decode, register_count
from .profile import CURRENT_KEYS, MEASUREMENTS, Point, Profile

REG_FCS = (3, 4)
BIT_FCS = (1, 2)
FC_NAMES = {1: "01 (coils)", 2: "02 (entradas discretas)", 3: "03 (holding registers)", 4: "04 (input registers)"}
NOMINAL_V = (110.0, 115.0, 120.0, 127.0, 220.0, 230.0, 240.0, 380.0, 400.0, 415.0, 440.0)

# Escalas testadas (a ordem é a preferência quando os dados não decidem sozinhos)
INT_SCALES = {
    "voltage": (0.1, 1.0, 0.01),
    "current": (0.01, 0.001, 0.1, 1.0),
    "power": (1.0, 0.1, 10.0, 0.01),
    "energy": (0.01, 0.001, 0.1, 1.0, 0.0001),
    "temperature": (0.1, 1.0),
    "power_factor": (0.001, 0.01),
}
FLOAT_SCALES = {
    "voltage": (1.0,),
    "current": (1.0,),
    "power": (1.0, 1000.0),
    "energy": (1.0, 0.001),
    "temperature": (1.0,),
    "power_factor": (1.0,),
}
for _k in ("current_2", "current_3"):   # as outras fases usam as escalas da corrente
    INT_SCALES[_k] = INT_SCALES["current"]
    FLOAT_SCALES[_k] = FLOAT_SCALES["current"]
PRIOR_I = {0.01: 3.0, 0.001: 2.0, 0.1: 2.0, 1.0: 1.0}
PRIOR_P = {1.0: 3.0, 0.1: 2.0, 10.0: 1.0, 0.01: 1.0, 1000.0: 1.0}

CONF_ORDER = {"alta": 0, "média": 1, "baixa": 2}


class DiscoveryError(Exception):
    """Falha que impede a descoberta (sem conexão, slave sem resposta…)."""


# ---------------------------------------------------------------------------
# Captura
# ---------------------------------------------------------------------------


@dataclass
class ReadRange:
    fc: int
    start: int
    count: int

    @property
    def end(self) -> int:
        return self.start + self.count - 1


@dataclass
class Snapshot:
    t: float                               # segundos desde o início da captura
    phase: str                             # "on" | "off"
    values: dict[int, dict[int, int]]      # função → {endereço: valor cru (bits como 0/1)}


@dataclass
class Capture:
    host: str
    port: int
    framing: str
    unit: int
    slave_no: int
    started_at: datetime = field(default_factory=datetime.now)
    ranges: list[ReadRange] = field(default_factory=list)
    snapshots: list[Snapshot] = field(default_factory=list)
    off_method: str = "none"               # "app" | "manual" | "none"
    relay_switched_off: bool = False       # o app desligou o relé e ainda não religou
    relay_restored: bool | None = None     # None = o app não mexeu no relé
    events: list[str] = field(default_factory=list)

    def phase(self, name: str) -> list[Snapshot]:
        return [s for s in self.snapshots if s.phase == name]


def _merge(ranges: list[ReadRange], max_count: int) -> list[ReadRange]:
    out: list[ReadRange] = []
    for r in sorted(ranges, key=lambda r: (r.fc, r.start)):
        if out and out[-1].fc == r.fc and r.start <= out[-1].end + 1:
            last = out[-1]
            last.count = max(last.end, r.end) - last.start + 1
        else:
            out.append(ReadRange(r.fc, r.start, r.count))
    split: list[ReadRange] = []
    for r in out:
        s = r.start
        while s <= r.end:
            n = min(max_count, r.end - s + 1)
            split.append(ReadRange(r.fc, s, n))
            s += n
    return split


class DiscoverySession:
    """Conversa com UM slave durante a descoberta. Os métodos são chamados em sequência,
    numa thread de fundo; `cancelled()` é consultado o tempo todo."""

    def __init__(
        self,
        host: str,
        port: int,
        framing: str,
        slave_no: int,
        profile: Profile,
        timeout: float = 0.8,
        reg_end: int = 199,
        bit_end: int = 63,
        cancelled: Callable[[], bool] | None = None,
    ):
        self.profile = profile
        self.unit = profile.unit_for(slave_no)
        if not 0 <= self.unit <= 247:
            raise DiscoveryError(f"O slave {slave_no} vira o Unit ID {self.unit}, fora da faixa 0–247. "
                                 "Confira o perfil (\"Somar ao número do slave\").")
        self.client = ModbusClient(host, port, framing=framing, timeout=timeout, connect_timeout=3)
        self.capture = Capture(host, port, framing, self.unit, slave_no)
        self.reg_end = max(0, min(65535, reg_end))
        self.bit_end = max(0, min(65535, bit_end))
        self._cancelled = cancelled or (lambda: False)
        self._t0 = time.monotonic()
        self._lock = threading.Lock()
        self._answered = False

    def cancelled(self) -> bool:
        return self._cancelled()

    def _note(self, text: str) -> None:
        self.capture.events.append(f"{time.monotonic() - self._t0:6.1f}s  {text}")

    # -- 1. onde há dados ---------------------------------------------------

    def _try(self, fc: int, start: int, count: int) -> str:
        """"ok" | "bad" (endereço inválido) | "nofc" (função não suportada) | "silent" (sem resposta)."""
        try:
            with self._lock:
                self.client.read(fc, self.unit, start, count)
            self._answered = True
            return "ok"
        except ModbusExceptionResponse as exc:
            self._answered = True
            return "nofc" if exc.code == 1 else "bad"
        except ModbusTimeout:
            return "silent"
        except ModbusConnectionError as exc:
            raise DiscoveryError(
                f"Sem conexão com o master: {exc}. O módulo aceita uma conexão por vez: se o sistema antigo "
                "(gathering) ou outro programa estiver conectado a ele, feche-o e tente de novo.") from exc
        except ModbusProtocolError:
            self._answered = True
            return "bad"

    def _edges(self, fc: int, s: int, m: int) -> list[ReadRange]:
        """Dentro de um bloco recusado, acha o começo e o fim que existem (busca binária)."""
        out = []
        lo, hi = 0, m - 1
        while lo < hi and not self.cancelled():
            mid = (lo + hi + 1) // 2
            if self._try(fc, s, mid) == "ok":
                lo = mid
            else:
                hi = mid - 1
        if lo:
            out.append(ReadRange(fc, s, lo))
        lo2, hi2 = max(lo + 1, 1), m
        while lo2 < hi2 and not self.cancelled():
            mid = (lo2 + hi2) // 2
            if self._try(fc, s + mid, m - mid) == "ok":
                hi2 = mid
            else:
                lo2 = mid + 1
        if lo2 < m:
            out.append(ReadRange(fc, s + lo2, m - lo2))
        return out

    def _scan_fc(self, fc: int, a: int, b: int) -> list[ReadRange]:
        bits = fc in BIT_FCS
        block, sub = (64, 16) if bits else (50, 10)
        found: list[ReadRange] = []
        addr = a
        silent_blocks = 0
        while addr <= b and not self.cancelled():
            n = min(block, b - addr + 1)
            r = self._try(fc, addr, n)
            if r == "nofc":
                return []
            if r == "ok":
                found.append(ReadRange(fc, addr, n))
            elif r == "silent" and not self._answered:
                silent_blocks += 1
                if silent_blocks >= 2:
                    break  # o slave não responde nada: não adianta insistir
            elif r == "silent" and silent_blocks >= 3:
                pass  # aparelho que se cala em endereço inválido: não refina (seria lento)
            else:
                if r == "silent":
                    silent_blocks += 1
                for s in range(addr, addr + n, sub):
                    if self.cancelled():
                        break
                    m = min(sub, addr + n - s)
                    rr = self._try(fc, s, m)
                    if rr == "ok":
                        found.append(ReadRange(fc, s, m))
                    elif rr == "nofc":
                        return []
                    elif rr == "bad" and not bits and m > 1:
                        found += self._edges(fc, s, m)
            addr += n
        return found

    def _validated(self, found: list[ReadRange]) -> list[ReadRange]:
        """Junta faixas vizinhas em leituras maiores (ciclo mais rápido), mas só onde o módulo aceita:
        alguns aparelhos recusam pedidos com muitos registradores de uma vez."""
        if not found:
            return []
        bits = found[0].fc in BIT_FCS
        out: list[ReadRange] = []
        for big in _merge(found, 2000 if bits else 125):
            pieces = [r for r in found if big.start <= r.start <= big.end]
            if len(pieces) <= 1 and pieces and pieces[0].count == big.count:
                out.append(big)
            elif self.cancelled() or self._try(big.fc, big.start, big.count) == "ok":
                out.append(big)
            else:
                out += _merge(pieces, 50 if not bits else 64)
        return out

    def probe(self) -> None:
        """Confere se o slave responde antes da varredura (falha rápida e clara)."""
        tries = [(3, 0), (4, 0)]
        t = self.profile.points.get("temperature")
        if t and t.fc in REG_FCS:
            tries.insert(0, (t.fc, self.profile.address_for(self.capture.slave_no, t.address)))
        for fc, addr in tries:
            if self._try(fc, addr, 1) in ("ok", "bad", "nofc"):
                return
        raise DiscoveryError(
            f"O slave {self.capture.slave_no} (Unit ID {self.unit}) não respondeu. Confira se o número do slave está "
            "certo (Diagnóstico → Procurar slaves) e se o protocolo do master (TCP × RTU) está correto.")

    def scan(self, progress: Callable[[str, float], None] | None = None) -> list[ReadRange]:
        self.probe()
        steps = [(fc, 0, self.reg_end) for fc in REG_FCS] + [(fc, 0, self.bit_end) for fc in BIT_FCS]
        ranges: list[ReadRange] = []
        for i, (fc, a, b) in enumerate(steps):
            if self.cancelled():
                break
            if progress:
                progress(f"Procurando onde o módulo tem dados — função {FC_NAMES[fc]}…", i / len(steps))
            got = self._validated(self._scan_fc(fc, a, b))
            ranges += got
            self._note(f"FC{fc:02d}: " + (", ".join(f"{r.start}–{r.end}" for r in got) or "nada"))
        if not self.cancelled() and not any(r.fc in REG_FCS for r in ranges):
            raise DiscoveryError(
                f"O slave respondeu, mas não tem registradores legíveis entre 0 e {self.reg_end}. "
                "Tente a busca ampla (0 a 999) ou mande o relatório para análise.")
        self.capture.ranges = ranges
        return ranges

    # -- 2. leituras ------------------------------------------------------------

    def _read_all(self, phase: str) -> Snapshot | None:
        values: dict[int, dict[int, int]] = {}
        ok = 0
        for r in self.capture.ranges:
            if self.cancelled():
                return None
            try:
                with self._lock:
                    raw = self.client.read(r.fc, self.unit, r.start, r.count)
            except ModbusError:
                continue
            ok += 1
            dest = values.setdefault(r.fc, {})
            for i, v in enumerate(raw):
                dest[r.start + i] = int(v)
        if not ok:
            return None
        return Snapshot(round(time.monotonic() - self._t0, 3), phase, values)

    def sample(self, phase: str, seconds: float, interval: float = 1.0,
               progress: Callable[[int, float], None] | None = None) -> int:
        """Lê tudo repetidamente por `seconds`. Retorna quantas leituras completas foram feitas."""
        start = time.monotonic()
        end = start + max(0.0, seconds)
        n = fails = 0
        while not self.cancelled():
            t_iter = time.monotonic()
            snap = self._read_all(phase)
            if snap is not None:
                self.capture.snapshots.append(snap)
                n += 1
                fails = 0
            elif not self.cancelled():
                fails += 1
                if fails >= 3:
                    raise DiscoveryError("O slave parou de responder durante a leitura. Confira a rede e tente de novo.")
            now = time.monotonic()
            if progress:
                progress(n, max(0.0, end - now))
            if (now >= end and n >= 2) or now >= end + 15:
                break
            wait = interval - (now - t_iter)
            while wait > 0 and not self.cancelled():
                time.sleep(min(0.1, wait))
                wait -= 0.1
        self._note(f"{n} leituras com o equipamento {'ligado' if phase == 'on' else 'desligado'}")
        return n

    # -- relé ---------------------------------------------------------------------

    def set_relay(self, on: bool) -> None:
        r = self.profile.relay
        if not r.enabled:
            raise DiscoveryError("O perfil atual não tem comando de relé configurado. Desligue o equipamento na "
                                 "própria máquina ou rode sem desligar.")
        addr = self.profile.address_for(self.capture.slave_no, r.address)
        try:
            with self._lock:
                if r.fc == 5:
                    self.client.write_coil(self.unit, addr, bool(r.on_value) if on else bool(r.off_value))
                else:
                    self.client.write_register(self.unit, addr, int(r.on_value if on else r.off_value))
        except ModbusError as exc:
            raise DiscoveryError(f"O módulo não aceitou o comando de {'ligar' if on else 'desligar'}: {exc}") from exc
        if not on:
            self.capture.relay_switched_off = True
            self.capture.relay_restored = False
        else:
            self.capture.relay_switched_off = False
            if self.capture.relay_restored is False:
                self.capture.relay_restored = True
        self._note("comando " + ("LIGAR" if on else "DESLIGAR") + " enviado")

    def restore(self) -> bool | None:
        """Religa o relé se o app desligou. Tenta 3 vezes. None = nada a fazer."""
        if not self.capture.relay_switched_off:
            return None
        for _ in range(3):
            try:
                self.set_relay(True)
                return True
            except DiscoveryError as exc:
                self._note(f"falha ao religar: {exc}")
                time.sleep(0.5)
        return False

    def close(self) -> None:
        with self._lock:
            self.client.close()


def run_guided(
    s: DiscoverySession,
    off_method: str = "app",
    on_seconds: float = 30.0,
    off_seconds: float = 15.0,
    interval: float = 1.0,
    settle_seconds: float = 2.0,
    progress: Callable[[str, str, float, int], None] | None = None,
    wait_manual_off: Callable[[], bool] | None = None,
) -> Capture:
    """Sequência completa do assistente, numa thread de fundo.

    progress(etapa, texto, segundos_restantes, leituras) — etapas: "scan", "on", "off", "restore".
    wait_manual_off() — bloqueia até a pessoa desligar o equipamento na máquina (False = cancelou).
    O relé é religado no final mesmo com erro ou cancelamento.
    """
    def tell(step: str, text: str, remaining: float = 0.0, n: int = 0) -> None:
        if progress:
            progress(step, text, remaining, n)

    try:
        s.scan(lambda text, frac: tell("scan", text))
        tell("on", "Lendo com o equipamento LIGADO…", on_seconds)
        s.sample("on", on_seconds, interval,
                 lambda n, rem: tell("on", "Lendo com o equipamento LIGADO…", rem, n))
        if s.cancelled():
            return s.capture
        if off_method == "app":
            s.capture.off_method = "app"
            tell("off", "Desligando o equipamento pelo app…", off_seconds + settle_seconds)
            s.set_relay(False)
            end = time.monotonic() + settle_seconds
            while time.monotonic() < end and not s.cancelled():
                time.sleep(0.05)
        elif off_method == "manual":
            s.capture.off_method = "manual"
            tell("off", "Desligue o equipamento na máquina e clique em \"Já desliguei\".", off_seconds)
            if wait_manual_off is None or not wait_manual_off():
                return s.capture
        if off_method in ("app", "manual") and not s.cancelled():
            tell("off", "Lendo com o equipamento DESLIGADO…", off_seconds)
            s.sample("off", off_seconds, interval,
                     lambda n, rem: tell("off", "Lendo com o equipamento DESLIGADO…", rem, n))
    finally:
        if s.capture.relay_switched_off:
            tell("restore", "Religando o equipamento…")
        s.restore()
        s.close()
    return s.capture


def run_discovery(
    host: str,
    port: int,
    framing: str,
    slave_no: int,
    profile: Profile,
    off_method: str = "app",
    on_seconds: float = 30.0,
    off_seconds: float = 15.0,
    interval: float = 1.0,
    settle_seconds: float = 2.0,
    reg_end: int = 199,
    timeout: float = 0.8,
    cancelled: Callable[[], bool] | None = None,
) -> Capture:
    """Descoberta completa sem interface ("app" desliga pelo relé; "none" não desliga)."""
    s = DiscoverySession(host, port, framing, slave_no, profile, timeout=timeout, reg_end=reg_end,
                         cancelled=cancelled)
    return run_guided(s, off_method, on_seconds, off_seconds, interval, settle_seconds)


# ---------------------------------------------------------------------------
# Análise
# ---------------------------------------------------------------------------


@dataclass
class Suggestion:
    key: str
    point: Point
    confidence: str                  # "alta" | "média" | "baixa"
    reason: str
    raw_on: float | None             # valor decodificado (sem escala) típico, equipamento ligado
    raw_off: float | None = None     # idem, desligado
    scale_options: list[float] = field(default_factory=list)
    ambiguous_with: str | None = None  # ex.: "power" quando não dá para saber se é corrente ou potência

    def value(self, scale: float | None = None, raw: float | None = None) -> float | None:
        r = self.raw_on if raw is None else raw
        if r is None:
            return None
        return r * (self.point.scale if scale is None else scale) + self.point.offset


@dataclass
class PointCheck:
    key: str
    verdict: str          # "ok" | "errado" | "sem dados" | "indefinido"
    message: str


@dataclass
class DiscoveryResult:
    suggestions: dict[str, Suggestion]
    checks: dict[str, PointCheck]
    power_from_current: bool
    nominal_voltage_v: float
    off_effective: bool | None       # None = não houve leitura com o equipamento desligado
    messages: list[str]
    capture: Capture
    three_phase: bool = False         # achou 3 medições de corrente (uma por fase)
    address_base: int = 0             # numeração dos endereços nas sugestões (a do perfil)

    @property
    def found_consumption(self) -> bool:
        return "power" in self.suggestions or "energy" in self.suggestions or (
            self.power_from_current and "current" in self.suggestions)


@dataclass
class _Stats:
    n: int
    mean: float
    mn: float
    mx: float
    std: float
    changes: int

    @property
    def cv(self) -> float:
        return self.std / abs(self.mean) if self.mean else math.inf


def _stats(vals: list[float]) -> _Stats | None:
    if not vals:
        return None
    return _Stats(len(vals), statistics.fmean(vals), min(vals), max(vals),
                  statistics.pstdev(vals) if len(vals) > 1 else 0.0,
                  sum(1 for a, b in zip(vals, vals[1:]) if a != b))


@dataclass
class _View:
    fc: int
    address: int
    typ: str
    order: str
    timeline: list[tuple[float, float, str]]   # (t, valor, fase) em ordem de tempo
    wide_zero: bool = False                    # 32 bits com a palavra alta sempre 0

    def __post_init__(self):
        self.on = [v for _, v, ph in self.timeline if ph == "on"]
        self.off = [v for _, v, ph in self.timeline if ph == "off"]
        self.on_by_t = {t: v for t, v, ph in self.timeline if ph == "on"}
        self.s_on = _stats(self.on)
        self.s_off = _stats(self.off)
        # "caiu ao desligar": a maioria das leituras desligado ficou perto de zero. Tolera uma
        # leitura atrasada (o módulo pode levar um instante para atualizar a medida).
        nz = [x for x in self.on if x]
        self.present = len(nz) / len(self.on) if self.on else 0.0     # fração das leituras ligado ≠ 0
        self.distinct_nz = len(set(nz))
        # Medida de verdade aparece na maioria das leituras e varia. Lixo esporádico (o mesmo número
        # aparecendo em 3 de 121 leituras) não é medida.
        self.steady = self.present >= 0.6 or (self.present >= 0.3 and self.distinct_nz >= 3 and len(nz) >= 5)
        # Byte de configuração: só o byte alto muda e o baixo fica fixo (ex.: 25344 ↔ 25600 = 99 ↔ 100).
        self.byte_packed = False
        if self.typ in ("uint16", "int16") and self.on and len(set(self.on)) > 1:
            ints = [int(x) & 0xFFFF for x in self.on]
            self.byte_packed = len({v & 0xFF for v in ints}) == 1
        # valor típico ligado: percentil 75 (ignora picos esporádicos e aceita carga que liga/desliga sozinha)
        self.typical_on = sorted(self.on)[int(0.75 * (len(self.on) - 1))] if self.on else 0.0
        self.dropped = False
        if self.s_on and self.s_off and self.typical_on > 0 and len(self.off) >= 2:
            lim = 0.1 * self.typical_on
            low = sum(1 for x in self.off if abs(x) <= lim)
            self.dropped = low / len(self.off) >= 0.7 and abs(self.off[-1]) <= lim

    @property
    def regs(self) -> tuple[int, ...]:
        return tuple(self.address + i for i in range(register_count(self.typ)))

    @property
    def key(self) -> tuple:
        return (self.fc, self.address, self.typ, self.order)

    def scales(self, quantity: str) -> tuple[float, ...]:
        return FLOAT_SCALES[quantity] if self.typ == "float32" else INT_SCALES[quantity]

    def label(self) -> str:
        return f"função {self.fc:02d}, endereço {self.address}" + (
            "" if self.typ in ("uint16", "int16") else f" ({self.typ} {self.order})")


def _float_ok(x: float) -> bool:
    return math.isfinite(x) and (x == 0 or 1e-6 <= abs(x) <= 1e9)


def _build_views(capture: Capture) -> list[_View]:
    snaps = sorted(capture.snapshots, key=lambda s: s.t)
    readable: dict[int, set[int]] = {fc: set() for fc in REG_FCS}
    for r in capture.ranges:
        if r.fc in REG_FCS:
            readable[r.fc].update(range(r.start, r.end + 1))
    views: list[_View] = []
    for fc in REG_FCS:
        for a in sorted(readable[fc]):
            specs = [("uint16", "ABCD"), ("int16", "ABCD")]
            if a + 1 in readable[fc]:
                specs += [("uint32", "ABCD"), ("uint32", "CDAB"), ("float32", "ABCD"), ("float32", "CDAB")]
            for typ, order in specs:
                n = register_count(typ)
                timeline = []
                hi_all_zero = True
                negative = False
                valid = True
                for s in snaps:
                    vals = s.values.get(fc, {})
                    regs = [vals.get(a + i) for i in range(n)]
                    if any(r is None for r in regs):
                        continue
                    if typ == "int16" and regs[0] >= 0x8000:
                        negative = True
                    if n == 2:
                        hi = regs[0] if order == "ABCD" else regs[1]
                        if hi:
                            hi_all_zero = False
                    x = decode(regs, typ, order)
                    if typ == "float32" and not _float_ok(x):
                        valid = False
                        break
                    timeline.append((s.t, float(x), s.phase))
                if not valid or not timeline:
                    continue
                if typ == "int16" and not negative:
                    continue  # igual ao uint16
                if typ == "float32" and all(v == 0 for _, v, _ in timeline):
                    continue
                views.append(_View(fc, a, typ, order, timeline, wide_zero=(n == 2 and typ == "uint32" and hi_all_zero)))
    return views


def _alias_of(v: _View, taken: list[_View]) -> bool:
    """Mesmos números de um registrador já usado (cópia/espelho em outro endereço). Compara só as
    rodadas lidas nos dois (cada faixa pode falhar em momentos diferentes)."""
    mine = {ts: x for ts, x, _ in v.timeline}
    for t in taken:
        common = [(mine[ts], x) for ts, x, _ in t.timeline if ts in mine]
        if len(common) >= 5 and sum(a == b for a, b in common) >= 0.9 * len(common):
            return True
    return False


def _point(view: _View, scale: float, **kw) -> Point:
    return Point(fc=view.fc, address=view.address, type=view.typ, scale=scale, word_order=view.order, **kw)


def _overlap(a: _View, b: _View) -> bool:
    return a.fc == b.fc and bool(set(a.regs) & set(b.regs))


def _fmt(x: float | None, nd: int = 2) -> str:
    if x is None:
        return "—"
    s = f"{x:,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s


# -- tensão ---------------------------------------------------------------------


def _voltage_candidates(views: list[_View]) -> list[tuple[float, _View, float, str]]:
    out = []
    for v in views:
        # caiu a zero ao desligar: comporta-se como corrente/potência, não como tensão de rede
        if not v.s_on or v.typ == "uint32" or v.s_on.mean <= 0 or v.dropped or v.byte_packed or v.present < 0.9:
            continue
        if not v.s_on.changes:
            continue   # parado o teste inteiro: valor de configuração, não tensão medida
        for s in v.scales("voltage"):
            vals = [x * s for x in v.on]
            inside = sum(1 for x in vals if 85 <= x <= 265 or 340 <= x <= 460) / len(vals)
            mean = statistics.fmean(vals)
            if inside < 0.9 or mean <= 0:
                continue
            cv = v.s_on.cv
            if cv > 0.05:
                continue
            score = 1.0
            reasons = [f"fica em torno de {_fmt(mean, 1)} V"]
            if v.s_on.changes:
                score += 0.8
                reasons.append("varia um pouco a cada leitura, como uma tensão medida")
            else:
                reasons.append("não mudou durante o teste (pode ser um valor de configuração)")
            near = min(abs(mean - n) / n for n in NOMINAL_V)
            if near < 0.07:
                score += 0.5
            elif near > 0.12:
                score -= 0.4
                reasons.append("longe das tensões de rede comuns")
            if v.typ != "uint16":
                score -= 0.15
            if score >= 1.0:   # longe da rede e parado: pouca evidência para chamar de tensão
                out.append((score, v, s, "; ".join(reasons)))
    out.sort(key=lambda c: -c[0])
    return out


# -- corrente × potência -------------------------------------------------------


def _load_views(views: list[_View]) -> list[_View]:
    loads = []
    for v in views:
        if not v.s_on or v.s_on.mean <= 0 or v.wide_zero or v.typ == "int16":
            continue
        if not v.steady or v.byte_packed:
            continue   # lixo esporádico ou byte de configuração
        if v.s_on.changes == 0 and not v.dropped:
            continue  # constante e não reagiu ao desligar: sem evidência
        if v.s_off and not v.dropped and v.s_off.mean >= 0.5 * v.s_on.mean and v.s_on.changes == 0:
            continue
        loads.append(v)
    loads.sort(key=lambda v: (not v.dropped, -v.s_on.changes, v.typ != "uint16", v.fc, v.address))
    return loads[:80]


def _find_pair(loads: list[_View], v_ref: dict[float, float] | None, nominal: float):
    best = None
    n_on = max((len(v.on) for v in loads), default=0)
    min_samples = max(3, math.ceil(0.25 * n_on))
    for I in loads:
        for P in loads:
            if P is I or _overlap(I, P):
                continue
            ratios = []
            raw_ratio = []
            iv, pv = [], []
            for t, i in I.on_by_t.items():
                p = P.on_by_t.get(t)
                if p is None or i <= 0 or p <= 0:
                    continue
                v = v_ref.get(t, nominal) if v_ref else nominal
                ratios.append(p / (v * i))
                raw_ratio.append(p / i)
                iv.append(i)
                pv.append(p)
            if len(ratios) < min_samples:
                continue
            if all(abs(r - 1.0) < 1e-12 for r in raw_ratio):
                continue  # a mesma medida repetida em dois endereços
            m = statistics.fmean(ratios)
            cv = statistics.pstdev(ratios) / m if m else math.inf
            if cv > 0.1:
                continue
            both_drop = I.dropped and P.dropped
            if not both_drop:
                # Sem a prova do desligamento, corrente e potência precisam MUDAR JUNTAS: a razão entre
                # elas tem de ser bem mais estável que cada uma (uma temperatura quase parada não passa).
                # A variação é medida nas MESMAS leituras da razão (zeros esporádicos não contam).
                spread = max(statistics.pstdev(iv) / statistics.fmean(iv), statistics.pstdev(pv) / statistics.fmean(pv))
                if not (I.s_on.changes and P.s_on.changes) or spread < 0.01 or cv > 0.5 * spread:
                    continue
            opts = []
            for sI in I.scales("current"):
                for sP in P.scales("power"):
                    pf = m * sP / sI
                    if not 0.45 <= pf <= 1.03:
                        continue
                    imean, pmean = I.s_on.mean * sI, P.s_on.mean * sP
                    if not (0.02 <= imean <= 400 and 2 <= pmean <= 500_000):
                        continue
                    prior = PRIOR_I.get(sI, 0) + PRIOR_P.get(sP, 0) + (0.5 if pf >= 0.75 else 0)
                    opts.append((prior, sI, sP, pf))
            if not opts:
                continue
            prior, sI, sP, pf = max(opts)
            if both_drop and _same_kind(I, P) and abs(I.address - P.address) <= PHASE_SPAN and _similar(I, P):
                # Três medições iguais lado a lado = as correntes das 3 fases, não corrente × potência.
                # (No 127 V corrente e potência têm números parecidos; aí o terceiro é o fator de potência.)
                third = [Z for Z in loads if Z is not I and Z is not P and Z.dropped and _same_kind(Z, I)
                         and abs(Z.address - I.address) <= PHASE_SPAN and abs(Z.address - P.address) <= PHASE_SPAN
                         and _similar(I, Z) and _similar(P, Z) and not _overlap(Z, I) and not _overlap(Z, P)]
                if third and not any(_looks_like_pf(Z, pf) for Z in third):
                    continue
            score = (3.0 + 0.2 * prior + (1.5 if both_drop else 0) + (0.3 if I.s_on.changes and P.s_on.changes else 0)
                     - 5 * cv - (0.2 if I.typ != "uint16" else 0) - (0.2 if P.typ != "uint16" else 0))
            if best is None or score > best[0]:
                alts_i = sorted({o[1] for o in opts if o[2] == sP} | {sI}, key=lambda s: s != sI)
                alts_p = sorted({o[2] for o in opts if o[1] == sI} | {sP}, key=lambda s: s != sP)
                best = (score, I, P, sI, sP, pf, cv, both_drop, alts_i, alts_p)
    return best


# -- outras fases (equipamento trifásico) ------------------------------------------


PHASE_SPAN = 6          # as medições de cada fase ficam lado a lado no módulo
PHASE_SIMILAR = (0.67, 1.5)


def _same_kind(a: _View, b: _View) -> bool:
    return a.fc == b.fc and a.typ == b.typ and a.order == b.order


def _similar(a: _View, b: _View) -> bool:
    if not a.s_on or not b.s_on or a.s_on.mean <= 0 or b.s_on.mean <= 0:
        return False
    return PHASE_SIMILAR[0] <= b.s_on.mean / a.s_on.mean <= PHASE_SIMILAR[1]


def _looks_like_pf(v: _View, pf: float) -> bool:
    """O registrador, numa escala de fator de potência, dá o FP calculado (potência ÷ tensão × corrente)?"""
    return bool(v.s_on) and any(0.3 <= v.s_on.mean * s <= 1.0 and abs(v.s_on.mean * s - pf) < 0.06
                                for s in (0.001, 0.01))


def _phase_mates(cur: _View, pool: list[_View], exclude: list[_View]) -> list[_View]:
    """As outras DUAS medições de corrente de um equipamento trifásico (uma por fase, ex.: forno).

    Exige a prova do desligamento (as três caíram para zero juntas), o mesmo tipo de dado, valores
    parecidos entre si e endereços vizinhos. Uma "irmã" só não basta: corrente e potência de um
    equipamento de 127 V também têm números parecidos.
    """
    if not cur.dropped or not cur.s_on or cur.s_on.mean <= 0:
        return []
    cands = [v for v in pool
             if v is not cur and v.dropped and _same_kind(v, cur) and abs(v.address - cur.address) <= PHASE_SPAN
             and _similar(cur, v) and not _overlap(v, cur) and not any(_overlap(v, t) for t in exclude)
             and not _alias_of(v, exclude + [cur])]
    cands.sort(key=lambda v: (abs(v.address - cur.address), v.address))
    for i, a in enumerate(cands):
        for b in cands[i + 1:]:
            if not _overlap(a, b) and _similar(a, b) and abs(a.address - b.address) <= PHASE_SPAN                     and not _alias_of(b, [a]):
                return sorted([a, b], key=lambda v: v.address)
    return []


# -- energia ---------------------------------------------------------------------


def _energy_candidates(views: list[_View], taken: list[_View], power_w: float | None, off_effective: bool | None):
    out = []
    for v in views:
        if v.typ == "int16" or any(_overlap(v, t) for t in taken) or _alias_of(v, taken):
            continue
        tl = v.timeline
        if len(tl) < 3:
            continue
        vals = [x for _, x, _ in tl]
        if any(b < a - 1e-9 for a, b in zip(vals, vals[1:])):
            continue  # um contador nunca diminui
        on_pts = [(t, x) for t, x, ph in tl if ph == "on"]
        off_pts = [(t, x) for t, x, ph in tl if ph == "off"]
        if len(on_pts) < 2:
            continue
        inc_on = on_pts[-1][1] - on_pts[0][1]
        dt_on = on_pts[-1][0] - on_pts[0][0]
        if inc_on <= 0 or dt_on <= 0:
            continue
        rate_on = inc_on / dt_on
        steps = sum(1 for (_, a), (_, b) in zip(on_pts, on_pts[1:]) if b > a)
        if len(off_pts) >= 2 and off_effective:
            inc_off = off_pts[-1][1] - off_pts[0][1]
            dt_off = off_pts[-1][0] - off_pts[0][0]
            if dt_off > 0 and inc_off / dt_off > 0.25 * rate_on:
                continue  # continuou subindo com o equipamento desligado: é relógio/contador de outra coisa
        scale = None
        dist = None
        if power_w and power_w > 0:
            est = (power_w / 3_600_000.0) / rate_on       # kWh por unidade do contador
            options = v.scales("energy")
            scale = min(options, key=lambda s: abs(math.log10(est / s)))
            dist = abs(math.log10(est / scale))
            # quanto mais aumentos, mais precisa a comparação (um contador de horas não passa)
            if dist > (0.15 if steps >= 10 else 0.3 if steps >= 3 else 0.5):
                continue
        wide = 0.3 if v.wide_zero else 0.6   # 32 bits com as duas palavras em uso explica melhor os dados
        score = 2.0 + min(steps, 10) * 0.1 + (wide if v.typ == "uint32" else 0) + (0.2 if v.order == "ABCD" else 0)
        if dist is not None:
            score += 1.0 - dist
        out.append((score, v, scale, steps, dist, rate_on))
    out.sort(key=lambda c: -c[0])
    return out


# -- temperatura / FP / relé -----------------------------------------------------


def _temperature_candidates(views: list[_View], taken: list[_View], current: Point | None, slave_off: int):
    out = []
    for v in views:
        if not v.s_on or v.typ == "uint32" or any(_overlap(v, t) for t in taken) or v.byte_packed:
            continue
        if v.present < 0.9 or _alias_of(v, taken):
            continue
        for s in v.scales("temperature"):
            vals = [x * s for x in v.on]
            if not all(5 <= x <= 130 for x in vals):
                continue
            if statistics.pstdev(vals) > 3:
                continue
            mean = statistics.fmean(vals)
            score = 1.0 + (0.6 if v.s_on.changes else 0) + (0.4 if 15 <= mean <= 80 else 0)
            same_type = current is not None and (current.type == v.typ or {current.type, v.typ} <= {"int16", "uint16"})
            same = (current is not None and current.enabled and current.fc == v.fc and same_type
                    and current.address + slave_off == v.address and abs((current.scale or 1) - s) < 1e-12)
            if same:
                score += 2.0
            out.append((score, v, s, same, mean))
    out.sort(key=lambda c: -c[0])
    return out


def _mostly(vals: list, state: bool) -> bool:
    """Quase todas as leituras no estado pedido (tolera uma leitura atrasada), e a última com certeza."""
    hits = sum(1 for v in vals if bool(v) == state)
    return bool(vals) and hits / len(vals) >= 0.8 and bool(vals[-1]) == state and (
        len(vals) - hits <= 1 or hits / len(vals) >= 0.9)


def _relay_candidates(capture: Capture, profile: Profile) -> list[tuple[float, Point, str]]:
    on = capture.phase("on")
    off = capture.phase("off")
    if len(on) < 2 or len(off) < 2:
        return []
    out = []
    relay_addr = profile.address_for(capture.slave_no, profile.relay.address)
    addrs: dict[int, set[int]] = {}
    for s in capture.snapshots:
        for fc, vals in s.values.items():
            addrs.setdefault(fc, set()).update(vals.keys())
    for fc in BIT_FCS:
        for a in sorted(addrs.get(fc, ())):
            on_v = [s.values.get(fc, {}).get(a) for s in on]
            off_v = [s.values.get(fc, {}).get(a) for s in off]
            if None in on_v or None in off_v:
                continue
            if _mostly(on_v, True) and _mostly(off_v, False):
                command_coil = fc == 1 and profile.relay.fc == 5 and a == relay_addr
                # um retorno separado (entrada discreta) prova que o relé mudou; o coil do comando só repete o pedido
                score = 3.0 if fc == 2 else (2.2 if command_coil else 2.0)
                why = ("é o próprio coil do comando do relé" if command_coil else
                       "vale 1 com o equipamento ligado e 0 desligado")
                out.append((score, Point(fc=fc, address=a, type="bool"), why))
    for fc in REG_FCS:
        for a in sorted(addrs.get(fc, ())):
            on_v = [s.values.get(fc, {}).get(a) for s in on]
            off_v = [s.values.get(fc, {}).get(a) for s in off]
            if None in on_v or None in off_v:
                continue
            for bit in range(16):
                if _mostly([(x >> bit) & 1 for x in on_v], True) and _mostly([(x >> bit) & 1 for x in off_v], False):
                    exact = all(x in (0, 1 << bit) for x in on_v + off_v)
                    out.append((2.5 if exact else 1.0, Point(fc=fc, address=a, type="bit", bit=bit),
                                f"o bit {bit} vale 1 com o equipamento ligado e 0 desligado"))
    out.sort(key=lambda c: -c[0])
    return out


# -- conferência do mapa atual ---------------------------------------------------


def _series_for_point(capture: Capture, p: Point, slave_off: int, phase: str) -> list[float] | None:
    n = p.count
    out = []
    addr = p.address + slave_off
    for s in capture.phase(phase):
        vals = s.values.get(p.fc, {})
        regs = [vals.get(addr + i) for i in range(n)]
        if any(r is None for r in regs):
            continue   # aquela rodada falhou; não quer dizer que o endereço não existe
        if p.fc in BIT_FCS:
            out.append(float(bool(regs[0])))
        else:
            x = decode(regs, p.type, p.word_order, p.bit)
            out.append(float(x) * (p.scale or 1.0) + p.offset if not isinstance(x, bool) else float(x))
    return out


def _check_current_profile(capture: Capture, profile: Profile, load_seen: bool,
                           power_w: float | None = None) -> dict[str, PointCheck]:
    checks: dict[str, PointCheck] = {}
    on = capture.phase("on")
    span_s = (on[-1].t - on[0].t) if len(on) >= 2 else 0.0
    expected_wh = (power_w or 0.0) * span_s / 3600.0
    off = profile.address_for(capture.slave_no, 0)
    for key, p in profile.points.items():
        if not p.enabled or key not in MEASUREMENTS:
            continue
        name = MEASUREMENTS[key][0]
        ser = _series_for_point(capture, p, off, "on")
        if not ser:
            checks[key] = PointCheck(key, "sem dados", f"{name}: o endereço {p.address} (função {p.fc:02d}) não "
                                                       "existe neste módulo.")
            continue
        if not ser:
            checks[key] = PointCheck(key, "indefinido", f"{name}: sem leituras.")
            continue
        mean = statistics.fmean(ser)
        unit = MEASUREMENTS[key][1]
        if key == "voltage":
            ok = all(85 <= x <= 265 or 340 <= x <= 460 for x in ser)
            checks[key] = PointCheck(key, "ok" if ok else "errado",
                                     f"{name}: lia {_fmt(mean, 1)} {unit}" + ("" if ok else " — não é uma tensão de rede."))
        elif key in CURRENT_KEYS or key == "power":
            if load_seen and all(x == 0 for x in ser):
                checks[key] = PointCheck(key, "errado", f"{name}: ficou em 0 com o equipamento consumindo.")
            else:
                checks[key] = PointCheck(key, "indefinido", f"{name}: lia {_fmt(mean)} {unit}.")
        elif key == "energy":
            if any(b < a for a, b in zip(ser, ser[1:])):
                checks[key] = PointCheck(key, "errado", f"{name}: o valor diminuiu durante o teste — não é um "
                                                        "contador de energia.")
            elif load_seen and len(set(ser)) == 1:
                step_wh = abs(p.scale or 1.0) * 1000.0      # quanto 1 unidade do contador vale, em Wh
                if expected_wh >= 3 * step_wh:
                    checks[key] = PointCheck(
                        key, "errado", f"{name}: ficou parado em {_fmt(ser[0])} kWh enquanto o equipamento consumia "
                                       f"(~{_fmt(expected_wh, 1)} Wh no teste) — por isso o consumo aparecia zerado.")
                else:
                    checks[key] = PointCheck(
                        key, "indefinido", f"{name}: não mudou, mas o teste foi curto para a resolução do contador "
                                           f"({_fmt(step_wh, 1)} Wh por unidade). Use a leitura longa para conferir.")
            else:
                checks[key] = PointCheck(key, "indefinido", f"{name}: lia {_fmt(mean)} kWh.")
        elif key == "temperature":
            ok = all(-20 <= x <= 150 for x in ser)
            checks[key] = PointCheck(key, "ok" if ok else "errado",
                                     f"{name}: lia {_fmt(mean, 1)} °C" + ("" if ok else " — valor fora do normal."))
        elif key == "power_factor":
            ok = all(0 <= x <= 1.0 for x in ser)
            checks[key] = PointCheck(key, "ok" if ok else "errado",
                                     f"{name}: lia {_fmt(mean)}" + ("" if ok else " — fora de 0 a 1."))
        elif key == "relay_state":
            checks[key] = PointCheck(key, "indefinido", f"{name}: lia {'ligado' if mean >= 0.5 else 'desligado'}.")
    return checks


# -- análise principal -------------------------------------------------------------


def analyze(capture: Capture, profile: Profile) -> DiscoveryResult:
    views = _build_views(capture)
    has_off = len(capture.phase("off")) >= 2
    messages: list[str] = []
    sug: dict[str, Suggestion] = {}
    taken: list[_View] = []
    slave_off = profile.address_for(capture.slave_no, 0)

    def base_point(view: _View, scale: float, **kw) -> Point:
        p = _point(view, scale, **kw)
        p.address = view.address - slave_off
        return p

    if len(capture.phase("on")) < 2:
        raise DiscoveryError("Poucas leituras com o equipamento ligado para analisar.")

    # A temperatura que o mapa atual já lê com valor plausível fica reservada antes de tudo:
    # 355 (35,5 °C) também "parece" uma tensão de 355 V.
    reserved: list[_View] = []
    cur_t = profile.points.get("temperature")
    if cur_t and cur_t.enabled and cur_t.fc in REG_FCS:
        for v in views:
            same_type = cur_t.type == v.typ or {cur_t.type, v.typ} <= {"int16", "uint16"}
            if (v.fc == cur_t.fc and v.address == cur_t.address + slave_off and same_type and v.on
                    and v.present >= 0.9 and all(5 <= x * (cur_t.scale or 1) <= 130 for x in v.on)):
                reserved.append(v)
                break
    views_free = [v for v in views if not any(_overlap(v, r) for r in reserved) and not _alias_of(v, reserved)]

    # tensão de referência (a melhor candidata), usada para casar corrente × potência
    v_cands = _voltage_candidates(views_free)
    v_best = v_cands[0] if v_cands else None
    v_ref = {t: x * v_best[2] for t, x in v_best[1].on_by_t.items()} if v_best else None
    nominal = statistics.fmean(v_ref.values()) if v_ref else 220.0

    loads = _load_views([v for v in views_free if not (v_best and _overlap(v, v_best[1]))])
    pair = _find_pair(loads, v_ref, nominal)
    load_seen = bool(pair) or any(v.dropped for v in loads)
    off_effective: bool | None = None
    if has_off:
        off_effective = bool(pair and (pair[1].dropped or pair[2].dropped)) or any(v.dropped for v in loads)

    power_mean_w: float | None = None
    if pair:
        score, I, P, sI, sP, pf, cv, both_drop, alts_i, alts_p = pair
        conf = "alta" if both_drop and cv < 0.06 else "média"
        how = (f"potência ÷ (tensão × corrente) dá {_fmt(pf)} em todas as leituras (fator de potência)"
               + ("; as duas caíram para zero ao desligar" if both_drop else ""))
        sug["current"] = Suggestion("current", base_point(I, sI), conf, f"Corrente: {how}.",
                                    I.s_on.mean, I.s_off.mean if I.s_off else None, alts_i)
        sug["power"] = Suggestion("power", base_point(P, sP), conf, f"Potência: {how}.",
                                  P.s_on.mean, P.s_off.mean if P.s_off else None, alts_p)
        taken += [I, P]
        power_mean_w = P.s_on.mean * sP
    else:
        dropped = [v for v in loads if v.dropped]
        trio = next((d for d in sorted(dropped, key=lambda v: (v.fc, v.address)) if _phase_mates(d, dropped, [])),
                    None)
        if trio is not None:
            sug["current"] = Suggestion(
                "current", base_point(trio, list(trio.scales("current"))[0]), "média",
                "Corrente — medição 1: três medições lado a lado caíram para zero juntas ao desligar, com valores "
                "parecidos: parecem as correntes das 3 fases. Confira com o alicate.",
                trio.s_on.mean, trio.s_off.mean if trio.s_off else None, list(trio.scales("current")))
            taken.append(trio)
        elif dropped:
            d = dropped[0]
            scales = list(d.scales("current"))
            sug["current"] = Suggestion(
                "current", base_point(d, scales[0]), "média",
                "Caiu para zero quando o equipamento desligou. Pode ser corrente OU potência: compare o valor com "
                "um alicate amperímetro (A) ou com a potência da placa do equipamento (W).",
                d.s_on.mean, d.s_off.mean if d.s_off else None, scales, ambiguous_with="power")
            taken.append(d)
        elif loads and not has_off:
            messages.append("Sem a leitura com o equipamento desligado não deu para ter certeza de qual valor é a "
                            "corrente. Rode de novo escolhendo uma forma de desligar o equipamento.")

    # Outras fases: medições de corrente vizinhas que caíram junto (forno trifásico: uma por fase).
    three_phase = False
    cur_sug = sug.get("current")
    cur_view = next((t for t in taken if cur_sug and t.address == cur_sug.point.address + slave_off
                     and t.fc == cur_sug.point.fc), None)
    phases = _phase_mates(cur_view, loads, taken) if cur_view is not None and has_off else []
    if phases:
        three_phase = True
        vals = [cur_sug.value()] + [ph.s_on.mean * cur_sug.point.scale for ph in phases]
        each = " + ".join(_fmt(x, 1) for x in vals)
        for key, ph in zip(("current_2", "current_3"), phases):
            sug[key] = Suggestion(
                key, base_point(ph, cur_sug.point.scale), "média",
                f"Corrente — medição {key[-1]}: caiu para zero junto com a corrente, com valor parecido e no endereço "
                f"vizinho. Parece a medição de outra fase (equipamento trifásico, ex.: forno). A corrente do "
                f"equipamento passa a ser a soma ({each} A). Confira com o alicate em cada fase.",
                ph.s_on.mean, ph.s_off.mean if ph.s_off else None, list(ph.scales("current")))
            taken.append(ph)
        messages.append(f"Foram achadas 3 medições de corrente (uma por fase): o equipamento parece trifásico. A "
                        f"corrente mostrada passa a ser a soma delas ({each} A). Se antes a corrente parecia baixa, "
                        "era porque só uma fase era lida.")
        pw = sug.get("power")
        if pw is not None:
            # a potência casou com a corrente de UMA fase: é a potência dessa fase, não a do equipamento
            pw.confidence = "baixa"
            pw.reason += (" Atenção: ela combina com a medição 1 sozinha, então deve ser a potência de UMA fase. "
                          "Deixe desmarcada para o app calcular a potência pelas 3 correntes.")
            power_mean_w = None   # recalculada abaixo pelas 3 correntes

    if v_best:
        score, vv, vs, why = v_best
        if not any(_overlap(vv, t) for t in taken):
            conf = "alta" if vv.s_on.changes and (pair or has_off) else ("média" if vv.s_on.changes else "baixa")
            sug["voltage"] = Suggestion("voltage", base_point(vv, vs), conf, f"Tensão: {why}.",
                                        vv.s_on.mean, vv.s_off.mean if vv.s_off else None, list(vv.scales("voltage")))
            taken.append(vv)

    if power_mean_w is None and "current" in sug:
        cs = [sug[k].value() or 0 for k in CURRENT_KEYS if k in sug]
        volts = sug["voltage"].value() if "voltage" in sug else 220.0
        power_mean_w = statistics.fmean(cs) * (volts or 220.0) * (math.sqrt(3) if three_phase else 1.0)

    e_cands = _energy_candidates(views_free, taken, power_mean_w, off_effective)
    if e_cands:
        score, ev, es, steps, dist, rate = e_cands[0]
        if es is None:
            es = ev.scales("energy")[0]
            conf, extra = "baixa", " A escala não pôde ser confirmada (sem potência medida)."
        elif steps >= 10 and dist is not None and dist < 0.1 and off_effective:
            conf, extra = "alta", ""
        elif steps >= 3:
            conf, extra = "média", ""
        else:
            conf, extra = "baixa", " Poucos aumentos no teste: rode a leitura longa para ter certeza."
        sug["energy"] = Suggestion(
            "energy", base_point(ev, es), conf,
            f"Contador de energia: só aumentou durante o teste ({steps} aumentos com o equipamento ligado)"
            + (", parou com ele desligado" if off_effective else "")
            + (f"; o ritmo bate com a potência medida (escala {es:g} kWh por unidade)." if dist is not None else ".")
            + extra, ev.s_on.mean if ev.s_on else None, ev.s_off.mean if ev.s_off else None,
            list(ev.scales("energy")))
        taken.append(ev)
    elif power_mean_w:
        messages.append("Nenhum contador de energia mudou durante o teste (ele pode ter pouca resolução). Sem "
                        "problema: o consumo é calculado pela potência. Para procurar o contador, rode a leitura longa.")

    t_cands = _temperature_candidates(reserved or views_free, taken, cur_t, slave_off)
    if t_cands:
        score, tv, ts, same, mean = t_cands[0]
        conf = "alta" if same else ("média" if tv.s_on.changes else "baixa")
        why = (f"Temperatura: {_fmt(mean, 1)} °C" + (" — é o endereço que o app já usava e o valor é plausível."
                                                     if same else (", varia pouco entre as leituras." if tv.s_on.changes
                                                                   else ". Valor constante: confira no visor.")))
        tp = base_point(tv, ts)
        if tp.type == "uint16":
            tp.type = "int16"   # igual enquanto positivo, e aceita temperaturas abaixo de zero
        sug["temperature"] = Suggestion("temperature", tp, conf, why,
                                        tv.s_on.mean, tv.s_off.mean if tv.s_off else None,
                                        list(tv.scales("temperature")))
        taken.append(tv)

    if all(k in sug for k in ("current", "power")) and "voltage" in sug and sug["power"].confidence == "alta":
        i, p, v = sug["current"].value(), sug["power"].value(), sug["voltage"].value()
        if i and v:
            pf_calc = p / (v * i)
            for vw in views:
                if not vw.s_on or vw.typ in ("uint32", "int16") or any(_overlap(vw, t) for t in taken):
                    continue
                if vw.present < 0.9 or vw.byte_packed or _alias_of(vw, taken):
                    continue
                for s in vw.scales("power_factor"):
                    vals = [x * s for x in vw.on]
                    if all(0.3 <= x <= 1.0 for x in vals) and abs(statistics.fmean(vals) - pf_calc) < 0.06:
                        sug["power_factor"] = Suggestion(
                            "power_factor", base_point(vw, s), "média",
                            f"Fator de potência: {_fmt(statistics.fmean(vals))}, igual ao calculado pela potência "
                            f"÷ (tensão × corrente) ({_fmt(pf_calc)}).", vw.s_on.mean, None, list(vw.scales("power_factor")))
                        taken.append(vw)
                        break
                if "power_factor" in sug:
                    break

    if off_effective:
        r_cands = _relay_candidates(capture, profile)
        if r_cands:
            score, rp, why = r_cands[0]
            rp.address -= slave_off
            sug["relay_state"] = Suggestion("relay_state", rp, "alta" if score >= 2 else "média",
                                            f"Estado do relé: {why}.", 1.0, 0.0)

    checks = _check_current_profile(capture, profile, load_seen, power_mean_w)
    power_from_current = "current" in sug and ("power" not in sug or (three_phase and sug["power"].confidence == "baixa"))

    if has_off:
        if off_effective:
            if capture.off_method == "app":
                messages.insert(0, "O comando de desligar do app funcionou: as medidas do equipamento caíram para "
                                   "zero e voltaram depois.")
        else:
            messages.insert(0, "Ao desligar, nenhuma medida caiu para zero. O equipamento pode não ter desligado "
                               "(confira o comando do relé no perfil) ou o módulo mede antes do relé.")
    if "current" not in sug and "power" not in sug:
        messages.append("Não deu para identificar a corrente nem a potência. O equipamento estava funcionando "
                        "(consumindo energia) durante o teste? Rode de novo com a máquina em operação.")
    if power_from_current:
        messages.append("Não foi encontrada uma potência medida pelo módulo. O app vai calcular a potência pela "
                        f"corrente × {_fmt(nominal, 0)} V, e o consumo a partir dela.")
    wrong = [c for c in checks.values() if c.verdict == "errado"]
    why_zero = [c.message for c in wrong if c.key in ("current", "power", "energy")]
    others = [c.message for c in wrong if c.key not in ("current", "power", "energy")]
    if why_zero:
        messages.insert(0, "Por que o consumo aparecia zerado — no mapa que estava em uso: " + " ".join(why_zero))
    if others:
        messages.append("Também estava errado no mapa antigo: " + " ".join(others))

    return DiscoveryResult(sug, checks, power_from_current, round(nominal, 1) if v_ref else 220.0,
                           off_effective, messages, capture, three_phase=three_phase,
                           address_base=profile.address_base if profile.address_base in (0, 1) else 0)


# ---------------------------------------------------------------------------
# Aplicar e relatar
# ---------------------------------------------------------------------------


def apply_to_profile(base: Profile, result: DiscoveryResult, chosen: dict[str, Point],
                     power_from_current: bool, nominal_voltage_v: float | None = None,
                     nominal_pf: float | None = None, three_phase: bool | None = None) -> Profile:
    """Novo perfil = perfil atual + o que o usuário aceitou. Medidas que o teste mostrou
    estarem erradas (ex.: contador parado) e que não foram substituídas são desativadas."""
    p = copy.deepcopy(base)
    for key in MEASUREMENTS:
        if key in chosen:
            np = copy.deepcopy(chosen[key])
            np.enabled = True
            p.points[key] = np
        else:
            chk = result.checks.get(key)
            if chk and chk.verdict in ("errado", "sem dados") and key in p.points:
                p.points[key].enabled = False
    p.power_from_current = bool(power_from_current) and not (
        "power" in p.points and p.points["power"].enabled)
    if nominal_voltage_v:
        p.nominal_voltage_v = float(nominal_voltage_v)
    if nominal_pf:
        p.nominal_pf = float(nominal_pf)
    if three_phase is not None:
        p.three_phase = bool(three_phase)
    p.confirmed = False
    stamp = result.capture.started_at.strftime("%d/%m/%Y %H:%M")
    note = f"Mapa descoberto automaticamente em {stamp} (slave {result.capture.slave_no})."
    p.notes = (p.notes + "\n" + note).strip() if p.notes else note
    return p


def report_text(result: DiscoveryResult, master_name: str = "", equipment_name: str = "",
                app_version: str = "") -> str:
    c = result.capture
    lines = [
        "PREDICT EYE — DESCOBERTA AUTOMÁTICA DO MAPA DE REGISTRADORES",
        f"Data: {c.started_at:%d/%m/%Y %H:%M:%S}" + (f"   ·   versão {app_version}" if app_version else ""),
        f"Master: {master_name} {c.host}:{c.port} ({'Modbus TCP' if c.framing == 'tcp' else 'RTU sobre TCP'})",
        f"Equipamento: {equipment_name or '—'}   ·   slave {c.slave_no} (Unit ID {c.unit})",
        f"Comparação desligado: {dict(app='pelo app', manual='na máquina', none='não feita').get(c.off_method, c.off_method)}"
        + ("" if c.relay_restored is None else f"   ·   religado pelo app: {'sim' if c.relay_restored else 'NÃO'}"),
        f"Leituras: {len(c.phase('on'))} ligado, {len(c.phase('off'))} desligado",
        "Faixas lidas: " + (", ".join(f"FC{r.fc:02d} {r.start}–{r.end}" for r in c.ranges) or "nenhuma"),
    ]
    if result.address_base:
        lines.append("Numeração: o RESULTADO usa a do perfil (começa em 1); as LEITURAS CRUAS usam a do protocolo "
                     "(começa em 0).")
    lines += [
        "",
        "== RESULTADO ==",
    ]
    for key in MEASUREMENTS:
        s = result.suggestions.get(key)
        if not s:
            continue
        p = s.point
        where = f"FC{p.fc:02d} end. {p.address} {p.type}" + (f" {p.word_order}" if p.count == 2 else "") + (
            f" bit {p.bit}" if p.type == "bit" else "") + (f" escala {p.scale:g}" if p.fc in REG_FCS else "")
        lines.append(f"- {MEASUREMENTS[key][0]} [{s.confidence}] {where} → {_fmt(s.value())} {MEASUREMENTS[key][1]}")
        lines.append(f"    {s.reason}")
    if result.power_from_current:
        lines.append(f"- Potência calculada pela corrente × {result.nominal_voltage_v:g} V"
                     + (" (trifásico: × 1,73, média das fases)" if result.three_phase else ""))
    for m in result.messages:
        lines.append(f"* {m}")
    lines += ["", "== MAPA QUE ESTAVA EM USO =="]
    for chk in result.checks.values():
        lines.append(f"- [{chk.verdict}] {chk.message}")
    lines += ["", "== EVENTOS ==", *c.events, "", "== LEITURAS CRUAS (ligado | desligado) =="]
    on, off = c.phase("on"), c.phase("off")
    for fc in sorted({r.fc for r in c.ranges}):
        addrs = sorted({a for s in c.snapshots for a in s.values.get(fc, {})})
        zeros = []
        lines.append(f"-- função {FC_NAMES[fc]}")
        for a in addrs:
            v_on = [s.values.get(fc, {}).get(a) for s in on]
            v_off = [s.values.get(fc, {}).get(a) for s in off]
            if all(not x for x in v_on + v_off):
                zeros.append(a)
                continue
            fmt = lambda xs: " ".join("·" if x is None else str(x) for x in xs)  # noqa: E731
            lines.append(f"{a:5d}: {fmt(v_on)}" + (f"  |  {fmt(v_off)}" if off else ""))
        if zeros:
            lines.append("   sempre 0: " + _compress(zeros))
    return "\n".join(lines) + "\n"


def _compress(nums: list[int]) -> str:
    out = []
    start = prev = None
    for n in nums:
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append(f"{start}" if start == prev else f"{start}–{prev}")
            start = prev = n
    if start is not None:
        out.append(f"{start}" if start == prev else f"{start}–{prev}")
    return ", ".join(out)
