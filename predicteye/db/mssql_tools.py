"""Ferramentas para achar o SQL Server no PC e ver o que já existe nele.

Úteis porque o banco do sistema antigo "não aparece" no PC da fábrica:
normalmente ele roda como serviço (MSSQL$SQLEXPRESS, por exemplo) e não tem
ícone. Aqui listamos instâncias por três caminhos: registro do Windows,
serviços instalados e o SQL Browser na rede (UDP 1434).

A inspeção de tabelas é SOMENTE LEITURA: nada do sistema antigo é alterado.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from dataclasses import dataclass

from sqlalchemy import text

from ..config import DbConfig
from .database import make_engine


@dataclass
class Instance:
    server: str        # o que vai no campo "Servidor"
    source: str        # onde foi encontrado
    details: str = ""


def find_local_instances() -> list[Instance]:
    found: dict[str, Instance] = {}
    host = socket.gethostname()

    if sys.platform.startswith("win"):
        try:
            import winreg

            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                         r"SOFTWARE\Microsoft\Microsoft SQL Server\Instance Names\SQL",
                                         0, winreg.KEY_READ | view)
                except OSError:
                    continue
                i = 0
                while True:
                    try:
                        name, internal, _ = winreg.EnumValue(key, i)
                    except OSError:
                        break
                    i += 1
                    server = host if name.upper() == "MSSQLSERVER" else f"{host}\\{name}"
                    found.setdefault(server.upper(), Instance(server, "Registro do Windows", internal))
        except ImportError:
            pass

        try:
            out = subprocess.run(
                ["sc", "query", "state=", "all"], capture_output=True, timeout=10, creationflags=0x08000000
            ).stdout.decode("cp850", errors="ignore")
            current = None
            for line in out.splitlines():
                line = line.strip()
                if line.upper().startswith("SERVICE_NAME:") or line.upper().startswith("NOME_DO_SERVIÇO:"):
                    current = line.split(":", 1)[1].strip()
                elif current and ("STATE" in line.upper() or "ESTADO" in line.upper()):
                    svc = current
                    running = "RUNNING" in line.upper() or "EXECU" in line.upper()
                    state = "rodando" if running else "parado"
                    if svc.upper() == "MSSQLSERVER":
                        server = host
                    elif svc.upper().startswith("MSSQL$"):
                        server = f"{host}\\{svc.split('$', 1)[1]}"
                    else:
                        current = None
                        continue
                    inst = found.get(server.upper())
                    if inst:
                        inst.details = f"serviço {svc} ({state})"
                    else:
                        found[server.upper()] = Instance(server, "Serviços do Windows", f"serviço {svc} ({state})")
                    current = None
        except (OSError, subprocess.TimeoutExpired):
            pass

    for inst in browse_network(timeout=1.5):
        found.setdefault(inst.server.upper(), inst)
    return sorted(found.values(), key=lambda i: i.server)


def browse_network(timeout: float = 1.5, target: str = "255.255.255.255") -> list[Instance]:
    """Pergunta ao serviço SQL Browser (UDP 1434) quais instâncias existem na rede."""
    results: list[Instance] = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        sock.sendto(b"\x02", (target, 1434))
        while True:
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                break
            if len(data) < 3 or data[0] != 0x05:
                continue
            payload = data[3:].decode("ascii", errors="ignore")
            for chunk in payload.split(";;"):
                parts = chunk.split(";")
                info = {parts[i]: parts[i + 1] for i in range(0, len(parts) - 1, 2)}
                if "ServerName" not in info:
                    continue
                name = info.get("InstanceName", "MSSQLSERVER")
                server = info["ServerName"] if name.upper() == "MSSQLSERVER" else f"{info['ServerName']}\\{name}"
                details = f"versão {info.get('Version', '?')}, IP {addr[0]}"
                if info.get("tcp"):
                    details += f", porta TCP {info['tcp']}"
                results.append(Instance(server, "SQL Browser (rede)", details))
    except OSError:
        pass
    finally:
        sock.close()
    return results


def list_databases(cfg: DbConfig) -> list[str]:
    eng = make_engine(cfg, database="master")
    try:
        with eng.connect() as conn:
            rows = conn.execute(text("SELECT name FROM sys.databases WHERE database_id > 4 ORDER BY name")).all()
        return [r[0] for r in rows]
    finally:
        eng.dispose()


@dataclass
class TableInfo:
    schema: str
    name: str
    rows: int
    columns: list[tuple[str, str]]


def inspect_tables(cfg: DbConfig, database: str) -> list[TableInfo]:
    """Lista tabelas, colunas e quantidade de linhas (consulta só metadados)."""
    eng = make_engine(cfg, database=database)
    try:
        with eng.connect() as conn:
            tables = conn.execute(text("""
                SELECT s.name AS sch, t.name AS tbl, SUM(p.rows) AS n
                FROM sys.tables t
                JOIN sys.schemas s ON s.schema_id = t.schema_id
                JOIN sys.partitions p ON p.object_id = t.object_id AND p.index_id IN (0, 1)
                GROUP BY s.name, t.name
                ORDER BY s.name, t.name
            """)).all()
            cols = conn.execute(text("""
                SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH
                FROM INFORMATION_SCHEMA.COLUMNS
                ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION
            """)).all()
    finally:
        eng.dispose()
    by_table: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for sch, tbl, col, dtype, length in cols:
        kind = dtype if not length else f"{dtype}({'max' if length == -1 else length})"
        by_table.setdefault((sch, tbl), []).append((col, kind))
    return [TableInfo(sch, tbl, int(n or 0), by_table.get((sch, tbl), [])) for sch, tbl, n in tables]


def tables_report(tables: list[TableInfo], database: str) -> str:
    lines = [f"Banco: {database}", f"Tabelas: {len(tables)}", ""]
    for t in tables:
        lines.append(f"[{t.schema}].[{t.name}] — {t.rows} linha(s)")
        for col, kind in t.columns:
            lines.append(f"    {col}  {kind}")
        lines.append("")
    return "\n".join(lines)
