"""Aprender com o sistema antigo: escuta PASSIVA do Modbus na rede deste PC.

Quando o Predict Eye roda no mesmo PC do sistema antigo, ele consegue "ouvir" (sem enviar nada)
os pedidos que o sistema antigo manda aos módulos. A pessoa desliga e religa um equipamento pelo
sistema antigo; o app compara o que foi gravado em cada momento e descobre o comando exato:
trava de escrita, endereço e valores de ligar/desligar. De quebra, registra o que o sistema antigo
LÊ (endereços e valores), o que ajuda a montar o mapa das medidas.

A escuta usa o recurso do próprio Windows (soquete "raw" com SIO_RCVALL), que exige administrador:
roda num processo separado (PredictEye.exe --escutar …), com o aviso do UAC, e grava o que ouve
num arquivo .jsonl na pasta de logs. A tela lê esse arquivo ao vivo.
"""

from __future__ import annotations

import json
import select
import socket
import struct
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ..modbus.client import crc16

DEFAULT_PORTS = [502, 1470, 4001, 5000, 8000, 10001]
WRITE_FCS = (5, 6, 15, 16)


# ---------------------------------------------------------------------------
# Decodificação: IPv4 → TCP → Modbus (TCP ou RTU sobre TCP)
# ---------------------------------------------------------------------------


def parse_ipv4_tcp(pkt: bytes) -> tuple[str, int, str, int, bytes] | None:
    """(ip_origem, porta_origem, ip_destino, porta_destino, dados) de um pacote IPv4/TCP, ou None."""
    if len(pkt) < 20 or pkt[0] >> 4 != 4:
        return None
    ihl = (pkt[0] & 0x0F) * 4
    total = struct.unpack(">H", pkt[2:4])[0] or len(pkt)
    if ihl < 20 or pkt[9] != 6 or len(pkt) < ihl + 20:
        return None
    src = socket.inet_ntoa(pkt[12:16])
    dst = socket.inet_ntoa(pkt[16:20])
    tcp = pkt[ihl:min(total, len(pkt))]
    if len(tcp) < 20:
        return None
    sport, dport = struct.unpack(">HH", tcp[:4])
    off = (tcp[12] >> 4) * 4
    if off < 20 or off > len(tcp):
        return None
    return src, sport, dst, dport, bytes(tcp[off:])


def _rtu_len(buf: bytes, request: bool) -> int | None:
    """Tamanho do quadro RTU que começa em buf (pelo código de função), ou None se não dá para saber."""
    if len(buf) < 2:
        return None
    fc = buf[1]
    if fc & 0x80:
        return 5
    if request:
        if fc in (1, 2, 3, 4, 5, 6):
            return 8
        if fc in (15, 16):
            return 9 + buf[6] if len(buf) >= 7 else None
        return None
    if fc in (1, 2, 3, 4):
        return 5 + buf[2] if len(buf) >= 3 else None
    if fc in (5, 6, 15, 16):
        return 8
    return None


def _pdu_info(unit: int, pdu: bytes, request: bool) -> dict | None:
    if not pdu:
        return None
    fc = pdu[0]
    info: dict = {"unit": unit, "fc": fc & 0x7F}
    if fc & 0x80:
        info["exception"] = pdu[1] if len(pdu) > 1 else None
        return info
    try:
        if request:
            if fc in (1, 2, 3, 4):
                info["addr"], info["count"] = struct.unpack(">HH", pdu[1:5])
            elif fc in (5, 6):
                info["addr"], v = struct.unpack(">HH", pdu[1:5])
                info["value"] = (1 if v == 0xFF00 else 0) if fc == 5 else v
            elif fc == 16:
                info["addr"], n, nb = struct.unpack(">HHB", pdu[1:6])
                info["values"] = list(struct.unpack(f">{n}H", pdu[6:6 + 2 * n]))
            elif fc == 15:
                info["addr"], n, nb = struct.unpack(">HHB", pdu[1:6])
                bits = []
                for byte in pdu[6:6 + nb]:
                    bits += [(byte >> i) & 1 for i in range(8)]
                info["values"] = bits[:n]
            else:
                return None
        else:
            if fc in (3, 4):
                nb = pdu[1]
                info["values"] = list(struct.unpack(f">{nb // 2}H", pdu[2:2 + nb]))
            elif fc in (1, 2):
                nb = pdu[1]
                bits = []
                for byte in pdu[2:2 + nb]:
                    bits += [(byte >> i) & 1 for i in range(8)]
                info["values"] = bits
            elif fc in (5, 6):
                info["addr"], v = struct.unpack(">HH", pdu[1:5])
                info["value"] = (1 if v == 0xFF00 else 0) if fc == 5 else v
            elif fc in (15, 16):
                info["addr"], info["count"] = struct.unpack(">HH", pdu[1:5])
            else:
                return None
    except (struct.error, IndexError):
        return None
    return info


