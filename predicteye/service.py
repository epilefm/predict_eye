"""Coleta sem janela (serviço / tarefa agendada do Windows).

Roda 24 h no PC servidor: lê os módulos, grava no banco e executa os
agendamentos. Se o banco estiver fora ou outro coletor estiver ativo, espera
e tenta de novo sozinho.
"""

from __future__ import annotations

import logging
import signal
import threading
import time

from .config import LocalConfig
from .db.database import ensure_schema, explain_db_error, make_engine
from .engine.engine import CollectorEngine
from .logsetup import setup_logging

log = logging.getLogger("predicteye.service")


def run_service() -> int:
    setup_logging("servico", console=True)
    stop = threading.Event()

    def handle(_sig, _frame):
        log.info("Pedido de parada recebido.")
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", None)):
        if sig is not None:
            try:
                signal.signal(sig, handle)
            except (ValueError, OSError):
                pass

    cfg = LocalConfig.load()
    if not cfg.configured:
        log.error("Banco não configurado. Abra o Predict Eye uma vez e configure o banco em Configurações.")
        return 2
    log.info("Serviço de coleta iniciando. Banco: %s", cfg.db.describe())
    db = None
    engine: CollectorEngine | None = None
    last_status = 0.0
    while not stop.is_set():
        try:
            if db is None:
                db = make_engine(cfg.db)
                ensure_schema(db)
                log.info("Banco pronto.")
            if engine is None or not engine.running:
                engine = CollectorEngine(db, mode="service")
                ok, msg = engine.start()
                log.info(msg)
                if not ok:
                    engine = None
                    stop.wait(30)
                    continue
            if time.monotonic() - last_status > 600:
                last_status = time.monotonic()
                snap = engine.snapshot()
                eqs = snap["equipment"].values()
                log.info("Status: %d equipamentos, %d ligados, %d sem comunicação, banco %s, %d em memória",
                         len(snap["equipment"]), sum(1 for e in eqs if e["state"] == "on"),
                         sum(1 for e in eqs if e["state"] == "offline"),
                         "ok" if snap["engine"]["db_ok"] else "FORA", snap["engine"]["buffered"])
            stop.wait(2)
        except Exception as exc:
            log.error("Falha: %s — nova tentativa em 30 s", explain_db_error(exc))
            if db is not None and engine is None:
                db.dispose()
                db = None
            stop.wait(30)
    if engine is not None:
        engine.stop("Serviço encerrado.")
    if db is not None:
        db.dispose()
    log.info("Serviço de coleta encerrado.")
    return 0
