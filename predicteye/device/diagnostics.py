"""Ferramentas de diagnóstico de rede e Modbus (usadas pela aba Diagnóstico).

Tudo aqui é bloqueante: a interface roda estas funções em threads de fundo.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

from ..modbus.client import (
    ModbusClient,
    ModbusConnectionError,
    ModbusError,
    ModbusExceptionResponse,
    ModbusProtocolError,
    ModbusTimeout,
)

# Portas mais comuns em gateways Modbus e conversores serial→Ethernet.
COMMON_PORTS = [502, 1470, 4001, 5000, 5001, 8000, 8001, 9000, 10001, 20108, 23, 80]


def validate_host(host: str) -> str | None:
    """Retorna mensagem de erro, ou None se o endereço é aceitável."""
    host = (host or "").strip()
    if not host:
        return "Informe o IP do módulo master."
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    if re.fullmatch(r"\d+(\.\d+){0,3}", host):
        return "IP incompleto ou inválido. Exemplo de IP válido: 192.168.0.50"
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,252}", host):
        return None  # nome de host
    return "Endereço inválido. Use um IP como 192.168.0.50."


@dataclass
class PingResult:
    ok: bool
    ms: float | None
    message: str


def ping(host: str, timeout_ms: int = 1000) -> PingResult:
    if sys.platform.startswith("win"):
        cmd = ["ping", "-n", "1", "-w", str(int(timeout_ms)), host]
        flags = 0x08000000  # CREATE_NO_WINDOW: não pisca console na interface
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, int(timeout_ms / 1000))), host]
        flags = 0
    try:
        started = time.perf_counter()
        proc = subprocess.run(
            cmd, capture_output=True, timeout=timeout_ms / 1000 + 3, creationflags=flags
        )
        elapsed = (time.perf_counter() - started) * 1000
    except (OSError, subprocess.TimeoutExpired) as exc:
        return PingResult(False, None, f"Não foi possível executar o ping ({exc})")
    out = proc.stdout.decode("cp850", errors="ignore") + proc.stdout.decode("utf-8", errors="ignore")
    # No Windows, "Host de destino inacessível" retorna código 0: confira o TTL.
    if proc.returncode == 0 and "TTL=" in out.upper():
        m = re.search(r"(?:tempo|time)[=<]\s*(\d+)\s*ms", out, re.IGNORECASE)
        ms = float(m.group(1)) if m else elapsed
        return PingResult(True, ms, f"Responde ao ping ({ms:.0f} ms)")
    return PingResult(False, None, "Não responde ao ping (desligado, cabo, IP errado ou ping bloqueado)")


@dataclass
class PortResult:
    port: int
    open: bool
    ms: float | None
    message: str


def tcp_probe(host: str, port: int, timeout: float = 1.5) -> PortResult:
    started = time.perf_counter()
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            ms = (time.perf_counter() - started) * 1000
            return PortResult(port, True, ms, f"Porta {port} aberta ({ms:.0f} ms)")
    except ConnectionRefusedError:
        return PortResult(port, False, None, f"Porta {port} fechada (o módulo recusou)")
    except socket.timeout:
        return PortResult(port, False, None, f"Porta {port} sem resposta")
    except OSError as exc:
        win = getattr(exc, "winerror", None)
        if win == 10061:
            return PortResult(port, False, None, f"Porta {port} fechada (o módulo recusou)")
        return PortResult(port, False, None, f"Porta {port}: {exc.strerror or exc}")


def scan_ports(host: str, ports: list[int] | None = None, timeout: float = 1.0) -> list[PortResult]:
    ports = ports or COMMON_PORTS
    with ThreadPoolExecutor(max_workers=min(16, len(ports))) as pool:
        results = list(pool.map(lambda p: tcp_probe(host, p, timeout), ports))
    return sorted(results, key=lambda r: (not r.open, r.port))


@dataclass
class ProbeResult:
    framing: str | None   # "tcp", "rtu" ou None
    responded: bool
    message: str


def _probe_once(host: str, port: int, framing: str, unit: int, fc: int, address: int, timeout: float) -> ProbeResult:
    client = ModbusClient(host, port, framing=framing, timeout=timeout, connect_timeout=timeout + 1)
    try:
        client.read(fc, unit, address, 1)
        return ProbeResult(framing, True, "respondeu com dados")
    except ModbusExceptionResponse as exc:
        return ProbeResult(framing, True, f"respondeu com exceção ({exc})")
    except ModbusTimeout:
        return ProbeResult(None, False, "sem resposta")
    except ModbusProtocolError as exc:
        return ProbeResult(None, False, f"resposta incompatível ({exc})")
    except ModbusConnectionError as exc:
        return ProbeResult(None, False, str(exc))
    finally:
        client.close()


def detect_protocol(
    host: str, port: int, units: list[int] | None = None, fc: int = 3, address: int = 0, timeout: float = 1.0
) -> ProbeResult:
    """Descobre se o módulo fala Modbus TCP ou RTU sobre TCP."""
    units = units or [1, 2, 0, 247]
    last = ProbeResult(None, False, "sem resposta")
    for framing in ("tcp", "rtu"):
        for unit in units:
            res = _probe_once(host, port, framing, unit, fc, address, timeout)
            if res.responded:
                label = "Modbus TCP" if framing == "tcp" else "Modbus RTU sobre TCP"
                return ProbeResult(framing, True, f"{label} — unit {unit} {res.message}")
            last = res
            if "Não foi possível conectar" in res.message or "Tempo esgotado ao conectar" in res.message:
                return ProbeResult(None, False, res.message)
    return ProbeResult(None, False, f"Nenhum protocolo respondeu ({last.message})")


@dataclass
class UnitScanResult:
    unit: int
    present: bool
    message: str


def scan_units(
    host: str,
    port: int,
    framing: str,
    units: list[int],
    fc: int = 3,
    address: int = 0,
    timeout: float = 0.5,
    progress: Callable[[int, int, UnitScanResult], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> list[UnitScanResult]:
    """Pergunta a cada Unit ID e lista quem respondeu (slaves presentes)."""
    results: list[UnitScanResult] = []
    client = ModbusClient(host, port, framing=framing, timeout=timeout, connect_timeout=3)
    try:
        for i, unit in enumerate(units):
            if cancelled and cancelled():
                break
            try:
                client.read(fc, unit, address, 1)
                res = UnitScanResult(unit, True, "respondeu")
            except ModbusExceptionResponse as exc:
                res = UnitScanResult(unit, True, f"respondeu com exceção {exc.code}")
            except ModbusTimeout:
                res = UnitScanResult(unit, False, "sem resposta")
            except ModbusConnectionError as exc:
                res = UnitScanResult(unit, False, str(exc))
                results.append(res)
                if progress:
                    progress(i + 1, len(units), res)
                break
            except ModbusError as exc:
                res = UnitScanResult(unit, False, str(exc))
            results.append(res)
            if progress:
                progress(i + 1, len(units), res)
    finally:
        client.close()
    return results


def read_raw(host: str, port: int, framing: str, unit: int, fc: int, address: int, count: int, timeout: float = 1.5) -> list:
    with ModbusClient(host, port, framing=framing, timeout=timeout) as client:
        return client.read(fc, unit, address, count)