def parse_modbus(payload: bytes, request: bool) -> list[dict]:
    """Mensagens Modbus num trecho de dados TCP (pode haver mais de uma). Tenta Modbus TCP e RTU."""
    out: list[dict] = []
    # Modbus TCP (cabeçalho MBAP: transação, protocolo 0, tamanho, unit)
    pos = 0
    while len(payload) - pos >= 8:
        tid, proto, length, unit = struct.unpack(">HHHB", payload[pos:pos + 7])
        if proto != 0 or length < 2 or pos + 6 + length > len(payload):
            break
        info = _pdu_info(unit, payload[pos + 7:pos + 6 + length], request)
        if info is None:
            break
        info["framing"] = "tcp"
        info["tid"] = tid
        out.append(info)
        pos += 6 + length
    if out and pos == len(payload):
        return out
    # RTU sobre TCP (com CRC)
    out = []
    pos = 0
    while pos < len(payload):
        n = _rtu_len(payload[pos:], request)
        if n is None or pos + n > len(payload):
            break
        frame = payload[pos:pos + n]
        if struct.unpack("<H", frame[-2:])[0] != crc16(frame[:-2]):
            break
        info = _pdu_info(frame[0], frame[1:-2], request)
        if info is None:
            break
        info["framing"] = "rtu"
        out.append(info)
        pos += n
    return out


class Decoder:
    """Pacotes → eventos. Junta cada resposta de leitura com o pedido, para saber o endereço lido."""

    def __init__(self, ports: Iterable[int]):
        self.ports = set(ports)
        self._pending: dict[tuple, dict] = {}

    def feed(self, pkt: bytes, t: float | None = None) -> list[dict]:
        p = parse_ipv4_tcp(pkt)
        if p is None:
            return []
        src, sport, dst, dport, data = p
        if not data:
            return []
        if dport in self.ports:
            request, module, client = True, f"{dst}:{dport}", (src, sport)
        elif sport in self.ports:
            request, module, client = False, f"{src}:{sport}", (dst, dport)
        else:
            return []
        t = time.time() if t is None else t
        events = []
        for msg in parse_modbus(data, request):
            key = (module, client, msg["unit"], msg["fc"], msg.get("tid"))
            if request:
                if msg["fc"] in WRITE_FCS:
                    vals = msg.get("values")
                    events.append({"kind": "write", "t": t, "module": module, "unit": msg["unit"], "fc": msg["fc"],
                                   "addr": msg["addr"], "value": msg.get("value"), "values": vals,
                                   "framing": msg["framing"]})
                    if "addr" in msg:
                        self._pending.pop(key, None)
                elif "addr" in msg:
                    self._pending[key] = msg
            else:
                if "exception" in msg:
                    events.append({"kind": "exception", "t": t, "module": module, "unit": msg["unit"],
                                   "fc": msg["fc"], "code": msg["exception"], "framing": msg["framing"]})
                    continue
                req = self._pending.pop(key, None)
                if msg["fc"] in (1, 2, 3, 4) and req is not None:
                    n = req.get("count") or 0
                    events.append({"kind": "read", "t": t, "module": module, "unit": msg["unit"], "fc": msg["fc"],
                                   "addr": req["addr"], "count": n, "values": (msg.get("values") or [])[:n],
                                   "framing": msg["framing"]})
                elif msg["fc"] in (5, 6):
                    # eco da escrita: confirma (útil se o pedido não foi visto)
                    events.append({"kind": "write_ack", "t": t, "module": module, "unit": msg["unit"],
                                   "fc": msg["fc"], "addr": msg["addr"], "value": msg.get("value"),
                                   "framing": msg["framing"]})
        return events


