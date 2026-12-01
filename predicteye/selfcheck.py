"""Verificação da instalação: `PredictEye.exe --verificar`.

Confere se tudo o que o app precisa está presente e funcionando neste PC: módulos do programa,
interface (Qt), banco local, driver ODBC do SQL Server, rede (Modbus de teste em 127.0.0.1) e
a conexão com o banco configurado. Grava o relatório em <dados>/logs/verificacao.txt e, se
foi aberto pelo Prompt de Comando, mostra na tela também.

Código de saída: 0 = tudo certo; 1 = algo essencial falhou (o app não vai funcionar direito).
"""

from __future__ import annotations

import importlib
import os
import platform
import sys
import time
import traceback
from collections.abc import Callable

from . import APP_NAME, __version__

MODULES = [
    "predicteye.autostart", "predicteye.config", "predicteye.demo", "predicteye.model", "predicteye.paths",
    "predicteye.service", "predicteye.winutil", "predicteye.modbus.client", "predicteye.modbus.codec",
    "predicteye.modbus.server", "predicteye.device.profile", "predicteye.device.reader",
    "predicteye.device.simulator", "predicteye.device.diagnostics", "predicteye.db.schema",
    "predicteye.db.database", "predicteye.db.repo", "predicteye.db.reports", "predicteye.db.mssql_tools",
    "predicteye.engine.schedule", "predicteye.engine.energy", "predicteye.engine.worker",
    "predicteye.engine.state", "predicteye.engine.recorder", "predicteye.engine.scheduler",
    "predicteye.engine.engine", "predicteye.ui.app", "predicteye.ui.main_window", "predicteye.ui.brand",
    "predicteye.ui.pages.monitor", "predicteye.ui.pages.consumption", "predicteye.ui.pages.schedules",
    "predicteye.ui.pages.registry", "predicteye.ui.pages.diagnostics", "predicteye.ui.pages.events",
    "predicteye.ui.pages.settings",
]


class Report:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.failed = 0
        self.warned = 0

    def check(self, title: str, fn: Callable[[], str], essential: bool = True) -> None:
        try:
            detail = fn()
            self.lines.append(f"[ OK ] {title}" + (f": {detail}" if detail else ""))
        except Exception as exc:  # noqa: BLE001 - o objetivo é relatar qualquer falha
            if essential:
                self.failed += 1
                tag = "FALHA"
            else:
                self.warned += 1
                tag = "AVISO"
            self.lines.append(f"[{tag}] {title}: {exc}")
            if essential:
                tb = traceback.format_exc(limit=3).strip().splitlines()
                self.lines.extend("         " + t for t in tb[-3:])

    def text(self) -> str:
        return "\n".join(self.lines)


def _modules() -> str:
    for name in MODULES:
        importlib.import_module(name)
    return f"{len(MODULES)} módulos"


def _data_dir() -> str:
    from .paths import data_dir

    path = data_dir()
    probe = path / ".verificacao"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()
    return str(path)


def _qt_in_use() -> str:
    return "em uso (esta janela)"


