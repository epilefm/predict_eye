"""Procurar módulos na rede: o que o "Search" do ezTCP Manager fazia, dentro do app.

Para cada endereço da faixa, tenta abrir as portas de costume (502, 1470, 4001…). Onde abrir,
descobre o protocolo (Modbus TCP ou RTU sobre TCP) e, se pedido, quantos slaves respondem.
Só LÊ: nada é gravado nos módulos.
"""

from __future__ import annotations

import ipaddress
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable

from . import diagnostics as diag

SCAN_PORTS = [502, 1470, 4001, 5000, 8000, 10001]


@dataclass
class FoundModule:
    host: str
    port: int
    framing: str | None = None        # "tcp" | "rtu" | None (porta aberta, mas sem Modbus)
    units: list[int] = field(default_factory=list)
    note: str = ""

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def last_octet(self) -> str:
        return self.host.rsplit(".", 1)[-1]


def local_ipv4() -> list[str]:
    """IPs deste PC na rede (sem o 127.x)."""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:  # o IP usado para sair para a rede (não envia nada)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127.") and not ip.startswith("169.254."))


def default_range() -> str:
    """Faixa sugerida: a /24 do IP deste PC (ex.: 192.168.20.1-254)."""
    ips = local_ipv4()
    if not ips:
        return "192.168.0.1-254"
    a, b, c, _ = ips[0].split(".")
    return f"{a}.{b}.{c}.1-254"


def parse_range(text: str, limit: int = 4096) -> list[str]:
    """Aceita "192.168.20.1-254", "192.168.20.0/24", "192.168.20.10-192.168.20.40" ou IPs separados por vírgula."""
    text = (text or "").strip()
    if not text:
        raise ValueError("Informe a faixa de IPs (ex.: 192.168.20.1-254).")
    hosts: list[str] = []
    for part in [p.strip() for p in text.replace(";", ",").split(",") if p.strip()]:
        try:
            if "/" in part:
                net = ipaddress.ip_network(part, strict=False)
                hosts += [str(h) for h in net.hosts()]
            elif "-" in part:
                a, b = (x.strip() for x in part.split("-", 1))
                start = ipaddress.ip_address(a)
                if "." in b:
                    end = ipaddress.ip_address(b)
                else:
                    end = ipaddress.ip_address(a.rsplit(".", 1)[0] + "." + b)
                if int(end) < int(start):
                    raise ValueError
                hosts += [str(ipaddress.ip_address(i)) for i in range(int(start), int(end) + 1)]
            else:
                hosts.append(str(ipaddress.ip_address(part)))
        except ValueError:
            raise ValueError(f"Faixa inválida: \"{part}\". Exemplos: 192.168.20.1-254 ou 192.168.20.0/24.")
        if len(hosts) > limit:
            raise ValueError(f"Faixa grande demais (mais de {limit} endereços). Use a faixa da rede dos módulos.")
    return list(dict.fromkeys(hosts))


def _open_ports(host: str, ports: list[int], timeout: float) -> list[int]:
    out = []
    for p in ports:
        try:
            with socket.create_connection((host, p), timeout=timeout):
                out.append(p)
        except OSError:
            continue
    return out


def scan_network(
    hosts: list[str],
    ports: list[int] | None = None,
    count_slaves: bool = True,
    max_slave: int = 40,
    timeout: float = 0.4,
    workers: int = 64,
    skip: set[str] | None = None,
    progress: Callable[[int, int, str], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> list[FoundModule]:
    """Procura módulos. `skip` = "ip:porta" já cadastrados (a coleta pode estar conectada neles)."""
    ports = ports or SCAN_PORTS
    skip = skip or set()
    cancelled = cancelled or (lambda: False)
    total = len(hosts)
    found: list[FoundModule] = []
    done = 0
    # Masters já cadastrados nem são tocados: o módulo aceita uma conexão por vez e a coleta pode estar nele.
    for h in hosts:
        for p in ports:
            if f"{h}:{p}" in skip:
                found.append(FoundModule(h, p, note="já cadastrado"))
    with ThreadPoolExecutor(max_workers=max(1, min(workers, total or 1))) as pool:
        futs = {pool.submit(_open_ports, h, [p for p in ports if f"{h}:{p}" not in skip], timeout): h
                for h in hosts}
        for fut in as_completed(futs):
            done += 1
            h = futs[fut]
            if progress and (done % 8 == 0 or done == total):
                progress(done, total, f"Procurando portas abertas… {done}/{total}")
            if cancelled():
                break
            for p in fut.result():
                found.append(FoundModule(h, p))
    found.sort(key=lambda m: (tuple(int(x) for x in m.host.split(".")), m.port))
    todo = [m for m in found if m.address not in skip]

    def identify(m: FoundModule) -> FoundModule:
        if cancelled():
            return m
        res = diag.detect_protocol(m.host, m.port, units=[1, 2, 0, 247], timeout=max(0.5, timeout * 2))
        if not res.responded:
            m.note = "porta aberta, mas não respondeu Modbus (ou está ocupada por outro programa)"
            return m
        m.framing = res.framing
        if count_slaves:
            units = list(range(1, max_slave + 1))
            results = diag.scan_units(m.host, m.port, m.framing, units, timeout=max(0.25, timeout),
                                      cancelled=cancelled)
            m.units = [r.unit for r in results if r.present]
        return m

    if todo and not cancelled():
        if progress:
            progress(total, total, f"Identificando {len(todo)} módulo(s)…")
        with ThreadPoolExecutor(max_workers=min(16, len(todo))) as pool:
            list(pool.map(identify, todo))
    return found