# ---------------------------------------------------------------------------
# Escuta (processo de administrador)
# ---------------------------------------------------------------------------


def open_sniffers(local_ips: list[str]) -> tuple[list[socket.socket], list[str]]:
    """Um soquete de escuta por placa de rede (exige administrador). Placa que não aceita escuta
    (VPN, Hyper-V…) é pulada. Retorna (soquetes, problemas). Sem nenhuma: levanta o último erro."""
    socks, problems = [], []
    last: OSError | None = None
    for ip in local_ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_IP)
        except OSError as exc:      # sem administrador: nem cria o soquete
            last = exc
            if isinstance(exc, PermissionError):
                break
            continue
        try:
            s.bind((ip, 0))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_HDRINCL, 1)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
            except OSError:
                pass
            s.ioctl(socket.SIO_RCVALL, socket.RCVALL_ON)
        except OSError as exc:
            s.close()
            last = exc
            problems.append(f"{ip}: {exc}")
            continue
        socks.append(s)
    if not socks and last is not None:
        raise last
    return socks, problems


def run_capture(out_path: Path, stop_path: Path, ports: list[int], max_seconds: float,
                sources: list | None = None, clock: Callable[[], float] = time.time) -> int:
    """Escuta até aparecer o arquivo de parada (ou o tempo acabar) e grava eventos em JSON por linha."""
    from .netscan import local_ipv4

    out_path = Path(out_path)
    with out_path.open("a", encoding="utf-8") as out:
        def emit(ev: dict) -> None:
            out.write(json.dumps(ev, ensure_ascii=False) + "\n")
            out.flush()

        problems: list[str] = []
        try:
            if sources is not None:
                socks = sources
            else:
                socks, problems = open_sniffers(local_ipv4())
        except PermissionError:
            emit({"kind": "error", "t": clock(), "msg": "A escuta precisa de permissão de administrador."})
            return 5
        except OSError as exc:
            emit({"kind": "error", "t": clock(), "msg": f"Não foi possível escutar a rede: {exc}"})
            return 6
        if not socks:
            emit({"kind": "error", "t": clock(), "msg": "Nenhuma placa de rede encontrada neste PC."})
            return 7
        dec = Decoder(ports)
        packets = modbus = bad = 0
        # Leituras do sistema antigo se repetem o tempo todo (dezenas por segundo numa fábrica grande):
        # grava uma por endereço só quando os valores mudam, ou a cada 30 s. Escritas: todas.
        read_seen: dict[tuple, tuple[float, list]] = {}
        emit({"kind": "started", "t": clock(), "interfaces": len(socks), "skipped": problems})
        end = clock() + max_seconds
        last_stat = 0.0
        try:
            while clock() < end and not Path(stop_path).exists():
                ready, _, _ = select.select(socks, [], [], 0.3) if sources is None else (socks, None, None)
                for s in ready:
                    try:
                        pkt = s.recv(65535)
                    except (BlockingIOError, socket.timeout):
                        continue
                    except OSError:
                        continue
                    if not pkt:
                        continue
                    packets += 1
                    try:
                        evs = dec.feed(pkt, clock())
                    except Exception:   # pacote estranho: pula, nunca derruba a escuta
                        bad += 1
                        continue
                    for ev in evs:
                        modbus += 1
                        if ev.get("kind") == "read":
                            key = (ev["module"], ev["unit"], ev["fc"], ev["addr"], ev["count"])
                            last = read_seen.get(key)
                            if last and ev["t"] - last[0] < 30 and (last[1] == ev["values"] or ev["t"] - last[0] < 2):
                                continue
                            read_seen[key] = (ev["t"], ev["values"])
                        emit(ev)
                now = clock()
                if now - last_stat >= 1.0:
                    last_stat = now
                    emit({"kind": "stat", "t": now, "packets": packets, "modbus": modbus})
                if sources is not None and all(getattr(s, "exhausted", False) for s in socks):
                    time.sleep(0.05)
        finally:
            for s in socks:
                try:
                    if sources is None:
                        s.ioctl(socket.SIO_RCVALL, socket.RCVALL_OFF)
                    s.close()
                except OSError:
                    pass
            emit({"kind": "stopped", "t": clock(), "packets": packets, "modbus": modbus})
    return 0