def _qt() -> str:
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QFontDatabase, QImageReader
    from PySide6.QtWidgets import QApplication

    app = QCoreApplication.instance() or QApplication([sys.argv[0]])
    formats = {bytes(f.data()).decode() for f in QImageReader.supportedImageFormats()}
    missing = {"png", "ico"} - formats
    if missing:
        raise RuntimeError(f"faltam formatos de imagem: {', '.join(sorted(missing))}")
    from .ui.brand import app_icon

    if app_icon().isNull():
        raise RuntimeError("ícone não carregou")
    fams = set(QFontDatabase.families())
    fonts = [f for f in ("Bahnschrift", "Segoe UI", "Cascadia Mono", "Consolas") if f in fams]
    from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator

    tr = QTranslator()
    pt = tr.load(QLocale("pt_BR"), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    platform_name = app.platformName() if hasattr(app, "platformName") else "?"
    return (f"Qt {__import__('PySide6').__version__}, plataforma '{platform_name}', fontes: {', '.join(fonts) or 'padrão'}, "
            f"textos do Qt em português: {'sim' if pt else 'não'}")


def _sqlite() -> str:
    import tempfile
    from pathlib import Path

    from sqlalchemy import create_engine

    from .db.database import ensure_schema, schema_ready
    from .db.repo import Repository

    with tempfile.TemporaryDirectory() as tmp:
        eng = create_engine(f"sqlite:///{Path(tmp) / 'teste.db'}")
        try:
            ensure_schema(eng)
            if not schema_ready(eng):
                raise RuntimeError("tabelas não foram criadas")
            Repository(eng).seed_defaults()
        finally:
            eng.dispose()
    return "tabelas criadas e lidas num banco de teste"


def _mssql_dialect() -> str:
    from sqlalchemy.dialects import mssql
    from sqlalchemy.schema import CreateTable

    from .db import schema

    dialect = mssql.pyodbc.dialect()
    for table in schema.metadata.sorted_tables:
        str(CreateTable(table).compile(dialect=dialect))
    return f"{len(schema.metadata.sorted_tables)} tabelas compiladas para SQL Server"


def _odbc() -> str:
    from .db.database import installed_sql_drivers

    drivers = installed_sql_drivers()
    if not drivers:
        raise RuntimeError("nenhum driver ODBC do SQL Server encontrado. Instale o 'ODBC Driver 18 for SQL Server' "
                           "(ou use o driver 'SQL Server' que vem com o Windows)")
    return ", ".join(drivers)


def _modbus_loopback() -> str:
    from .device.profile import default_wyes_profile
    from .device.reader import read_slave
    from .device.simulator import WyesSimulator
    from .modbus.client import ModbusClient

    profile = default_wyes_profile()
    sim = WyesSimulator(slaves={1: 500}, profile=profile, host="127.0.0.1", port=0).start()
    try:
        client = ModbusClient("127.0.0.1", sim.port, timeout=2.0)
        try:
            values = read_slave(client, profile, 1)
        finally:
            client.close()
    finally:
        sim.stop()
    if not values:
        raise RuntimeError("o simulador não respondeu")
    return f"simulador local respondeu ({len(values)} valores)"


def _configured_db() -> str:
    from .config import LocalConfig
    from .db.database import test_connection

    cfg = LocalConfig.load()
    if not cfg.configured:
        return "ainda não configurado (o app pergunta na primeira abertura)"
    ok, msg = test_connection(cfg.db)
    if not ok:
        raise RuntimeError(f"{cfg.db.describe()}: {msg}")
    return f"{cfg.db.describe()}: {msg}"


def _autostart() -> str:
    from .autostart import get_login_start, query_task

    task = query_task()
    login = get_login_start()
    return f"serviço: {task.describe()} | ao entrar no Windows: {'sim' if login else 'não'}"


def run_checks(gui_running: bool = False) -> Report:
    """`gui_running`: chamado pela tela (numa thread de fundo), onde não se pode criar imagens do Qt."""
    rep = Report()
    rep.lines.append(f"{APP_NAME} {__version__} — verificação em {time.strftime('%d/%m/%Y %H:%M:%S')}")
    rep.lines.append(f"Programa: {sys.executable}{' (executável)' if getattr(sys, 'frozen', False) else ''}")
    rep.lines.append(f"Windows: {platform.platform()} | Python {platform.python_version()} | "
                     f"computador {platform.node()} | usuário {os.environ.get('USERNAME', '?')}")
    rep.lines.append("")
    rep.check("Módulos do programa", _modules)
    rep.check("Pasta de dados gravável", _data_dir)
    rep.check("Interface (Qt, ícone, fontes)", _qt_in_use if gui_running else _qt)
    rep.check("Banco local (SQLite)", _sqlite)
    rep.check("SQL do SQL Server", _mssql_dialect)
    rep.check("Driver ODBC do SQL Server", _odbc, essential=False)
    rep.check("Rede / Modbus local", _modbus_loopback)
    rep.check("Banco configurado", _configured_db, essential=False)
    rep.check("Iniciar com o Windows", _autostart, essential=False)
    rep.lines.append("")
    if rep.failed:
        rep.lines.append(f"Resultado: {rep.failed} falha(s). Envie este arquivo para o suporte.")
    elif rep.warned:
        rep.lines.append(f"Resultado: pronto para uso, com {rep.warned} aviso(s).")
    else:
        rep.lines.append("Resultado: tudo certo.")
    return rep


def run_selfcheck() -> int:
    from .paths import logs_dir
    from .winutil import attach_parent_console

    attach_parent_console()
    rep = run_checks()
    text = rep.text()
    try:
        out = logs_dir() / "verificacao.txt"
        out.write_text(text + "\n", encoding="utf-8")
        text += f"\n\nRelatório salvo em: {out}"
    except OSError as exc:
        text += f"\n\nNão foi possível salvar o relatório: {exc}"
    if sys.stdout is not None:
        print("\n" + text, flush=True)
    return 1 if rep.failed else 0
