"""Inicialização da interface: banco, coleta local ou remota, janela principal."""

from __future__ import annotations

import logging
import os
import sys

from PySide6.QtCore import QLibraryInfo, QLocale, QLockFile, QProcess, Qt, QTimer, QTranslator
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QProgressBar, QVBoxLayout

from .. import APP_NAME, __version__
from ..config import LocalConfig
from ..db.database import ensure_schema, explain_db_error, make_engine
from ..engine.engine import CollectorEngine
from .. import logsetup
from ..logsetup import setup_logging
from ..paths import data_dir
from ..winutil import self_command, set_app_user_model_id
from . import theme
from .brand import app_icon
from .tasks import run_bg
from .widgets import button, info, label

log = logging.getLogger(__name__)


class StartupDialog(QDialog):
    """Conecta e prepara o banco sem congelar a tela; oferece saída em caso de erro."""

    AUTO_RETRY_S = 15
    AUTO_RETRY_MAX = 20

    def __init__(self, cfg: LocalConfig, auto_retry: bool = False):
        super().__init__()
        self.cfg = cfg
        self.db = None
        # Ao abrir junto com o Windows, a rede e o SQL Server podem ainda não estar prontos:
        # tenta de novo sozinho por alguns minutos antes de depender de um clique.
        self.auto_retry = auto_retry
        self.attempts = 0
        self.setWindowTitle(APP_NAME)
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 18)
        lay.setSpacing(10)
        lay.addWidget(label(APP_NAME, "SectionTitle"))
        self.msg = label("", "Help", wrap=True)
        lay.addWidget(self.msg)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        lay.addWidget(self.bar)
        row = QHBoxLayout()
        self.cfg_btn = button("Configurar banco", None, self._configure)
        self.retry_btn = button("Tentar de novo", "primary", self.start)
        self.quit_btn = button("Sair", None, self.reject)
        row.addWidget(self.cfg_btn)
        row.addStretch(1)
        row.addWidget(self.quit_btn)
        row.addWidget(self.retry_btn)
        lay.addLayout(row)

    def start(self) -> None:
        self.msg.setText(f"Conectando a {self.cfg.db.describe()}…")
        self.bar.show()
        for b in (self.cfg_btn, self.retry_btn):
            b.setEnabled(False)

        def work():
            db = make_engine(self.cfg.db)
            ensure_schema(db)
            return db

        def done(db):
            self.db = db
            self.accept()

        def fail(exc):
            self.bar.hide()
            self.msg.setText(f"Não foi possível usar o banco.\n\n{explain_db_error(exc)}\n\n"
                             f"({self.cfg.db.describe()})")
            for b in (self.cfg_btn, self.retry_btn):
                b.setEnabled(True)

        run_bg(work, on_ok=done, on_err=fail)

    def _retry_if_open(self) -> None:
        if self.isVisible() and self.db is None and self.retry_btn.isEnabled():
            self.start()

    def _configure(self) -> None:
        from .db_dialogs import DbDialog

        dlg = DbDialog(self, self.cfg.db)
        if dlg.exec():
            self.cfg.db = dlg.collect()
            self.cfg.configured = True
            self.cfg.save()
            self.start()


def run_gui(demo: bool = False, tray: bool = False) -> int:
    setup_logging("app")
    logsetup.cleanup_old_reports()
    set_app_user_model_id()
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    # Fusion + paleta clara fixa + folha de estilo. Fixar o tema claro evita que o modo escuro do
    # Windows pinte de preto as partes sem estilo (ex.: caixas de marcar).
    theme.apply_light_theme(app)
    app.setFont(theme.font("body", 13))
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(app_icon())
    # Botões e textos padrão do Qt (ex.: "Mostrar detalhes…", diálogo de salvar arquivo) em português
    translator = QTranslator(app)
    if translator.load(QLocale("pt_BR"), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)

    lock = QLockFile(str(data_dir() / ("demo.lock" if demo else "app.lock")))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        info(None, APP_NAME, "O Predict Eye já está aberto neste computador. Procure o ícone perto do relógio do "
                             "Windows (bandeja).")
        return 0

    sims = []
    if demo:
        from ..demo import demo_config, start_simulators

        cfg = demo_config()
        sims = start_simulators()
    else:
        cfg = LocalConfig.load()
        if not cfg.configured:
            from .db_dialogs import DbDialog

            dlg = DbDialog(None, cfg.db, first_run=True)
            if not dlg.exec():
                return 0
            cfg.db = dlg.collect()
            cfg.configured = True
            cfg.save()

    start = StartupDialog(cfg, auto_retry=tray)
    start.start()
    if not start.exec():
        for s in sims:
            s.stop()
        return 0
    db = start.db

    if demo:
        from ..db.repo import Repository
        from ..demo import seed

        seed(Repository(db), sims)

    engine = CollectorEngine(db, mode="app")
    ok, msg = engine.start()
    if not ok:
        log.info("Coleta local não iniciada: %s", msg)
        engine_ref = None
    else:
        engine_ref = engine

    from .context import AppContext
    from .main_window import MainWindow

    ctx = AppContext(cfg, db, engine_ref, demo=demo)
    win = MainWindow(ctx, startup_message="" if ok else msg)
    if tray and win.tray.isVisible():
        win.tray.showMessage(APP_NAME, "O Predict Eye abriu na bandeja" + (" e está coletando." if ok else ".")
                             + " Clique no ícone para abrir a janela.", win.tray.MessageIcon.Information, 5000)
    else:
        win.show()
    ctx.start()
    if os.environ.get("PREDICTEYE_AUTOTESTE"):
        _self_test(win, float(os.environ["PREDICTEYE_AUTOTESTE"]), os.environ.get("PREDICTEYE_AUTOTESTE_CAPTURA", ""))
    code = app.exec()

    log.info("Encerrando…")
    win.hide()        # some na hora: encerrar a coleta pode levar alguns segundos (banco lento)
    ctx.snap_timer.stop()
    ctx.topo_timer.stop()
    if ctx.engine is not None:
        ctx.engine.stop("App fechado.")
    for s in sims:
        s.stop()
    db.dispose()
    lock.unlock()
    if win._restart:
        # self_command e não sys.argv: com "python -m predicteye" o argv[0] é o __main__.py, que não
        # abre sozinho (importações relativas).
        cmd = self_command(*[a for a in sys.argv[1:] if a != "--bandeja"])
        QProcess.startDetached(cmd[0], cmd[1:])
    if os.environ.get("PREDICTEYE_AUTOTESTE") and logsetup.unhandled_errors:
        return 1
    return code


def _self_test(win, wait_s: float, capture_dir: str) -> None:
    """Teste de abertura do executável (usado por ferramentas/gerar_instalador.py).

    Espera os dados chegarem, abre cada tela, salva uma captura de cada uma (opcional) e fecha.
    """
    from pathlib import Path

    from .main_window import PAGES

    keys = [k for k, *_ in PAGES]
    out = Path(capture_dir) if capture_dir else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    win.resize(1440, 900)
    win.show()

    def visit(i: int) -> None:
        if i > 0 and out:
            win.grab().save(str(out / f"{i:02d}_{keys[i - 1]}.png"))
        if i == len(keys):
            log.info("Teste de abertura concluído (%d telas, %d erro(s) não tratado(s)).", len(keys),
                     logsetup.unhandled_errors)
            win._quitting = True
            QApplication.instance().quit()
            return
        win.go(keys[i])
        QTimer.singleShot(1500, lambda: visit(i + 1))

    QTimer.singleShot(int(wait_s * 1000), lambda: visit(0))