def capture_cli(args: list[str]) -> int:
    """PredictEye.exe --escutar <saida.jsonl> <parar.flag> <portas,separadas> <segundos>"""
    try:
        out, stop, ports, secs = Path(args[0]), Path(args[1]), [int(p) for p in args[2].split(",") if p], float(args[3])
    except (IndexError, ValueError):
        return 2
    if out.suffix != ".jsonl" or not out.name.startswith("escuta_") or not out.parent.is_dir():
        return 2   # só grava o arquivo de escuta, na pasta de logs
    return run_capture(out, stop, ports or DEFAULT_PORTS, min(max(secs, 10.0), 1800.0))


def read_events(path: Path, offset: int = 0) -> tuple[list[dict], int]:
    """Eventos novos do arquivo a partir do byte `offset`. Só linhas completas: uma linha que o
    processo de escuta ainda está escrevendo fica para a próxima leitura."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    end = data.rfind(b"\n")
    if end < 0:
        return [], offset
    out = []
    for ln in data[:end].split(b"\n"):
        try:
            out.append(json.loads(ln.decode("utf-8", errors="replace")))
        except ValueError:
            continue
    return out, offset + end + 1


# ---------------------------------------------------------------------------
# Análise: o que o sistema antigo fez para desligar e para ligar
# ---------------------------------------------------------------------------


@dataclass
class LearnedCommand:
    module: str
    unit: int
    fc: int                      # 5 (coil) ou 6 (registrador)
    address: int
    off_value: int | None
    on_value: int | None
    unlock: tuple[int, int] | None = None     # (endereço, valor) gravado antes do comando
    confident: bool = True
    explanation: str = ""
    off_writes: list[dict] = field(default_factory=list)
    on_writes: list[dict] = field(default_factory=list)


def _flatten(writes: list[dict]) -> list[tuple[int, int, int, int, int]]:
    """(função original, função simples 5/6, endereço, valor, quantos registradores na mesma escrita)."""
    out = []
    for w in writes:
        if w["fc"] in (5, 6):
            out.append((w["fc"], w["fc"], w["addr"], int(w["value"]), 1))
        elif w["fc"] in (15, 16):
            single = 5 if w["fc"] == 15 else 6
            vals = w.get("values") or []
            for i, v in enumerate(vals):
                out.append((w["fc"], single, w["addr"] + i, int(v), len(vals)))
    return out


def _periodic_keys(writes: list[dict]) -> set[tuple[int, int]]:
    """Endereços que o sistema antigo grava sozinho, de tempos em tempos (contador de vida, relógio…).
    Um clique gera uma ou duas escritas por endereço; isso não é comando."""
    per_key: dict[tuple[int, int], list[int]] = {}
    for _o, fc, a, v, _n in _flatten(writes):
        per_key.setdefault((fc, a), []).append(v)
    return {k for k, vals in per_key.items() if len(vals) > 4 or len(set(vals)) > 2}


def learn_command(events: list[dict], off_window: tuple[float, float],
                  on_window: tuple[float, float] | None) -> LearnedCommand | None:
    """Compara as escritas feitas pelo sistema antigo ao DESLIGAR e ao LIGAR."""
    writes = [e for e in events if e.get("kind") == "write"]
    if not writes:   # só os ecos (resposta do módulo) foram vistos
        writes = [dict(e, kind="write") for e in events if e.get("kind") == "write_ack"]
    periodic = _periodic_keys(writes)
    off = [w for w in writes if off_window[0] <= w["t"] <= off_window[1]]
    on = [w for w in writes if on_window and on_window[0] <= w["t"] <= on_window[1]]
    off = [w for w in off if any((fc, a) not in periodic for _o, fc, a, _v, _n in _flatten([w]))]
    if not off:
        return None
    # o equipamento comandado: o (módulo, slave) que mais recebeu escritas ao desligar
    target = Counter((w["module"], w["unit"]) for w in off).most_common(1)[0][0]
    off = [w for w in off if (w["module"], w["unit"]) == target]
    on = [w for w in on if (w["module"], w["unit"]) == target]
    f_off = [x for x in _flatten(off) if (x[1], x[2]) not in periodic]
    f_on = [x for x in _flatten(on) if (x[1], x[2]) not in periodic]
    if not f_off:
        return None
    last_off = {(fc, a): v for _o, fc, a, v, _n in f_off}
    last_on = {(fc, a): v for _o, fc, a, v, _n in f_on}
    orig = {(fc, a): (o, n) for o, fc, a, _v, n in f_off}
    order_off = [(fc, a) for _o, fc, a, _v, _n in f_off]
    # endereço gravado nas duas vezes, com valores diferentes
    candidates = [k for k in dict.fromkeys(order_off) if k in last_on and last_on[k] != last_off[k]]
    notes = []
    if candidates:
        cmd_key = max(candidates, key=lambda k: len(order_off) - 1 - order_off[::-1].index(k))  # o último gravado
        confident = len(candidates) == 1
        if not confident:
            others = ", ".join(f"endereço {a}" for _f, a in candidates if (_f, a) != cmd_key)
            notes.append(f"Outros endereços também mudaram ({others}): confira com o teste do passo 5.")
        before = order_off[:order_off.index(cmd_key)]
        same = [k for k in before if k in last_on and last_on[k] == last_off[k] and k[0] == 6]
        unlock = (same[-1][1], last_off[same[-1]]) if same else None
        on_value = last_on[cmd_key]
    else:
        cmd_key = order_off[-1]                    # só desligou: a última escrita é o comando
        prior = [k for k in order_off[:-1] if k[0] == 6 and k[1] != cmd_key[1]]
        unlock = (prior[-1][1], last_off[prior[-1]]) if prior else None
        v = last_off[cmd_key]
        on_value = (1 if v == 0 else 0) if cmd_key[0] == 6 else (0 if v else 1)
        confident = False
    fc, addr = cmd_key
    orig_fc, together = orig.get(cmd_key, (fc, 1))
    if orig_fc == 16:
        fc = 16                                     # o módulo pode aceitar só a escrita múltipla
        if together > 1:
            confident = False
            notes.append(f"O sistema antigo grava {together} registradores juntos; o app grava só o do comando. "
                         "Teste com o passo 5 antes de usar.")
    elif orig_fc == 15:
        notes.append("O sistema antigo usa a escrita múltipla de coils (função 15); o app usa a 05. Teste antes.")
        confident = False
    lc = LearnedCommand(target[0], target[1], fc, addr, last_off[cmd_key], on_value, unlock, confident,
                        off_writes=off, on_writes=on)
    lc.explanation = describe(lc) + ("" if not notes else " " + " ".join(notes))
    return lc


def _write_text(fc: int, addr: int, value: int | None) -> str:
    if fc == 5:
        return f"coil {addr} = {'ligado' if value else 'desligado'} (função 05)"
    return f"{value} no endereço {addr} (função {fc:02d})"


def describe(lc: LearnedCommand) -> str:
    who = f"slave {lc.unit} de {lc.module}"
    pre = f"gravar {lc.unlock[1]} no endereço {lc.unlock[0]} (destravar) e depois " if lc.unlock else ""
    txt = f"Para DESLIGAR o {who}, o sistema antigo manda: {pre}{_write_text(lc.fc, lc.address, lc.off_value)}."
    if lc.on_value is not None:
        txt += (f" Para LIGAR: {pre}{_write_text(lc.fc, lc.address, lc.on_value)}."
                + ("" if lc.confident else " (o ligar foi deduzido: confira com o teste do passo 5)"))
    return txt


def summarize_reads(events: list[dict], limit: int = 12) -> list[str]:
    """O que o sistema antigo lê (para montar o mapa das medidas)."""
    reads = [e for e in events if e.get("kind") == "read"]
    groups: dict[tuple, list[dict]] = {}
    for r in reads:
        groups.setdefault((r["module"], r["fc"], r["addr"], r["count"]), []).append(r)
    out = []
    for (module, fc, addr, count), rs in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:limit]:
        units = sorted({r["unit"] for r in rs})
        unit_txt = (f"slaves {units[0]}–{units[-1]}" if len(units) > 2 else
                    "slave " + ", ".join(str(u) for u in units))
        last = rs[-1]["values"][:8]
        out.append(f"{module}: função {fc:02d}, endereços {addr}–{addr + count - 1}, {unit_txt} "
                   f"({len(rs)}×). Últimos valores: {', '.join(str(v) for v in last)}"
                   + ("…" if len(rs[-1]["values"]) > 8 else ""))
    return out
