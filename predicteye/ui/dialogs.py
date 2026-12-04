"""Diálogos de cadastro (linha, master, equipamento) e detecção de slaves."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..db.repo import ValidationError
from ..device import diagnostics as diag
from ..model import Equipment, Line, Master
from .context import AppContext
from .components import CompactDoubleSpinBox
from .tasks import error_text, run_bg
from .widgets import Banner, Field, button, label, section


class FormDialog(QDialog):
    def __init__(self, parent, title: str, intro: str = "", width: int = 560):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(width)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(20, 18, 20, 16)
        self.lay.setSpacing(12)
        head = label(title, "SectionTitle")
        self.lay.addWidget(head)
        if intro:
            self.lay.addWidget(label(intro, "Help", wrap=True))
        self.body = QVBoxLayout()
        self.body.setSpacing(12)
        self.lay.addLayout(self.body)
        self.general_error = label("", "Error", wrap=True)
        self.general_error.hide()
        self.lay.addWidget(self.general_error)
        self.lay.addStretch(1)
        foot = QHBoxLayout()
        foot.addStretch(1)
        self.cancel_btn = button("Cancelar", None, self.reject)
        self.ok_btn = button("Salvar", "primary", self._on_ok)
        self.ok_btn.setDefault(True)
        foot.addWidget(self.cancel_btn)
        foot.addWidget(self.ok_btn)
        self.lay.addLayout(foot)

    def _on_ok(self) -> None:  # sobrescrito
        self.accept()

    def show_errors(self, errors: list[str]) -> None:
        self.general_error.setText("\n".join(f"• {e}" for e in errors))
        self.general_error.setVisible(bool(errors))

    def save_async(self, fn, *args) -> None:
        self.ok_btn.setEnabled(False)
        self.ok_btn.setText("Salvando…")

        def done(result):
            self.result_id = result
            self.accept()

        def fail(exc):
            self.ok_btn.setEnabled(True)
            self.ok_btn.setText("Salvar")
            if isinstance(exc, ValidationError):
                self.show_errors(exc.errors)
            else:
                self.show_errors([error_text(exc)])

        run_bg(fn, *args, on_ok=done, on_err=fail)


# ---------------------------------------------------------------------------


class LineDialog(FormDialog):
    def __init__(self, parent, ctx: AppContext, line: Line | None = None):
        super().__init__(parent, "Editar linha" if line and line.id else "Nova linha de produção",
                         "Uma linha agrupa equipamentos para monitorar o consumo e ligar/desligar em conjunto.")
        self.ctx = ctx
        self.line = line or Line()
        self.name = QLineEdit(self.line.name)
        self.name.setMaxLength(100)
        self.desc = QLineEdit(self.line.description)
        self.order = QSpinBox()
        self.order.setRange(0, 999)
        self.order.setValue(self.line.sort_order)
        self.body.addWidget(Field("Nome da linha", self.name, example="Linha 01 — SMT"))
        self.body.addWidget(Field("Descrição", self.desc, "Opcional. Ajuda a identificar a linha (local, produto)."))
        self.body.addWidget(Field("Ordem na tela", self.order, "Linhas com número menor aparecem primeiro."))
        self.name.setFocus()

    def _on_ok(self) -> None:
        self.line.name = self.name.text()
        self.line.description = self.desc.text()
        self.line.sort_order = self.order.value()
        self.save_async(self.ctx.repo.save_line, self.line)


# ---------------------------------------------------------------------------

PROTOCOLS = [
    ("tcp", "Modbus TCP (padrão, porta 502)"),
    ("rtu", "Modbus RTU sobre TCP (conversor ezTCP em modo transparente)"),
]


class MasterDialog(FormDialog):
    def __init__(self, parent, ctx: AppContext, master: Master | None = None):
        super().__init__(
            parent, "Editar módulo master" if master and master.id else "Novo módulo master",
            "O master é o módulo com visor (WYES IoT SSR — Master Controller). É nele que o app se conecta pela "
            "rede; os slaves (até 40) ficam ligados a ele pelo cabo da porta SLAVE e não têm IP próprio.", 620)
        self.ctx = ctx
        self.master = master or Master(profile_id=ctx.topo.profiles[0][0] if ctx.topo.profiles else None)
        m = self.master
        self.name = QLineEdit(m.name)
        self.host = QLineEdit(m.host)
        self.host.setObjectName("Mono")
        self.host.setPlaceholderText("192.168.0.50")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(m.port)
        self.protocol = QComboBox()
        for key, text in PROTOCOLS:
            self.protocol.addItem(text, key)
        self.protocol.setCurrentIndex(max(0, [k for k, _ in PROTOCOLS].index(m.protocol)))
        self.profile = QComboBox()
        for pid, p in ctx.topo.profiles:
            self.profile.addItem(p.name, pid)
        idx = self.profile.findData(m.profile_id)
        self.profile.setCurrentIndex(max(0, idx))
        self.timeout = QSpinBox()
        self.timeout.setRange(100, 30000)
        self.timeout.setSingleStep(100)
        self.timeout.setSuffix(" ms")
        self.timeout.setValue(m.timeout_ms)
        self.enabled = QCheckBox("Coletar dados deste master")
        self.enabled.setChecked(m.enabled)
        self.notes = QLineEdit(m.notes)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        self.f_name = Field("Nome", self.name, example="Master Linha 01")
        self.f_host = Field("IP do master", self.host, "É o endereço que aparece no visor do módulo (ex.: 10.20.1.15).")
        self.f_port = Field("Porta", self.port, "Normalmente 502. Se não souber, use 'Descobrir porta'.")
        grid.addWidget(self.f_name, 0, 0, 1, 2)
        grid.addWidget(self.f_host, 1, 0)
        grid.addWidget(self.f_port, 1, 1)
        grid.addWidget(Field("Protocolo", self.protocol,
                             "Se o teste mostrar 'RTU sobre TCP', escolha a segunda opção."), 2, 0, 1, 2)
        grid.addWidget(Field("Perfil de comunicação (mapa de registradores)", self.profile,
                             "Define onde ficam tensão, corrente, temperatura e o relé."), 3, 0)
        grid.addWidget(Field("Tempo máximo de resposta", self.timeout,
                             "Quanto esperar cada slave responder. 1000 ms é seguro."), 3, 1)
        grid.addWidget(self.enabled, 4, 0, 1, 2)
        grid.addWidget(Field("Observações", self.notes), 5, 0, 1, 2)
        self.body.addLayout(grid)

        test_box, tlay = section(None, None, "Card")
        row = QHBoxLayout()
        self.test_btn = button("Testar conexão", None, self._test)
        self.port_btn = button("Descobrir porta", None, self._scan_ports)
        row.addWidget(self.test_btn)
        row.addWidget(self.port_btn)
        row.addStretch(1)
        tlay.addLayout(row)
        self.test_out = label("Teste antes de salvar: o app verifica se o IP responde, se a porta está aberta e "
                              "qual protocolo o módulo fala.", "Help", wrap=True)
        self.test_out.setTextFormat(Qt.TextFormat.PlainText)
        tlay.addWidget(self.test_out)
        self.body.addWidget(test_box)
        self.collector_warning = label(
            "Se a coleta estiver lendo este master, o teste pode falhar porque o módulo aceita uma conexão por vez. "
            "Pause o master no Diagnóstico ou ignore a falha de conexão.", "Muted", wrap=True)
        self.body.addWidget(self.collector_warning)
        self.collector_warning.setVisible(bool(m.id))

    def _test(self) -> None:
        host = self.host.text().strip()
        err = diag.validate_host(host)
        self.f_host.set_error(err or "")
        if err:
            return
        port = self.port.value()
        self.test_btn.setEnabled(False)
        self.test_out.setText("Testando… (pode levar alguns segundos)")

        def work():
            lines = []
            pr = diag.ping(host)
            lines.append(("✔ " if pr.ok else "✖ ") + pr.message)
            tp = diag.tcp_probe(host, port)
            lines.append(("✔ " if tp.open else "✖ ") + tp.message)
            detected = None
            if tp.open:
                res = diag.detect_protocol(host, port, timeout=1.0)
                lines.append(("✔ " if res.responded else "✖ ") + res.message)
                detected = res.framing
            elif not pr.ok:
                lines.append("Dica: confira o IP no visor do master e se o PC está na mesma rede.")
            else:
                lines.append("Dica: o IP responde, mas a porta está fechada. Use 'Descobrir porta'.")
            return lines, detected

        def done(res):
            lines, detected = res
            self.test_btn.setEnabled(True)
            if detected and detected != self.protocol.currentData():
                self.protocol.setCurrentIndex([k for k, _ in PROTOCOLS].index(detected))
                lines.append("O protocolo foi ajustado automaticamente para o detectado.")
            self.test_out.setText("\n".join(lines))

        def fail(exc):
            self.test_btn.setEnabled(True)
            self.test_out.setText(f"✖ {error_text(exc)}")

        run_bg(work, on_ok=done, on_err=fail)

    def _scan_ports(self) -> None:
        host = self.host.text().strip()
        err = diag.validate_host(host)
        self.f_host.set_error(err or "")
        if err:
            return
        self.port_btn.setEnabled(False)
        self.test_out.setText("Procurando portas abertas nas mais comuns: " + ", ".join(map(str, diag.COMMON_PORTS)))

        def done(results):
            self.port_btn.setEnabled(True)
            open_ = [r for r in results if r.open]
            if not open_:
                self.test_out.setText("Nenhuma porta comum aberta. Confira IP, cabo e se o módulo está ligado.")
                return
            best = next((r.port for r in open_ if r.port not in (80, 23)), open_[0].port)
            self.port.setValue(best)
            self.test_out.setText("Portas abertas: " + ", ".join(str(r.port) for r in open_) +
                                  f"\nPorta {best} selecionada. Agora clique em 'Testar conexão'."
                                  + ("\n(80 = página web de configuração; 23 = telnet. Não são a porta de dados.)"
                                     if any(r.port in (80, 23) for r in open_) else ""))

        run_bg(diag.scan_ports, host, on_ok=done, long=True,
               on_err=lambda e: (self.port_btn.setEnabled(True), self.test_out.setText(error_text(e))))

    def _on_ok(self) -> None:
        m = self.master
        m.name = self.name.text()
        m.host = self.host.text().strip()
        m.port = self.port.value()
        m.protocol = self.protocol.currentData()
        m.profile_id = self.profile.currentData()
        m.timeout_ms = self.timeout.value()
        m.enabled = self.enabled.isChecked()
        m.notes = self.notes.text()
        self.f_host.set_error(diag.validate_host(m.host) or "")
        self.save_async(self.ctx.repo.save_master, m)


# ---------------------------------------------------------------------------


class LimitField(QWidget):
    """Limite de alarme com opção 'usar o padrão'."""

    def __init__(self, value: float | None, suffix: str, default_text: str, maximum: float):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.use_default = QCheckBox(default_text)
        self.spin = CompactDoubleSpinBox()
        self.spin.setRange(0, maximum)
        self.spin.setDecimals(1)
        self.spin.setSuffix(suffix)
        self.spin.setValue(value or 0)
        self.use_default.setChecked(value is None)
        self.spin.setEnabled(value is not None)
        self.use_default.toggled.connect(lambda on: self.spin.setEnabled(not on))
        lay.addWidget(self.use_default)
        lay.addWidget(self.spin, 1)

    def value(self) -> float | None:
        return None if self.use_default.isChecked() else self.spin.value()


class EquipmentDialog(FormDialog):
    def __init__(self, parent, ctx: AppContext, eq: Equipment | None = None):
        super().__init__(parent, "Editar equipamento" if eq and eq.id else "Novo equipamento",
                         "Cada equipamento é ligado a um módulo slave. O app chega até ele pelo master + número do slave.",
                         600)
        self.ctx = ctx
        topo = ctx.topo
        self.eq = eq or Equipment(master_id=topo.masters[0].id if topo.masters else None,
                                  line_id=topo.lines[0].id if topo.lines else None)
        e = self.eq
        self.name = QLineEdit(e.name)
        self.code = QLineEdit(e.code)
        self.line = QComboBox()
        self.line.addItem("Sem linha", None)
        for ln in topo.lines:
            self.line.addItem(ln.name, ln.id)
        self.line.setCurrentIndex(max(0, self.line.findData(e.line_id)))
        self.master = QComboBox()
        for m in topo.masters:
            self.master.addItem(f"{m.name}  ({m.host}:{m.port})", m.id)
        self.master.setCurrentIndex(max(0, self.master.findData(e.master_id)))
        self.slave = QSpinBox()
        self.slave.setRange(1, 247)
        self.slave.setValue(e.slave_no or 1)
        self.enabled = QCheckBox("Monitorar (ler consumo, temperatura e estado)")
        self.enabled.setChecked(e.enabled)
        self.controllable = QCheckBox("Permitir ligar e desligar pelo app e por agendamentos")
        self.controllable.setChecked(e.controllable)
        st = ctx.settings
        self.temp = LimitField(e.alarm_temp_c, " °C", f"Usar o padrão ({st.default_alarm_temp_c:.0f} °C)", 500)
        cur_default = f"Usar o padrão ({st.default_alarm_current_a:.0f} A)" if st.default_alarm_current_a else \
            "Sem alarme de corrente"
        self.current = LimitField(e.alarm_current_a, " A", cur_default, 10000)
        self.notes = QLineEdit(e.notes)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(10)
        grid.addWidget(Field("Nome", self.name, example="Forno de cura 02"), 0, 0)
        grid.addWidget(Field("Código / patrimônio", self.code, "Opcional."), 0, 1)
        grid.addWidget(Field("Linha de produção", self.line), 1, 0)
        grid.addWidget(Field("Módulo master", self.master, "O master ao qual o slave deste equipamento está ligado."), 1, 1)
        grid.addWidget(Field("Número do slave", self.slave,
                             "Endereço do slave no barramento do master (1 a 40). Não sabe? Use 'Detectar slaves' "
                             "no cadastro do master."), 2, 0, 1, 2)
        grid.addWidget(self.enabled, 3, 0, 1, 2)
        grid.addWidget(self.controllable, 4, 0, 1, 2)
        grid.addWidget(Field("Alarme de temperatura acima de", self.temp), 5, 0)
        grid.addWidget(Field("Alarme de corrente acima de", self.current), 5, 1)
        grid.addWidget(Field("Observações", self.notes), 6, 0, 1, 2)
        self.body.addLayout(grid)
        if not topo.masters:
            self.body.addWidget(Banner("Cadastre um módulo master antes de cadastrar equipamentos.", "warning"))
            self.ok_btn.setEnabled(False)

    def _on_ok(self) -> None:
        e = self.eq
        e.name = self.name.text()
        e.code = self.code.text()
        e.line_id = self.line.currentData()
        e.master_id = self.master.currentData()
        e.slave_no = self.slave.value()
        e.enabled = self.enabled.isChecked()
        e.controllable = self.controllable.isChecked()
        e.alarm_temp_c = self.temp.value()
        e.alarm_current_a = self.current.value()
        e.notes = self.notes.text()
        self.save_async(self.ctx.repo.save_equipment, e)


# ---------------------------------------------------------------------------


class ScanDialog(QDialog):
    """Pergunta a cada número de slave quem responde e cadastra em lote."""

    def __init__(self, parent, ctx: AppContext, master: Master):
        super().__init__(parent)
        self.ctx = ctx
        self.master = master
        self._cancel = False
        self._found: list[int] = []
        self.setWindowTitle("Detectar slaves")
        self.setMinimumSize(620, 600)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(label(f"Detectar slaves em {master.name}", "SectionTitle"))
        lay.addWidget(label(
            f"O app pergunta a cada número de slave, um por vez, em {master.host}:{master.port}. Quem responder "
            "existe. Nada é ligado ou desligado durante a busca.", "Help", wrap=True))
        row = QHBoxLayout()
        self.first = QSpinBox()
        self.first.setRange(0, 247)
        self.first.setValue(1)
        self.last = QSpinBox()
        self.last.setRange(0, 247)
        self.last.setValue(40)
        row.addWidget(label("Do slave", "FieldLabel"))
        row.addWidget(self.first)
        row.addWidget(label("até", "FieldLabel"))
        row.addWidget(self.last)
        row.addStretch(1)
        self.start_btn = button("Procurar", "primary", self._start)
        row.addWidget(self.start_btn)
        lay.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        lay.addWidget(self.progress)
        self.status = label("", "Help", wrap=True)
        lay.addWidget(self.status)
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        form = QGridLayout()
        self.line = QComboBox()
        self.line.addItem("Sem linha", None)
        for ln in ctx.topo.lines:
            self.line.addItem(ln.name, ln.id)
        self.pattern = QLineEdit("Equipamento {n:02d}")
        form.addWidget(Field("Linha para os novos equipamentos", self.line), 0, 0)
        form.addWidget(Field("Nome provisório", self.pattern, "{n:02d} vira o número do slave (01, 02…). "
                                                             "Renomeie depois no cadastro."), 0, 1)
        lay.addLayout(form)
        foot = QHBoxLayout()
        foot.addStretch(1)
        self.close_btn = button("Fechar", None, self._close)
        self.save_btn = button("Cadastrar selecionados", "primary", self._save)
        self.save_btn.setEnabled(False)
        foot.addWidget(self.close_btn)
        foot.addWidget(self.save_btn)
        lay.addLayout(foot)
        self.created = 0
        self._paused_here = False

    def _start(self) -> None:
        a, b = self.first.value(), self.last.value()
        if b < a:
            self.status.setText("O número final deve ser maior que o inicial.")
            return
        units = list(range(a, b + 1))
        self.list.clear()
        self._found = []
        self._cancel = False
        self.progress.setRange(0, len(units))
        self.progress.setValue(0)
        self.start_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.status.setText("Procurando…")
        profile = self.ctx.topo.profile(self.master.profile_id)
        p = profile.points.get("voltage") if profile else None
        fc = p.fc if p and p.fc in (3, 4) else 3
        addr = p.address if p else 0
        if self.ctx.local and self.ctx.engine:
            self.ctx.engine.pause_master(self.master.id, True)
            self._paused_here = True
        m = self.master
        existing = {e.slave_no for e in self.ctx.topo.equipment if e.master_id == m.id}

        def progress(i, n, res):
            pass  # atualização vem pelo resultado final (mantém a thread de UI livre)

        def work():
            import time

            time.sleep(0.6 if self._paused_here else 0)  # deixa o coletor soltar a conexão
            return diag.scan_units(m.host, m.port, m.protocol, units, fc=fc, address=addr,
                                   timeout=max(0.3, min(1.0, m.timeout_ms / 1000)), progress=progress,
                                   cancelled=lambda: self._cancel)

        def done(results):
            self._resume()
            self.start_btn.setEnabled(True)
            self.progress.setValue(self.progress.maximum())
            found = [r for r in results if r.present]
            conn_err = next((r for r in results if not r.present and "conectar" in r.message.lower()), None)
            for r in found:
                is_new = r.unit not in existing
                it = QListWidgetItem(f"Slave {r.unit:02d} — {'novo' if is_new else 'já cadastrado'} ({r.message})")
                it.setData(Qt.ItemDataRole.UserRole, r.unit)
                if is_new:
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(Qt.CheckState.Checked)
                else:
                    it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                self.list.addItem(it)
            if conn_err:
                self.status.setText(f"Não foi possível conectar: {conn_err.message}")
            elif not found:
                self.status.setText("Nenhum slave respondeu. Confira o protocolo do master (TCP × RTU) e a porta.")
            else:
                new = sum(1 for r in found if r.unit not in existing)
                self.status.setText(f"{len(found)} slave(s) responderam; {new} ainda não cadastrado(s).")
            self.save_btn.setEnabled(any(r.unit not in existing for r in found))

        def fail(exc):
            self._resume()
            self.start_btn.setEnabled(True)
            self.status.setText(error_text(exc))

        run_bg(work, on_ok=done, on_err=fail, long=True)

    def _resume(self) -> None:
        if self._paused_here and self.ctx.engine:
            self.ctx.engine.pause_master(self.master.id, False)
            self._paused_here = False

    def _save(self) -> None:
        units = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.flags() & Qt.ItemFlag.ItemIsUserCheckable and it.checkState() == Qt.CheckState.Checked:
                units.append(int(it.data(Qt.ItemDataRole.UserRole)))
        pattern = self.pattern.text().strip() or "Equipamento {n:02d}"
        try:
            pattern.format(n=1)
        except (KeyError, ValueError, IndexError):
            self.status.setText("Nome provisório inválido. Use {n:02d} para o número do slave.")
            return
        line_id = self.line.currentData()
        self.save_btn.setEnabled(False)

        def done(ids):
            self.created = len(ids)
            self.status.setText(f"{len(ids)} equipamento(s) cadastrado(s). Renomeie-os no cadastro.")
            self.accept()

        run_bg(self.ctx.repo.bulk_create_equipment, self.master.id, line_id, units, pattern, on_ok=done,
               on_err=lambda e: (self.save_btn.setEnabled(True), self.status.setText(error_text(e))))

    def _close(self) -> None:
        self._cancel = True
        self._resume()
        self.reject()

    def closeEvent(self, e) -> None:
        self._cancel = True
        self._resume()
        super().closeEvent(e)
