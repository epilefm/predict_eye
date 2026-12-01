"""Executa funções bloqueantes (banco, rede, Modbus) fora da thread da interface.

Uso:
    run_bg(repo.list_lines, on_ok=self._fill, on_err=self._show_error)
Os callbacks sempre rodam na thread da interface.
"""

from __future__ import annotations

import logging
import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

log = logging.getLogger(__name__)

_alive: set["_Carrier"] = set()


class _Carrier(QObject):
    ok = Signal(object)
    err = Signal(object)


class _Job(QRunnable):
    def __init__(self, fn: Callable, args, kwargs, carrier: _Carrier):
        super().__init__()
        self.fn, self.args, self.kwargs, self.carrier = fn, args, kwargs, carrier
        self.setAutoDelete(True)

    @Slot()
    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
        except Exception as exc:  # entregue ao callback de erro
            log.debug("Tarefa em segundo plano falhou: %s\n%s", exc, traceback.format_exc())
            self.carrier.err.emit(exc)
        else:
            self.carrier.ok.emit(result)


def run_bg(fn: Callable, *args, on_ok: Callable[[Any], None] | None = None,
           on_err: Callable[[Exception], None] | None = None, **kwargs) -> None:
    carrier = _Carrier()  # criado na thread da interface → sinais entregues nela
    _alive.add(carrier)

    def done_ok(result):
        _alive.discard(carrier)
        if on_ok:
            on_ok(result)

    def done_err(exc):
        _alive.discard(carrier)
        if on_err:
            on_err(exc)
        else:
            log.error("Erro em tarefa de fundo: %s", exc)

    carrier.ok.connect(done_ok)
    carrier.err.connect(done_err)
    QThreadPool.globalInstance().start(_Job(fn, args, kwargs, carrier))


def error_text(exc: Exception) -> str:
    from ..db.database import explain_db_error
    from ..db.repo import ValidationError

    if isinstance(exc, ValidationError):
        return "\n".join(exc.errors)
    # Traduz erros conhecidos de banco/driver; os demais voltam com a primeira linha da mensagem.
    return explain_db_error(exc) or exc.__class__.__name__
