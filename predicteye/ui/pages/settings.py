"""Configurações: banco, coleta, alarmes, energia, agendador, segurança e coletor."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...model import Settings
from ...paths import app_root, data_dir, logs_dir
from ..context import AppContext
from ..components import CompactDoubleSpinBox
from ..db_dialogs import DbDialog, TablesDialog
from ..dialogs import FormDialog
from ..tasks import error_text, run_bg
from ..widgets import Field, ago, button, confirm, info, label, section


def _spin(lo: int, hi: int, suffix: str = "", step: int = 1) -> QSpinBox:
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setSuffix(suffix)
    s.setSingleStep(step)
    return s


class SettingsPage(QWidget):
    restart_requested = Signal()
    engine_toggle = Signal(bool)

    def __init__(self, ctx: AppContext):
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(24, 16, 24, 24)
        root.setSpacing(12)

        # -- banco ------------------------------------------------------------
        db, dl = section("Banco de dados")
        self.db_label = label("", "Help", wrap=True)
        dl.addWidget(self.db_label)
        row = QHBoxLayout()
        row.addWidget(button("Alterar conexão…", None, self._change_db))
        self.tables_btn = button("Ver tabelas existentes no SQL Server…", None, self._tables,
                                 "Mostra as tabelas do sistema antigo (somente leitura).")
        row.addWidget(self.tables_btn)
        row.addStretch(1)
        dl.addLayout(row)
        root.addWidget(db)

        # -- coletor ----------------------------------------------------------
        col, cl = section("Coleta de dados (gathering)")
        self.engine_label = label("", "Help", wrap=True)
        cl.addWidget(self.engine_label)
        row = QHBoxLayout()
        self.engine_btn = button("", None, self._toggle_engine)
        row.addWidget(self.engine_btn)
        row.addStretch(1)
        cl.addLayout(row)
        root.addWidget(col)

        # -- iniciar com o Windows --------------------------------------------
        boot, bl = section("Iniciar com o Windows", "Para a coleta não depender de alguém abrir o app.")
        self.login_chk = QCheckBox("Abrir o Predict Eye ao entrar no Windows (fica na bandeja, perto do relógio, "
                                   "coletando)")
        self.login_chk.toggled.connect(self._toggle_login_start)
        bl.addWidget(self.login_chk)
        bl.addWidget(label("Não precisa de senha. Bom para PCs que entram no Windows sozinhos (login automático).",
                           "Muted", wrap=True))
        bl.addSpacing(6)
        bl.addWidget(label("Coleta como serviço (PC servidor)", "FieldLabel"))
        self.task_label = label("Consultando o Agendador de Tarefas do Windows…", "Help", wrap=True)
        bl.addWidget(self.task_label)
        row = QHBoxLayout()
        self.task_on_btn = button("Ativar coleta como serviço…", None, self._task_enable)
        self.task_off_btn = button("Desativar", None, self._task_disable)
        row.addWidget(self.task_on_btn)
        row.addWidget(self.task_off_btn)
        row.addStretch(1)
        bl.addLayout(row)
        bl.addWidget(label(
            "Inicia 1 minuto depois que o PC liga, mesmo sem ninguém entrar no Windows, e roda sem janela. Pede a "
            "senha do usuário do Windows (o mesmo que acessa o SQL Server) e permissão de administrador. Com o "
            "serviço rodando, este app vira tela de visualização e comando.", "Muted", wrap=True))
        self.boot_section = boot
        root.addWidget(boot)

        # -- parâmetros (salvos no banco) ------------------------------------
        prm, pl = section("Parâmetros", "Valem para a coleta, para o serviço e para todas as telas.")
        g = QGridLayout()
        g.setHorizontalSpacing(16)
        g.setVerticalSpacing(12)
        self.poll = _spin(1, 3600, " s")
        self.store = _spin(10, 86400, " s", 10)
        self.fails = _spin(1, 50, " falhas")
        self.retry = _spin(5, 3600, " s")
        self.group = _spin(0, 60000, " ms", 100)
        self.grace = _spin(0, 1440, " min")
        self.rgrace = _spin(0, 720, " h")
        self.tariff = CompactDoubleSpinBox()
        self.tariff.setRange(0, 100)
        self.tariff.setDecimals(4)
        self.tariff.setPrefix("R$ ")
        self.tariff.setSuffix(" /kWh")
        self.atemp = CompactDoubleSpinBox()
        self.atemp.setRange(0, 500)
        self.atemp.setSuffix(" °C")
        self.acur = CompactDoubleSpinBox()
        self.acur.setRange(0, 10000)
        self.acur.setSuffix(" A")
        self.retention = _spin(7, 3650, " dias")
        self.cmd_enabled = QCheckBox("Permitir ligar/desligar (manual e agendado)")
        self.paused = QCheckBox("Pausar todos os agendamentos")
        self.notify = QCheckBox("Avisar na bandeja do Windows quando algo ficar sem comunicação ou em alarme")
        fields = [
            (Field("Ler os módulos a cada", self.poll, "Atualização da tela ao vivo. 5 s é um bom equilíbrio."), 0, 0),
            (Field("Gravar no histórico a cada", self.store, "Médias deste intervalo vão para o banco. 60 s = "
                                                              "consumo por minuto."), 0, 1),
            (Field("Marcar sem comunicação após", self.fails, "Falhas seguidas antes de avisar (evita alarme falso)."), 1, 0),
            (Field("Tentar de novo um slave offline a cada", self.retry, "Evita que um slave desligado atrase o "
                                                                         "ciclo dos outros."), 1, 1),
            (Field("Intervalo entre equipamentos em comandos de grupo", self.group,
                   "Ligar 40 máquinas juntas causa pico de corrente. 1000 ms é seguro."), 2, 0),
            (Field("Tarifa de energia", self.tariff, "Usada para estimar o custo nos relatórios."), 2, 1),
            (Field("Alarme de temperatura padrão", self.atemp, "Vale para equipamentos sem limite próprio. 0 = sem alarme."), 3, 0),
            (Field("Alarme de corrente padrão", self.acur, "0 = sem alarme de corrente padrão."), 3, 1),
            (Field("Tolerância de atraso dos agendamentos", self.grace,
                   "Se o coletor estava parado no horário, executa ao voltar só se o atraso for menor que isto."), 4, 0),
            (Field("Tolerância de atraso dos retornos automáticos", self.rgrace,
                   "Ex.: 'religar após 3 h' que venceu com o coletor parado."), 4, 1),
            (Field("Guardar histórico detalhado por", self.retention, "O resumo por hora é guardado para sempre."), 5, 0),
        ]
        for f, r, c in fields:
            g.addWidget(f, r, c)
        pl.addLayout(g)
        pl.addWidget(self.cmd_enabled)
        pl.addWidget(self.paused)
        pl.addWidget(self.notify)
        self.errors = label("", "Error", wrap=True)
        pl.addWidget(self.errors)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Desfazer", None, self._load))
        self.save_btn = button("Salvar parâmetros", "primary", self._save)
        row.addWidget(self.save_btn)
        pl.addLayout(row)
        root.addWidget(prm)

        # -- sobre ------------------------------------------------------------
        about, al = section("Arquivos do app")
        al.addWidget(label(f"Programa: {app_root()}\nConfiguração local e banco de teste: {data_dir()}\n"
                           f"Logs: {logs_dir()}", "Mono", wrap=True))
        row = QHBoxLayout()
        row.addWidget(button("Abrir pasta de logs", None, lambda: self._open_folder(logs_dir()),
                             "Os logs ajudam o suporte a entender uma falha."))
        self.check_btn = button("Verificar instalação", None, self._selfcheck,
                                "Confere módulos, driver do SQL Server, rede e banco configurado.")
        row.addWidget(self.check_btn)
        row.addStretch(1)
        al.addLayout(row)
        root.addWidget(about)
        root.addStretch(1)

        ctx.settings_changed.connect(self._load)
        ctx.snapshot_updated.connect(self._engine_status)
        self._load()
        self._load_autostart()

    def _load(self) -> None:
        st = self.ctx.settings
        self.db_label.setText(f"Conectado a: {self.ctx.cfg.db.describe()}")
        self.tables_btn.setEnabled(self.ctx.cfg.db.backend == "mssql")
        self.poll.setValue(st.poll_interval_s)
        self.store.setValue(st.store_interval_s)
        self.fails.setValue(st.offline_after_failures)
        self.retry.setValue(st.offline_retry_s)
        self.group.setValue(st.group_delay_ms)
        self.grace.setValue(st.misfire_grace_min)
        self.rgrace.setValue(st.revert_grace_h)
        self.tariff.setValue(st.tariff_kwh)
        self.atemp.setValue(st.default_alarm_temp_c)
        self.acur.setValue(st.default_alarm_current_a)
        self.retention.setValue(st.retention_days)
        self.cmd_enabled.setChecked(st.commands_enabled)
        self.paused.setChecked(st.schedules_paused)
        self.notify.setChecked(st.notify_offline)
        self.errors.setText("")

    def _collect(self) -> Settings:
        return Settings(
            poll_interval_s=self.poll.value(), store_interval_s=self.store.value(),
            offline_after_failures=self.fails.value(), offline_retry_s=self.retry.value(),
            group_delay_ms=self.group.value(), misfire_grace_min=self.grace.value(),
            revert_grace_h=self.rgrace.value(), tariff_kwh=self.tariff.value(),
            default_alarm_temp_c=self.atemp.value(), default_alarm_current_a=self.acur.value(),
            retention_days=self.retention.value(), commands_enabled=self.cmd_enabled.isChecked(),
            schedules_paused=self.paused.isChecked(), notify_offline=self.notify.isChecked())

    def _save(self) -> None:
        st = self._collect()
        errs = st.validate()
        if errs:
            self.errors.setText("\n".join(f"• {e}" for e in errs))
            return
        if not st.commands_enabled and self.ctx.settings.commands_enabled:
            if not confirm(self, "Bloquear comandos", "Nenhum equipamento poderá ser ligado ou desligado, nem pelos "
                                                      "agendamentos, até liberar de novo. Continuar?", "Bloquear"):
                return
        self.save_btn.setEnabled(False)

        def done(_):
            self.save_btn.setEnabled(True)
            self.ctx.notify.emit("Parâmetros salvos. A coleta aplica em poucos segundos.", "success")
            self.ctx.reload_topology()

        def fail(exc):
            self.save_btn.setEnabled(True)
            self.errors.setText(error_text(exc))

        run_bg(self.ctx.repo.save_settings, st, on_ok=done, on_err=fail)

    def _change_db(self) -> None:
        dlg = DbDialog(self, self.ctx.cfg.db)
        if dlg.exec():
            if not confirm(self, "Reconectar", "O app vai reiniciar para usar o novo banco. Continuar?", "Reiniciar"):
                return
            self.ctx.cfg.db = dlg.collect()
            self.ctx.cfg.configured = True
            self.ctx.cfg.save()
            self.restart_requested.emit()

    def _tables(self) -> None:
        TablesDialog(self, self.ctx.cfg.db).exec()

    def _engine_status(self, snap: dict) -> None:
        eng = snap.get("engine", {})
        if self.ctx.local:
            started = eng.get("started_at")
            self.engine_label.setText(
                f"A coleta está rodando NESTE computador ({eng.get('host')}) desde "
                f"{started:%d/%m %H:%M}." if started else "A coleta está rodando neste computador.")
            self.engine_btn.setText("Parar a coleta neste computador")
            self.engine_btn.setEnabled(True)
        elif eng.get("alive"):
            self.engine_label.setText(f"A coleta está rodando em {eng.get('host')} ({'serviço' if eng.get('mode') == 'service' else 'app'}). "
                                      "Esta tela mostra os dados e envia comandos por lá.")
            self.engine_btn.setText("Coleta ativa em outro computador")
            self.engine_btn.setEnabled(False)
        else:
            self.engine_label.setText("A coleta está PARADA. Nenhum dado está sendo gravado e os agendamentos não "
                                      "rodam.")
            self.engine_btn.setText("Iniciar a coleta neste computador")
            self.engine_btn.setEnabled(True)

    def _toggle_engine(self) -> None:
        if self.ctx.local:
            if confirm(self, "Parar a coleta", "Os dados deixam de ser gravados e os agendamentos não serão "
                                               "executados até a coleta voltar. Parar?", "Parar coleta", True):
                self.engine_toggle.emit(False)
        else:
            self.engine_toggle.emit(True)

    # -- iniciar com o Windows ----------------------------------------------------------

    def _load_autostart(self) -> None:
        if self.ctx.demo or sys.platform != "win32":
            self.boot_section.setEnabled(False)
            self.task_label.setText("Indisponível no modo demonstração." if self.ctx.demo else "Só no Windows.")
            return
        from ...autostart import get_login_start, login_start_is_current

        enabled = get_login_start() is not None
        self.login_chk.blockSignals(True)
        self.login_chk.setChecked(enabled)
        self.login_chk.blockSignals(False)
        if enabled and not login_start_is_current():
            _set_login_start(True)  # o programa mudou de pasta: corrige a entrada de inicialização
        self._refresh_task()

    def _toggle_login_start(self, on: bool) -> None:
        err = _set_login_start(on)
        if err:
            self.login_chk.blockSignals(True)
            self.login_chk.setChecked(not on)
            self.login_chk.blockSignals(False)
            info(self, "Iniciar com o Windows", f"Não foi possível alterar: {err}", error=True)
            return
        self.ctx.notify.emit("O Predict Eye vai abrir na bandeja quando alguém entrar no Windows." if on else
                             "O Predict Eye não abre mais sozinho ao entrar no Windows.", "success")

    def _refresh_task(self) -> None:
        from ...autostart import query_task

        self.task_on_btn.setEnabled(False)
        self.task_off_btn.setEnabled(False)

        def done(st):
            self.task_label.setText(st.describe())
            self.task_on_btn.setText("Ativar de novo…" if st.exists else "Ativar coleta como serviço…")
            self.task_on_btn.setEnabled(True)
            self.task_off_btn.setEnabled(st.exists)

        def fail(exc):
            self.task_label.setText(f"Não foi possível consultar: {error_text(exc)}")
            self.task_on_btn.setEnabled(True)

        run_bg(query_task, on_ok=done, on_err=fail)

    def _task_enable(self) -> None:
        dlg = ServiceTaskDialog(self)
        if not dlg.exec():
            return
        ok, msg = dlg.outcome
        self._refresh_task()
        if not ok:
            return
        if self.ctx.local:
            if confirm(self, "Coleta como serviço",
                       f"{msg}\n\nNo momento, a coleta está rodando neste app. Passar a coleta para o serviço "
                       "agora? Este app continua aberto como tela de visualização e comando.",
                       "Passar para o serviço"):
                self.engine_toggle.emit(False)
        else:
            info(self, "Coleta como serviço", msg)

    def _task_disable(self) -> None:
        from ...autostart import delete_service_task

        if not confirm(self, "Desativar coleta como serviço",
                       "A coleta deixa de iniciar sozinha quando o PC liga. Se o serviço estiver coletando agora, ele "
                       "para (inicie a coleta neste app, se precisar). O Windows vai pedir permissão de "
                       "administrador. Continuar?", "Desativar", True):
            return
        self.task_off_btn.setEnabled(False)

        def done(res):
            ok, msg = res
            self._refresh_task()
            if ok:
                self.ctx.notify.emit(msg, "success")
            else:
                info(self, "Desativar coleta como serviço", msg, error=True)

        def fail(exc):
            self._refresh_task()
            info(self, "Desativar coleta como serviço", error_text(exc), error=True)

        run_bg(delete_service_task, on_ok=done, on_err=fail)

    # -- arquivos -----------------------------------------------------------------------

    def _open_folder(self, path) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _selfcheck(self) -> None:
        from ...selfcheck import run_checks

        self.check_btn.setEnabled(False)
        self.check_btn.setText("Verificando…")

        def finish():
            self.check_btn.setEnabled(True)
            self.check_btn.setText("Verificar instalação")

        def done(rep):
            finish()
            box = QMessageBox(self)
            box.setWindowTitle("Verificar instalação")
            box.setIcon(QMessageBox.Icon.Warning if rep.failed else QMessageBox.Icon.Information)
            box.setText("Tudo certo." if not (rep.failed or rep.warned) else
                        f"{rep.failed} falha(s) e {rep.warned} aviso(s). Clique em 'Mostrar detalhes'.")
            box.setDetailedText(rep.text())
            box.exec()

        def fail(exc):
            finish()
            info(self, "Verificar instalação", error_text(exc), error=True)

        run_bg(run_checks, True, on_ok=done, on_err=fail)


def _set_login_start(on: bool) -> str:
    from ...autostart import set_login_start

    try:
        set_login_start(on)
        return ""
    except OSError as exc:
        return str(exc)


class ServiceTaskDialog(FormDialog):
    """Pede usuário e senha do Windows e cria a tarefa (como administrador, pelo aviso do UAC)."""

    def __init__(self, parent):
        from ...autostart import default_task_user

        super().__init__(parent, "Ativar coleta como serviço",
                         "A coleta vai iniciar sozinha 1 minuto depois que o PC ligar, sem janela e sem precisar "
                         "entrar no Windows. Ela roda com o usuário abaixo: use o mesmo usuário que acessa o SQL "
                         "Server. A senha fica guardada pelo próprio Windows (Agendador de Tarefas), não pelo app.")
        self.user = QLineEdit(default_task_user())
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.f_user = Field("Usuário do Windows", self.user, "Formato DOMÍNIO\\usuário ou NOME-DO-PC\\usuário.")
        self.f_pass = Field("Senha desse usuário", self.password,
                            "Contas sem senha não funcionam aqui: o Windows bloqueia. Nesse caso, use 'Abrir o "
                            "Predict Eye ao entrar no Windows' com login automático.")
        self.body.addWidget(self.f_user)
        self.body.addWidget(self.f_pass)
        self.body.addWidget(label("Ao clicar em Ativar, o Windows pede permissão de administrador.", "Muted", True))
        self.ok_btn.setText("Ativar")
        self.outcome: tuple[bool, str] = (False, "")
        self.password.setFocus()

    def _on_ok(self) -> None:
        from ...autostart import create_service_task

        user = self.user.text().strip()
        pw = self.password.text()
        self.f_user.set_error("" if user else "Informe o usuário.")
        self.f_pass.set_error("" if pw else "Informe a senha (contas sem senha não funcionam).")
        if not user or not pw:
            return
        self.ok_btn.setEnabled(False)
        self.ok_btn.setText("Aguardando o Windows…")
        self.show_errors([])

        def done(res):
            self.outcome = res
            ok, msg = res
            if ok:
                self.accept()
                return
            self.ok_btn.setEnabled(True)
            self.ok_btn.setText("Ativar")
            self.show_errors([msg])

        def fail(exc):
            self.ok_btn.setEnabled(True)
            self.ok_btn.setText("Ativar")
            self.show_errors([error_text(exc)])

        run_bg(create_service_task, user, pw, on_ok=done, on_err=fail)
