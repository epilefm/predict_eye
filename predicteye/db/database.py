"""Conexão com o banco (SQL Server em produção; SQLite para demonstração/testes)."""

from __future__ import annotations

import logging
from datetime import datetime
from urllib.parse import quote_plus

from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from ..config import DbConfig
from . import schema

log = logging.getLogger(__name__)

PREFERRED_DRIVERS = [
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "ODBC Driver 13 for SQL Server",
    "SQL Server Native Client 11.0",
    "SQL Server",  # driver antigo, vem com todo Windows
]


def installed_sql_drivers() -> list[str]:
    try:
        import pyodbc
    except ImportError:
        return []
    names = pyodbc.drivers()
    ordered = [d for d in PREFERRED_DRIVERS if d in names]
    ordered += [d for d in names if "SQL Server" in d and d not in ordered]
    return ordered


def pick_driver(cfg: DbConfig) -> str:
    if cfg.driver:
        return cfg.driver
    drivers = installed_sql_drivers()
    if not drivers:
        raise RuntimeError(
            "Nenhum driver ODBC do SQL Server encontrado. Instale o 'ODBC Driver 18 for SQL Server' da Microsoft."
        )
    return drivers[0]


def odbc_connection_string(cfg: DbConfig, database: str | None = None) -> str:
    driver = pick_driver(cfg)
    parts = [
        f"DRIVER={{{driver}}}",
        f"SERVER={cfg.server}",
        f"DATABASE={database if database is not None else cfg.database}",
    ]
    if cfg.auth == "windows":
        parts.append("Trusted_Connection=yes")
    else:
        parts.append(f"UID={cfg.username}")
        parts.append("PWD={" + cfg.get_password().replace("}", "}}") + "}")
    if driver.startswith("ODBC Driver"):
        parts.append(f"Encrypt={'yes' if cfg.encrypt else 'no'}")
        if cfg.trust_server_certificate:
            parts.append("TrustServerCertificate=yes")
    parts.append("APP=Predict Eye")
    return ";".join(parts) + ";"


QUERY_TIMEOUT_S = 45   # limite de cada consulta no SQL Server


def make_engine(cfg: DbConfig, database: str | None = None) -> Engine:
    if cfg.backend == "sqlite":
        path = cfg.resolved_sqlite_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        eng = create_engine(
            f"sqlite:///{path}",
            connect_args={"check_same_thread": False, "timeout": 15},
            pool_pre_ping=True,
        )

        @event.listens_for(eng, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA busy_timeout=15000")
            cur.close()

        return eng

    odbc = odbc_connection_string(cfg, database)
    driver = pick_driver(cfg)
    fast = driver.startswith("ODBC Driver")  # o driver antigo não suporta bem fast_executemany
    eng = create_engine(
        "mssql+pyodbc:///?odbc_connect=" + quote_plus(odbc),
        connect_args={"timeout": int(cfg.login_timeout_s)},
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_size=5,
        max_overflow=10,
        pool_timeout=20,          # sem conexão livre em 20 s: erro claro, em vez de esperar para sempre
        fast_executemany=fast,
    )

    event.listen(eng, "connect", set_query_timeout)
    return eng


def set_query_timeout(dbapi_conn, _record=None) -> None:
    """O "timeout" de conexão só vale para CONECTAR. Sem este, uma consulta presa (servidor travado,
    rede caída no meio) esperaria para sempre — e com ela a gravação e os agendamentos."""
    try:
        dbapi_conn.timeout = QUERY_TIMEOUT_S
    except Exception:  # noqa: BLE001 - driver sem suporte: segue sem limite
        pass


def db_now(conn) -> datetime:
    """Hora de referência para coordenação entre computadores.

    No SQL Server usa o relógio do servidor (GETDATE), assim dois PCs com
    relógios diferentes concordam sobre quem está vivo.
    """
    if conn.dialect.name == "mssql":
        value = conn.execute(text("SELECT GETDATE()")).scalar()
        if isinstance(value, datetime):
            return value.replace(tzinfo=None)
    return datetime.now()


def test_connection(cfg: DbConfig) -> tuple[bool, str]:
    try:
        eng = make_engine(cfg)
    except Exception as exc:  # driver ausente, configuração inválida
        return False, str(exc)
    try:
        with eng.connect() as conn:
            if conn.dialect.name == "mssql":
                version = conn.execute(text("SELECT @@VERSION")).scalar() or ""
                first = str(version).splitlines()[0]
                return True, f"Conectado. {first}"
            conn.execute(text("SELECT 1"))
            return True, f"Conectado ao arquivo {cfg.resolved_sqlite_path()}"
    except SQLAlchemyError as exc:
        return False, explain_db_error(exc)
    finally:
        eng.dispose()


def explain_db_error(exc: Exception) -> str:
    msg = str(getattr(exc, "orig", exc))
    low = msg.lower()
    if "login failed" in low or "falha de logon" in low:
        return "Usuário ou senha recusados pelo SQL Server."
    if "cannot open database" in low or "não é possível abrir o banco" in low:
        return "O banco informado não existe ou o usuário não tem acesso. Use 'Criar banco' ou confira o nome."
    if "server does not exist" in low or "named pipes" in low or "não existe ou acesso negado" in low \
            or "network-related" in low or "08001" in low:
        return ("Servidor não encontrado. Confira o nome (ex.: NOMEDOPC\\SQLEXPRESS), se o serviço "
                "SQL Server está rodando e se o protocolo TCP/IP está habilitado.")
    if "timeout" in low or "tempo limite" in low:
        return "Tempo esgotado ao falar com o SQL Server (rede lenta ou servidor parado)."
    if "certificate" in low or "ssl" in low:
        return "Erro de certificado. Marque 'Confiar no certificado do servidor'."
    if "database is locked" in low:
        return "O arquivo de banco está ocupado por outro programa. Tente de novo."
    return msg.splitlines()[0][:300] if msg else exc.__class__.__name__


def create_database_if_missing(cfg: DbConfig) -> str:
    """Cria o banco no SQL Server (exige permissão de criação)."""
    if cfg.backend != "mssql":
        return "SQLite: o arquivo é criado automaticamente."
    name = cfg.database.strip()
    if not name or "]" in name:
        raise ValueError("Nome de banco inválido.")
    eng = make_engine(cfg, database="master").execution_options(isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as conn:
            exists = conn.execute(text("SELECT DB_ID(:n)"), {"n": name}).scalar()
            if exists:
                return f"O banco {name} já existe."
            conn.execute(text(f"CREATE DATABASE [{name}]"))
            return f"Banco {name} criado."
    finally:
        eng.dispose()


def ensure_schema(eng: Engine) -> None:
    """Cria as tabelas pe_* que faltarem e grava os valores padrão. Idempotente."""
    schema.metadata.create_all(eng, checkfirst=True)
    from .repo import Repository  # import local evita ciclo

    repo = Repository(eng)
    repo.seed_defaults()


def existing_pe_tables(eng: Engine) -> list[str]:
    return sorted(t for t in inspect(eng).get_table_names() if t.startswith("pe_"))


def schema_ready(eng: Engine) -> bool:
    try:
        tables = set(existing_pe_tables(eng))
    except SQLAlchemyError:
        return False
    return {t.name for t in schema.metadata.sorted_tables}.issubset(tables)


def ping(eng: Engine) -> bool:
    try:
        with eng.connect() as conn:
            conn.execute(select(1))
        return True
    except SQLAlchemyError:
        return False
