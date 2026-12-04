"""Janela principal: navegação, cabeçalho de status, avisos globais e bandeja."""

from __future__ import annotations

import socket
from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..engine.engine import CollectorEngine
from . import theme as T
from .brand import app_icon, mark_pixmap
from .icons import icon
from .context import AppContext
from .pages.consumption import ConsumptionPage
from .pages.diagnostics import DiagnosticsPage
from .pages.events import EventsPage
from .pages.monitor import MonitorPage
from .pages.registry import RegistryPage
from .pages.schedules import SchedulesPage
from .pages.settings import SettingsPage
from .tasks import error_text, run_bg
from .widgets import Banner, Pill, Toast, confirm, info, label

NAV_ICONS = {"monitor": "gauge", "consumption": "zap", "schedules": "calendar", "registry": "server",
             "diagnostics": "activity", "events": "bell", "settings": "settings"}
NAV_GROUPS = {"monitor": "Operação", "registry": "Sistema"}

PAGES = [
    ("monitor", "Monitoramento", "Situação ao vivo de cada master e equipamento, por linha."),
    ("consumption", "Consumo", "Quanto cada equipamento e cada linha gasta, por período."),
    ("schedules", "Agendamentos", "Ligar e desligar automaticamente, por dia e horário."),
    ("registry", "Cadastro", "Linhas, equipamentos, módulos master e mapa de registradores."),
    ("diagnostics", "Diagnóstico", "Testar conexão, achar slaves e conferir registradores."),
    ("events", "Eventos", "Falhas, alarmes e quem ligou ou desligou cada equipamento."),
    ("settings", "Configurações", "Banco de dados, coleta, alarmes e tarifa."),
]


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext, startup_message: str = ""):
        super().__init__()
        self.ctx = ctx
        self._quitting = False
        self._restart = False
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        self.resize(1440, 900)
        self.setMinimumSize(1100, 700)

        central = QWidget()
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_nav())

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self._build_header())
        self.banners = QVBoxLayout()
        self.banners.setContentsMargins(24, 10, 24, 0)
        self.banners.setSpacing(6)
        self.demo_banner = Banner("MODO DEMONSTRAÇÃO — dados simulados. Nenhum equipamento real é acionado.", "info")
        self.demo_banner.setVisible(ctx.demo)
        self.engine_banner = Banner("", "warning", "Iniciar coleta aqui", lambda: self.set_engine(True))
        self.engine_banner.hide()
        self.db_banner = Banner("", "danger")
        self.db_banner.hide()
        self.cmd_banner = Banner("Comandos de ligar/desligar estão BLOQUEADOS nas Configurações. Agendamentos também "
                                 "não acionam nada.", "warning", "Abrir configurações",
                                 lambda: self.go("settings"))
        self.cmd_banner.hide()
        for b in (self.demo_banner, self.engine_banner, self.db_banner, self.cmd_banner):
            self.banners.addWidget(b)
        bw = QWidget()
        bw.setLayout(self.banners)
        right.addWidget(bw)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        rw = QWidget()
        rw.setLayout(right)
        outer.addWidget(rw, 1)

        self.pages = {
            "monitor": MonitorPage(ctx),
            "consumption": ConsumptionPage(ctx),
            "schedules": SchedulesPage(ctx),
            "registry": RegistryPage(ctx),
            "diagnostics": DiagnosticsPage(ctx),
            "events": EventsPage(ctx),
            "settings": SettingsPage(ctx),
        }
        for key, *_ in PAGES:
            self.stack.addWidget(self.pages[key])
        self.pages["monitor"].go_to.connect(self._go_to_arg)
        self.pages["registry"].go_to.connect(self._go_to_arg)
        self.pages["settings"].restart_requested.connect(self.restart)
        self.pages["settings"].engine_toggle.connect(self.set_engine)
        self._visited: set[str] = set()
        self.current = ""

        self.toast = Toast(central)
        ctx.notify.connect(self._notify)
        ctx.snapshot_updated.connect(self._on_snapshot)
        ctx.settings_changed.connect(lambda: self._on_snapshot(ctx.snapshot))

        self._build_tray()
        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self._tick_clock)
        self.clock_timer.start(1000)
        self._tick_clock()
        self.go("monitor")
        if startup_message:
            QTimer.singleShot(800, lambda: self._notify(startup_message, "info"))

    # -- montagem ---------------------------------------------------------------

    def _build_nav(self) -> QWidget:
        nav = QWidget()
        nav.setObjectName("NavRail")
        nav.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        nav.setFixedWidth(224)
        lay = QVBoxLayout(nav)
        lay.setContentsMargins(12, 16, 12, 14)
        lay.setSpacing(2)
        top = QHBoxLayout()
        top.setContentsMargins(4, 0, 0, 0)
        top.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(mark_pixmap(32, self.devicePixelRatioF()))
        logo.setFixedSize(32, 32)
        top.addWidget(logo, 0, Qt.AlignmentFlag.AlignVCenter)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(label(APP_NAME, "Brand"))
        names.addWidget(label("energia · temperatura", "BrandSub"))
        top.addLayout(names, 1)
        lay.addLayout(top)
        lay.addSpacing(18)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        for key, title, _hint in PAGES:
            if key in NAV_GROUPS:
                if key != PAGES[0][0]:
                    lay.addSpacing(12)
                lay.addWidget(label(NAV_GROUPS[key], "NavGroup"))
                lay.addSpacing(2)
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            b = QPushButton(title)
            b.setObjectName("NavButton")
            b.setCheckable(True)
            b.setIcon(icon(NAV_ICONS[key], T.INK_3, 17, color_on=T.INK))
            b.setIconSize(QSize(17, 17))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.go(k))
            self.nav_group.addButton(b)
            self.nav_buttons[key] = b
            row.addWidget(b, 1)
            if key == "events":
                self.alarm_badge = QLabel("")
                self.alarm_badge.setObjectName("NavBadge")
                self.alarm_badge.hide()
                row.addWidget(self.alarm_badge)
            lay.addLayout(row)
        lay.addStretch(1)
        self.nav_mode = label("", "NavFoot", wrap=True)
        self.nav_mode.setContentsMargins(6, 0, 4, 0)
        lay.addWidget(self.nav_mode)
        foot = label(f"{socket.gethostname()} · v{__version__}", "NavFoot")
        foot.setContentsMargins(6, 2, 4, 0)
        lay.addWidget(foot)
        return nav

    def _build_header(self) -> QWidget:
        head = QWidget()
        head.setObjectName("Header")
        head.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QHBoxLayout(head)
        lay.setContentsMargins(24, 12, 24, 12)
        lay.setSpacing(8)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = label("", "PageTitle")
        self.hint = label("", "PageHint")
        col.addWidget(self.title)
        col.addWidget(self.hint)
        lay.addLayout(col, 1)
        self.pill_alarm = Pill("", "danger")
        self.pill_alarm.hide()
        self.pill_engine = Pill("Coleta…", "neutral")
        self.pill_db = Pill("Banco…", "neutral")
        self.clock = label("", "Clock")
        for w in (self.pill_alarm, self.pill_engine, self.pill_db):
            lay.addWidget(w)
        lay.addSpacing(10)
        lay.addWidget(self.clock)
        return head

    def _build_tray(self) -> None:
        self._tray_alert = False
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip(APP_NAME)
        menu = QMenu()
        act_open = QAction("Abrir o Predict Eye", self)
        act_open.triggered.connect(self._show_from_tray)
        act_quit = QAction("Sair (encerra a coleta neste PC)", self)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_open)
        menu.addSeparator()
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self._show_from_tray()
                                    if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                                                  QSystemTrayIcon.ActivationReason.DoubleClick) else None)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    # -- navegação --------------------------------------------------------------

    def go(self, key: str) -> None:
        if key == self.current:
            return
        if self.current == "schedules" and self.pages["schedules"].has_unsaved():
            if not confirm(self, "Alterações não salvas", "O agendamento em edição tem alterações não salvas. Sair "
                                                         "mesmo assim?", "Sair sem salvar"):
                self.nav_buttons[self.current].setChecked(True)
                return
        if self.current == "diagnostics":
            self.pages["diagnostics"].release_pause()
        self.current = key
        self.nav_buttons[key].setChecked(True)
        idx = [k for k, *_ in PAGES].index(key)
        self.stack.setCurrentIndex(idx)
        _, title, hint = PAGES[idx]
        self.title.setText(title)
        self.hint.setText(hint)
        page = self.pages[key]
        if key in ("schedules", "events") or (key == "consumption" and key not in self._visited):
            if hasattr(page, "refresh"):
                QTimer.singleShot(0, page.refresh)
        self._visited.add(key)

    def _go_to_arg(self, key: str, arg) -> None:
        self.go(key)
        if arg is None:
            return
        if key == "registry" and arg == "scan":
            QTimer.singleShot(0, self.pages["registry"].scan_network)
        elif key == "registry":
            QTimer.singleShot(0, lambda: self.pages["registry"].edit_equipment(arg))
        elif key == "diagnostics":
            self.pages["diagnostics"].select_master(arg)

    # -- status -----------------------------------------------------------------

    def _tick_clock(self) -> None:
        self.clock.setText(datetime.now().strftime("%d/%m/%Y   %H:%M:%S"))

    def _on_snapshot(self, snap: dict) -> None:
        eng = snap.get("engine", {})
        ctx = self.ctx
        if ctx.local:
            self.pill_engine.set("Coleta ativa neste PC", "success", "Este computador está lendo os módulos.")
            self.nav_mode.setText("Coleta rodando neste computador")
            self.engine_banner.hide()
        elif eng.get("alive"):
            host = eng.get("host", "?")
            self.pill_engine.set(f"Coleta em {host}", "info", "Outro computador (ou o serviço) está lendo os módulos.")
            self.nav_mode.setText(f"Visualização — coleta em {host}")
            self.engine_banner.hide()
        else:
            self.pill_engine.set("Coleta parada", "danger", "Ninguém está lendo os módulos agora.")
            self.nav_mode.setText("Coleta parada")
            self.engine_banner.set("A coleta está parada: os dados não estão sendo atualizados nem gravados e os "
                                   "agendamentos não rodam.", "warning", "Iniciar coleta aqui")
            self.engine_banner.show()
        if eng.get("db_ok", True):
            buffered = eng.get("buffered", 0)
            self.pill_db.set("Banco ok", "success", ctx.cfg.db.describe())
            self.db_banner.hide()
        else:
            buffered = eng.get("buffered", 0)
            self.pill_db.set("Banco fora", "danger", eng.get("db_error", ""))
            extra = f" {buffered} registro(s) aguardando em memória — nada se perde enquanto o app estiver aberto." \
                if ctx.local and buffered else ""
            self.db_banner.set(f"Sem conexão com o banco: {eng.get('db_error', '')}.{extra}", "danger")
            self.db_banner.show()
        self.cmd_banner.setVisible(not ctx.settings.commands_enabled)
        alarms = sum(1 for st in snap.get("equipment", {}).values() if st.get("alarms"))
        offline = sum(1 for st in snap.get("equipment", {}).values() if st.get("state") == "offline")
        moff = sum(1 for st in snap.get("masters", {}).values() if st.get("state") == "offline")
        problems = alarms + offline
        if problems or moff:
            parts = []
            if moff:
                parts.append(f"{moff} master offline")
            if offline:
                parts.append(f"{offline} sem comunicação")
            if alarms:
                parts.append(f"{alarms} em alarme")
            self.pill_alarm.set(" · ".join(parts), "danger")
            self.pill_alarm.show()
            self.alarm_badge.setText(str(problems + moff))
            self.alarm_badge.show()
        else:
            self.pill_alarm.hide()
            self.alarm_badge.hide()
        self.tray.setToolTip(f"{APP_NAME} — " + ("tudo comunicando" if not (problems or moff)
                                                 else f"{problems + moff} problema(s)"))
        alert = bool(problems or moff)
        if alert != self._tray_alert:
            self._tray_alert = alert
            self.tray.setIcon(app_icon(alert))

    def _notify(self, text: str, tone: str) -> None:
        self.toast.show_message(text, tone)
        if tone == "danger" and (self.isHidden() or self.isMinimized()) and self.tray.isVisible():
            self.tray.showMessage(APP_NAME, text, QSystemTrayIcon.MessageIcon.Warning, 8000)

    # -- coleta local -------------------------------------------------------------

    def set_engine(self, on: bool) -> None:
        """Inicia/para a coleta neste PC. Fora da tela: com o banco lento ou fora do ar, iniciar e parar
        podem levar vários segundos, e a janela não pode congelar."""
        if self._engine_busy:
            return
        if on:
            if self.ctx.local:
                return
            engine = self.ctx.engine or CollectorEngine(self.ctx.db, mode="app")
            self._engine_busy = True
            self._notify("Iniciando a coleta neste computador…", "info")

            def started(res):
                self._engine_busy = False
                ok, msg = res
                if ok:
                    self.ctx.set_engine(engine)
                    self._notify(msg, "success")
                else:
                    info(self, "Não foi possível iniciar a coleta", msg)

            def failed(exc):
                self._engine_busy = False
                info(self, "Não foi possível iniciar a coleta", error_text(exc), True)

            run_bg(engine.start, on_ok=started, on_err=failed, long=True)
        else:
            engine = self.ctx.engine
            if engine:
                self.pages["diagnostics"].release_pause()
                self.ctx.set_engine(None)        # a tela passa a ler do banco enquanto a coleta encerra
                self._engine_busy = True

                def stopped(_):
                    self._engine_busy = False
                    self._notify("Coleta parada neste computador.", "warning")

                def failed(exc):
                    self._engine_busy = False
                    self._notify(f"Erro ao parar a coleta: {error_text(exc)}", "danger")

                run_bg(engine.stop, "Parada pelo usuário.", on_ok=stopped, on_err=failed, long=True)

    # -- janela / bandeja ----------------------------------------------------------

    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e) -> None:
        if self._quitting:
            e.accept()
            return
        if self.ctx.local and self.ctx.cfg.close_to_tray and self.tray.isVisible():
            e.ignore()
            self.hide()
            self.tray.showMessage(APP_NAME, "O Predict Eye continua coletando e executando os agendamentos aqui na "
                                            "bandeja. Para encerrar, clique com o botão direito no ícone → Sair.",
                                  QSystemTrayIcon.MessageIcon.Information, 6000)
            return
        if self.ctx.local and not confirm(self, "Sair", "Ao sair, a coleta e os agendamentos param neste computador. "
                                                        "Sair mesmo assim?", "Sair", True):
            e.ignore()
            return
        self._quitting = True
        e.accept()
        QApplication.instance().quit()

    def quit_app(self) -> None:
        if self.ctx.local:
            self._show_from_tray()
            if not confirm(self, "Sair", "Ao sair, a coleta e os agendamentos param neste computador. Sair mesmo "
                                         "assim?", "Sair", True):
                return
        self._quitting = True
        self.tray.hide()
        QApplication.instance().quit()

    def restart(self) -> None:
        self._restart = True
        self._quitting = True
        self.tray.hide()
        QApplication.instance().quit()
