"""Log em arquivo com rotação (o app roda sem console)."""

from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler

from .paths import logs_dir

# Contador de erros não tratados (o teste de abertura do executável falha se for > 0)
unhandled_errors = 0


def cleanup_old_reports(days: int = 60) -> int:
    """Apaga relatórios de descoberta e arquivos de escuta com mais de `days` dias (a pasta de logs não
    cresce para sempre). Os logs do app já são rotativos."""
    import time as _time

    limit = _time.time() - days * 86400
    removed = 0
    try:
        folder = logs_dir()
        for pattern in ("descoberta_*.txt", "escuta_*.jsonl", "escuta_*.parar"):
            for f in folder.glob(pattern):
                try:
                    if f.stat().st_mtime < limit:
                        f.unlink()
                        removed += 1
                except OSError:
                    continue
    except OSError:
        pass
    return removed


def setup_logging(name: str = "predicteye", console: bool = False) -> None:
    root = logging.getLogger()
    if getattr(root, "_pe_configured", False):
        return
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s")
    try:
        fh = RotatingFileHandler(logs_dir() / f"{name}.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except OSError:
        pass
    # No .exe sem console, sys.stderr é None: aí só o arquivo de log vale.
    if sys.stderr is not None and (console or sys.stderr.isatty()):
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    root._pe_configured = True  # type: ignore[attr-defined]

    def excepthook(exc_type, exc, tb):
        global unhandled_errors
        unhandled_errors += 1
        logging.getLogger("predicteye").critical("Erro não tratado", exc_info=(exc_type, exc, tb))

    def thread_hook(args):
        global unhandled_errors
        unhandled_errors += 1
        logging.getLogger("predicteye").critical("Erro não tratado na thread %s", args.thread.name,
                                                 exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = excepthook
    threading.excepthook = thread_hook
