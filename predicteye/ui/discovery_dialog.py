"""Assistente "Descobrir o mapa automaticamente".

Três etapas na mesma janela:
1. Preparar — qual equipamento, como desligar para comparar, quanto tempo ler;
2. Lendo — andamento ao vivo (procura de endereços, leituras ligado/desligado);
3. Resultado — o que foi reconhecido, com o valor de agora, e "Aplicar ao cadastro".

O trabalho com o módulo roda em segundo plano (device.discovery); a janela só mostra.
"""

from __future__ import annotations

import copy
import threading
import time
from datetime import datetime

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QRadioButton,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..device import discovery as D
from ..device.profile import MEASUREMENTS, Point, Profile, default_wyes_profile
from ..model import Master
from ..paths import logs_dir
from . import theme as T
from .components import CompactDoubleSpinBox, Segmented
from .context import AppContext
from .tasks import error_text, run_bg
from .widgets import Banner, Field, Pill, button, confirm, label, num, set_prop

DURATIONS = {
    "normal": dict(on=30.0, off=15.0),
    "long": dict(on=120.0, off=20.0),
}
CONF_TONE = {"alta": "success", "média": "warning", "baixa": "neutral"}
ORDER = ["voltage", "current", "current_2", "current_3", "power", "energy", "temperature", "power_factor",
         "relay_state"]
STEP_KEYS = ["scan", "on", "off", "analyze"]


def _scale_text(s: float) -> str:
    return "× " + f"{s:g}".replace(".", ",")


def _where(p: Point) -> str:
    kind = {
        "uint16": "16 bits", "int16": "16 bits com sinal", "uint32": f"32 bits {p.word_order}",
        "int32": f"32 bits com sinal {p.word_order}", "float32": f"decimal 32 bits {p.word_order}",
        "bool": "liga/desliga", "bit": f"bit {p.bit}",
    }.get(p.type, p.type)
    return f"Função {p.fc:02d} · endereço {p.address} · {kind}"


def _fmt_value(key: str, value: float | None) -> str:
    if value is None:
        return "—"
    if key == "relay_state":
        return "ligado" if value >= 0.5 else "desligado"
    unit = MEASUREMENTS[key][1]
    nd = {"voltage": 1, "current": 2, "power": 0 if abs(value) >= 100 else 1, "energy": 2,
          "temperature": 1, "power_factor": 2}.get(key, 2)
    return f"{num(value, nd)} {unit}".strip()


class _Bridge(QObject):
    progress = Signal(str, str, float, int)
    manual = Signal()


class _Row:
    """Uma linha do resultado: a sugestão + o que a pessoa escolheu (aplicar, medida, escala)."""

    def __init__(self, sug: D.Suggestion):
        self.sug = sug
        self.key = sug.key
        self.check = QCheckBox()
        self.check.setChecked(sug.confidence in ("alta", "média"))
        self.measure: QComboBox | None = None
        self.scale = QComboBox()
        self.on_item = QTableWidgetItem()
        self.off_item = QTableWidgetItem()

    def options(self) -> list[float]:
        """A escala sugerida primeiro; as outras ficam disponíveis para corrigir pelo alicate/visor."""
        table = D.FLOAT_SCALES if self.sug.point.type == "float32" else D.INT_SCALES
        standard = list(table.get(self.key, (1.0,)))
        if self.key == self.sug.key:
            first = [self.sug.point.scale] + list(self.sug.scale_options or [])
            return list(dict.fromkeys(first + standard))
        return standard

    def chosen_scale(self) -> float:
        s = self.scale.currentData()
        return float(s) if s is not None else self.sug.point.scale

    def point(self) -> Point:
        p = copy.deepcopy(self.sug.point)
        if p.fc in (3, 4) and p.type not in ("bit",):
            p.scale = self.chosen_scale()
        return p


class DiscoveryDialog(QDialog):
    def __init__(self, parent, ctx: AppContext, master: Master, slave_no: int | None = None,
                 timings: dict | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.master = master
        self.timings = timings or {}
        self.base_profile: Profile = copy.deepcopy(ctx.topo.profile(master.profile_id) or default_wyes_profile())
        self._cancel = False
        self._running = False
        self._closed = False
        self._paused_here = False
        self._manual_evt = threading.Event()
        self._session: D.DiscoverySession | None = None
        self.disc_result: D.DiscoveryResult | None = None
        self.report_path = None
        self.rows: list[_Row] = []
        self.applied = False
        self.bridge = _Bridge()
        self.bridge.progress.connect(self._on_progress)
        self.bridge.manual.connect(self._on_manual)

        self.setWindowTitle("Descobrir o mapa automaticamente")
        self.setMinimumSize(880, 780)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(12)
        root.addWidget(label(f"Descobrir o mapa — {master.name}", "PageTitle"))
        root.addWidget(label(
            "O app lê o módulo várias vezes, com o equipamento ligado e desligado, e reconhece pelo comportamento "
            "dos números onde estão a tensão, a corrente, a potência, o consumo e a temperatura. Nenhuma "
            "configuração do módulo é alterada.", "Help", wrap=True))
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.stack.addWidget(self._build_prepare())
        self.stack.addWidget(self._build_running())
        self.stack.addWidget(self._build_result())

        foot = QHBoxLayout()
        self.again_btn = button("Testar de novo", None, self._again, icon_name="refresh")
        foot.addWidget(self.again_btn)
        foot.addStretch(1)
        self.close_btn = button("Fechar", None, self.reject)
        self.primary = button("Começar", "primary", self._primary)
        foot.addWidget(self.close_btn)
        foot.addWidget(self.primary)
        root.addLayout(foot)
        self._go(0)
        if slave_no is not None:
            self.select_slave(slave_no)

    # =====================================================================
    # 1. Preparar
    # =====================================================================

    def _build_prepare(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.prep_error = Banner("", "danger")
        self.prep_error.hide()
        lay.addWidget(self.prep_error)

        eqs = sorted((e for e in self.ctx.topo.equipment if e.master_id == self.master.id), key=lambda e: e.slave_no)
        self.eq = QComboBox()
        for e in eqs:
            line = self.ctx.topo.line_name(e.line_id)
            self.eq.addItem(f"Slave {e.slave_no:02d} · {e.name}" + (f" — {line}" if e.line_id else ""), e.id)
        self.eq.addItem("Outro número de slave…", None)
        self.slave = QSpinBox()
        self.slave.setRange(0, 247)
        self.slave.setValue(1)
        self.slave.setMaximumWidth(140)
        self.f_slave = Field("Número do slave", self.slave, "O número que respondeu em 'Procurar slaves'.")
        row = QHBoxLayout()
        row.setSpacing(14)
        row.addWidget(Field("Equipamento para o teste", self.eq,
                            "Escolha um que esteja LIGADO e funcionando agora, consumindo energia."), 3)
        row.addWidget(self.f_slave, 1)
        lay.addLayout(row)
        self.eq.currentIndexChanged.connect(self._eq_changed)

        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 4, 0, 0)
        bl.setSpacing(4)
        bl.addWidget(label("Comparar com o equipamento desligado", "FieldLabel"))
        bl.addWidget(label("É a comparação que mostra com certeza o que é corrente e potência: elas caem para zero "
                           "quando o equipamento desliga.", "Help", wrap=True))
        self.off_group = QButtonGroup(self)
        self.r_app = QRadioButton("O app desliga por alguns segundos e religa sozinho (recomendado)")
        self.r_app_help = label("", "Muted", wrap=True)
        self.r_manual = QRadioButton("Eu desligo na própria máquina quando o app pedir")
        self.r_none = QRadioButton("Não desligar (o resultado fica menos preciso)")
        for i, rb in enumerate((self.r_app, self.r_manual, self.r_none)):
            self.off_group.addButton(rb, i)
        bl.addWidget(self.r_app)
        bl.addWidget(self.r_app_help)
        bl.addWidget(self.r_manual)
        bl.addWidget(self.r_none)
        lay.addWidget(box)

        self.duration = Segmented([("Normal · 30 s", "normal"), ("Longa · 2 min", "long")], "normal")
        lay.addWidget(Field("Tempo de leitura", self.duration,
                            "A longa encontra com mais certeza o contador de energia (kWh), que anda devagar."))
        self.wide = QCheckBox("Procurar também nos endereços altos (0 a 999). Mais lento: use se o teste normal "
                              "não encontrar nada.")
        lay.addWidget(self.wide)

        self.remote = Banner("A coleta deste master roda em outro computador. O módulo aceita uma conexão por vez: "
                             "se o teste falhar por conexão, pare a coleta lá durante o teste.", "warning")
        self.remote.setVisible(not self.ctx.local)
        lay.addWidget(self.remote)
        if self.ctx.local and self.ctx.engine:
            lay.addWidget(label("A coleta deste master fica pausada durante o teste e volta sozinha no final.",
                                "Muted", wrap=True))
        lay.addStretch(1)
        self._eq_changed()
        return page

    def select_slave(self, slave_no: int) -> None:
        for i in range(self.eq.count()):
            e = self.ctx.topo.eq(self.eq.itemData(i))
            if e and e.slave_no == slave_no:
                self.eq.setCurrentIndex(i)
                return
        self.eq.setCurrentIndex(self.eq.count() - 1)
        self.slave.setValue(slave_no)

    def _current_eq(self):
        return self.ctx.topo.eq(self.eq.currentData())

    def _slave_no(self) -> int:
        e = self._current_eq()
        return e.slave_no if e else self.slave.value()

    def _app_off_problem(self) -> str:
        if not self.base_profile.relay.enabled:
            return "Indisponível: o perfil de comunicação não tem comando de relé."
        if not self.ctx.commands_enabled():
            return "Indisponível: os comandos estão bloqueados (Configurações) ou a coleta está parada."
        e = self._current_eq()
        if e and not e.controllable:
            return "Indisponível: este equipamento está cadastrado como \"somente monitoramento\"."
        return ""

    def _eq_changed(self) -> None:
        self.f_slave.setVisible(self._current_eq() is None)
        problem = self._app_off_problem()
        self.r_app.setEnabled(not problem)
        self.r_app_help.setText(problem or "Usa o comando de liga/desliga do cadastro. O equipamento fica desligado "
                                            "por cerca de 15 a 20 segundos. Se você ainda não testou o liga/desliga "
                                            "pelo app, prefira desligar na própria máquina.")
        if problem and self.r_app.isChecked() or self.off_group.checkedButton() is None:
            (self.r_manual if problem else self.r_app).setChecked(True)

    def _off_method(self) -> str:
        return {0: "app", 1: "manual", 2: "none"}.get(self.off_group.checkedId(), "none")

    # =====================================================================
    # 2. Lendo
    # =====================================================================

    def _build_running(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        steps = QWidget()
        sl = QVBoxLayout(steps)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(6)
        self.step_labels: dict[str, QLabel] = {}
        texts = {"scan": "Procurar onde o módulo tem dados", "on": "Ler com o equipamento ligado",
                 "off": "Ler com o equipamento desligado", "analyze": "Reconhecer as medidas"}
        for key in STEP_KEYS:
            lb = QLabel()
            lb.setTextFormat(Qt.TextFormat.RichText)
            self.step_labels[key] = lb
            sl.addWidget(lb)
        self._step_texts = texts
        lay.addWidget(steps)
        self.run_title = label("", "SectionTitle", wrap=True)
        lay.addWidget(self.run_title)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        lay.addWidget(self.bar)
        self.run_info = label("", "Muted")
        lay.addWidget(self.run_info)
        self.manual_banner = Banner("Desligue o equipamento AGORA pela chave/botão da própria máquina (não desligue o "
                                    "disjuntor do módulo, senão ele para de responder). Depois clique em "
                                    "\"Já desliguei\".", "warning", "Já desliguei", self._manual_done)
        self.manual_banner.hide()
        lay.addWidget(self.manual_banner)
        lay.addStretch(1)
        return page

    def _set_steps(self, active: str, skipped: set[str] = frozenset()) -> None:
        idx = STEP_KEYS.index(active) if active in STEP_KEYS else len(STEP_KEYS)
        for i, key in enumerate(STEP_KEYS):
            text = self._step_texts[key]
            if key in skipped:
                html = f'<span style="color:{T.INK_4}">–&nbsp;&nbsp;{text} (não será feito)</span>'
            elif i < idx:
                html = f'<span style="color:{T.SUCCESS}">✓</span>&nbsp;&nbsp;<span style="color:{T.INK_2}">{text}</span>'
            elif i == idx:
                html = f'<span style="color:{T.ACCENT}">●</span>&nbsp;&nbsp;<b>{text}</b>'
            else:
                html = f'<span style="color:{T.INK_4}">○&nbsp;&nbsp;{text}</span>'
            self.step_labels[key].setText(html)

    def _on_progress(self, step: str, text: str, remaining: float, n: int) -> None:
        if self._closed:
            return
        skipped = {"off"} if self._plan["off"] == "none" else set()
        self._set_steps("off" if step == "restore" else step, skipped)
        self.run_title.setText(text)
        total = self._plan["on_s"] if step == "on" else self._plan["off_s"]
        if step in ("on", "off") and total > 0 and n:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(1000 * max(0.0, min(1.0, 1 - remaining / total))))
            self.run_info.setText(f"{n} leitura(s) · faltam {max(0, round(remaining))} s")
        else:
            self.bar.setRange(0, 0)  # ocupado, sem tempo definido
            self.run_info.setText("")

    def _on_manual(self) -> None:
        if self._closed:
            return
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.run_info.setText("Esperando você desligar o equipamento…")
        self.manual_banner.show()

    def _manual_done(self) -> None:
        self.manual_banner.hide()
        self._manual_evt.set()

    # =====================================================================
    # 3. Resultado
    # =====================================================================

    def _build_result(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.summary = Banner("", "info")
        lay.addWidget(self.summary)
        self.relay_line = Banner("", "info")
        lay.addWidget(self.relay_line)
        self.msgs = label("", "Help", wrap=True)
        lay.addWidget(self.msgs)
        self.table = QTableWidget(0, 7)
        self.table.setObjectName("CellTable")
        self.table.setHorizontalHeaderLabels(["Usar", "Medida", "Onde está no módulo", "Escala", "Ligado",
                                              "Desligado", "Certeza"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 52), (1, 150), (3, 124), (4, 104), (5, 100), (6, 92)):
            hh.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        self.table.itemSelectionChanged.connect(self._row_selected)
        self.table.setMinimumHeight(44 * 6 + 40)
        lay.addWidget(self.table, 1)
        self.why = label("", "Help", wrap=True)
        lay.addWidget(self.why)

        self.derive_box = QWidget()
        dl = QHBoxLayout(self.derive_box)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(14)
        self.derive = QCheckBox("Calcular a potência pela corrente (o módulo não mede potência)")
        self.volts = QSpinBox()
        self.volts.setRange(1, 1000)
        self.volts.setValue(220)
        self.volts.setSuffix(" V")
        self.volts.setMaximumWidth(120)
        self.pf = CompactDoubleSpinBox()
        self.pf.setDecimals(2)
        self.pf.setRange(0.1, 1.0)
        self.pf.setSingleStep(0.05)
        self.pf.setValue(1.0)
        self.pf.setMaximumWidth(120)
        self.three = QCheckBox("Trifásico")
        self.three.setToolTip("Equipamento de 3 fases: potência = 1,73 × tensão entre fases × média das correntes "
                              "× fator de potência.")
        dl.addWidget(self.derive, 0, Qt.AlignmentFlag.AlignBottom)
        dl.addWidget(Field("Tensão da rede", self.volts))
        dl.addWidget(Field("Fator de potência", self.pf, "1 para resistências (fornos, aquecedores)."))
        dl.addWidget(self.three, 0, Qt.AlignmentFlag.AlignBottom)
        dl.addStretch(1)
        lay.addWidget(self.derive_box)

        target = QWidget()
        tl = QVBoxLayout(target)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(2)
        tl.addWidget(label("Onde aplicar", "FieldLabel"))
        self.t_new = QRadioButton(f"Criar um perfil novo para o master {self.master.name} (recomendado)")
        self.t_update = QRadioButton()
        self.t_group = QButtonGroup(self)
        self.t_group.addButton(self.t_update, 0)
        self.t_group.addButton(self.t_new, 1)
        self.t_new.setChecked(True)
        tl.addWidget(self.t_new)
        self.others_box = QWidget()
        ol = QHBoxLayout(self.others_box)
        ol.setContentsMargins(24, 0, 0, 0)
        self._others: set[int] = set()
        self.others_btn = button("Usar também em outros masters…", None, self._pick_others, icon_name="server")
        self.others_btn.setToolTip("Marque os masters com o MESMO tipo de módulo (ex.: as outras linhas de "
                                   "módulo único).")
        ol.addWidget(self.others_btn)
        ol.addStretch(1)
        self.others_box.setVisible(len(self.ctx.topo.masters) > 1)
        tl.addWidget(self.others_box)
        tl.addWidget(self.t_update)
        self.t_new.toggled.connect(self.others_btn.setEnabled)
        lay.addWidget(target)

        rep = QHBoxLayout()
        self.report_label = label("", "Muted", wrap=True)
        rep.addWidget(self.report_label, 1)
        rep.addWidget(button("Abrir pasta", None, self._open_folder))
        rep.addWidget(button("Salvar cópia do relatório…", None, self._save_copy, icon_name="download"))
        lay.addLayout(rep)
        self.apply_error = label("", "Error", wrap=True)
        lay.addWidget(self.apply_error)
        return page

    def _show_result(self, payload) -> None:
        if self._closed:
            return
        res, path = payload
        self.disc_result = res
        self.report_path = path
        self._running = False
        cap = res.capture
        found = [MEASUREMENTS[k][0].lower() for k in ORDER if k in res.suggestions]
        if cap.relay_restored is False:
            self.summary.set("ATENÇÃO: o app não conseguiu religar o equipamento. Religue agora pelo "
                             "Monitoramento ou na própria máquina.", "danger")
            self.ctx.notify.emit("O teste não conseguiu religar o equipamento. Religue-o agora.", "danger")
        elif res.found_consumption:
            extra = " A potência será calculada pela corrente." if res.power_from_current else ""
            self.summary.set("Encontrado: " + ", ".join(found) + f". Com isso o consumo passa a aparecer.{extra} "
                             "Confira os valores abaixo e clique em \"Aplicar ao cadastro\".", "success")
        elif found:
            self.summary.set("Encontrado: " + ", ".join(found) + ". A corrente e a potência não foram reconhecidas: "
                             "veja as observações abaixo.", "warning")
        else:
            self.summary.set("Nada foi reconhecido. Veja as observações e mande o relatório para análise.", "warning")
        if cap.off_method == "app" and res.off_effective:
            self.relay_line.set("Liga/desliga pelo app: FUNCIONOU. O equipamento desligou e religou durante o teste.",
                                "success")
        elif cap.off_method == "app":
            self.relay_line.set("Liga/desliga pelo app: o módulo aceitou o comando, mas o equipamento NÃO desligou. "
                                "Confira o \"Comando do relé\" no perfil (Diagnóstico → passo 5 testa endereços).",
                                "danger")
        else:
            self.relay_line.set("O liga/desliga pelo app não foi testado agora (você escolheu "
                                + ("desligar na máquina" if cap.off_method == "manual" else "não desligar")
                                + "). Para testar, rode de novo com \"O app desliga\".", "info")
        msgs = list(res.messages)
        if cap.off_method == "manual":
            msgs.insert(0, "Pode religar o equipamento na máquina.")
        self.msgs.setText("\n".join(f"• {m}" for m in msgs))
        self.msgs.setVisible(bool(msgs))

        self.table.setHorizontalHeaderItem(2, QTableWidgetItem(
            "Onde está no módulo" + (" (numeração desde 1)" if res.address_base == 1 else "")))
        self.table.setRowCount(0)
        self.rows = []
        for key in ORDER:
            sug = res.suggestions.get(key)
            if not sug:
                continue
            self._add_row(_Row(sug))
        if self.rows:
            self.table.selectRow(0)
        self.derive.setChecked(res.power_from_current)
        self.volts.setValue(int(round(res.nominal_voltage_v or 220)))
        self.pf.setValue(self.base_profile.nominal_pf or 1.0)
        self.three.setChecked(res.three_phase or self.base_profile.three_phase)
        self._update_derive_box()

        used = sum(1 for m in self.ctx.topo.masters if m.profile_id == self.master.profile_id)
        self.t_update.setText(f"Atualizar o perfil \"{self.base_profile.name}\" — usado por {used} master(s). "
                              "Só faça isso se TODOS forem o mesmo tipo de módulo. Uma cópia do mapa atual é guardada.")
        self.report_label.setText(f"Relatório do teste salvo: {path.name} (pasta de logs). Mande este arquivo se "
                                  "precisar de ajuda." if path else "Não foi possível salvar o relatório na pasta de logs.")
        self.report_label.setToolTip(str(path) if path else "")
        self.apply_error.setText("")
        self.primary.setEnabled(bool(self.rows) and cap.relay_restored is not False)
        self._go(2)

    def _add_row(self, row: _Row) -> None:
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.rows.append(row)
        box = QWidget()
        bl = QHBoxLayout(box)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(row.check)
        self.table.setCellWidget(r, 0, box)
        if row.sug.ambiguous_with:
            row.measure = QComboBox()
            for k in (row.sug.key, row.sug.ambiguous_with):
                name, unit = MEASUREMENTS[k]
                row.measure.addItem(f"{name} ({unit})", k)
            row.measure.setToolTip("Não deu para ter certeza: confira o valor com um alicate (A) ou com a "
                                   "potência da placa do equipamento (W).")
            row.measure.currentIndexChanged.connect(lambda _=0, rw=row: self._measure_changed(rw))
            self.table.setCellWidget(r, 1, row.measure)
        else:
            name, unit = MEASUREMENTS[row.key]
            self.table.setItem(r, 1, QTableWidgetItem(f"{name} ({unit})" if unit and row.key != "relay_state"
                                                      else name))
        where = QTableWidgetItem(_where(row.sug.point))
        where.setFont(T.font("mono", 12))
        self.table.setItem(r, 2, where)
        self._fill_scales(row)
        row.scale.currentIndexChanged.connect(lambda _=0, rw=row: self._refresh_values(rw))
        self.table.setCellWidget(r, 3, row.scale)
        self.table.setItem(r, 4, row.on_item)
        self.table.setItem(r, 5, row.off_item)
        pill = Pill(row.sug.confidence, CONF_TONE.get(row.sug.confidence, "neutral"))
        pill.setToolTip("alta: comprovado pela comparação ligado/desligado; média: provável; baixa: confira antes")
        pbox = QWidget()
        pl = QHBoxLayout(pbox)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        pl.addStretch(1)
        self.table.setCellWidget(r, 6, pbox)
        for c in (1, 2):
            it = self.table.item(r, c)
            if it:
                it.setToolTip(row.sug.reason)
        row.check.toggled.connect(self._update_derive_box)
        self._refresh_values(row)

    def _fill_scales(self, row: _Row) -> None:
        row.scale.blockSignals(True)
        row.scale.clear()
        if row.sug.point.fc in (1, 2) or row.sug.point.type == "bit":
            row.scale.addItem("—", None)
            row.scale.setEnabled(False)
        else:
            for s in row.options():
                v = row.sug.value(scale=s)
                row.scale.addItem(_scale_text(s), s)
                row.scale.setItemData(row.scale.count() - 1, f"Com esta escala: {_fmt_value(row.key, v)}",
                                      Qt.ItemDataRole.ToolTipRole)
            row.scale.setEnabled(row.scale.count() > 1)
        row.scale.setToolTip("Se o valor ficou 10× maior ou menor que o real (alicate, visor), troque a escala.")
        row.scale.blockSignals(False)

    def _measure_changed(self, row: _Row) -> None:
        row.key = row.measure.currentData() if row.measure else row.sug.key
        self._fill_scales(row)
        self._refresh_values(row)
        self._update_derive_box()

    def _refresh_values(self, row: _Row) -> None:
        if row.key == "relay_state":
            on, off = row.sug.raw_on, row.sug.raw_off
        else:
            s = row.chosen_scale()
            on = row.sug.value(scale=s)
            off = row.sug.value(scale=s, raw=row.sug.raw_off) if row.sug.raw_off is not None else None
        row.on_item.setText(_fmt_value(row.key, on))
        row.off_item.setText(_fmt_value(row.key, off) if off is not None else "—")
        row.on_item.setFont(T.font("mono", 12))
        row.off_item.setFont(T.font("mono", 12))

    def _row_selected(self) -> None:
        sel = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not sel or sel[0].row() >= len(self.rows):
            self.why.setText("")
            return
        self.why.setText("Por quê: " + self.rows[sel[0].row()].sug.reason)

    def _chosen(self) -> dict[str, Point]:
        return {row.key: row.point() for row in self.rows if row.check.isChecked()}

    def _update_derive_box(self) -> None:
        chosen = {row.key for row in self.rows if row.check.isChecked()}
        can = "current" in chosen and "power" not in chosen
        self.derive_box.setVisible(can)
        if not can:
            self.derive.setChecked(False)

    # =====================================================================
    # Ações
    # =====================================================================

    def _go(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.again_btn.setVisible(index == 2)
        self.primary.setVisible(index in (0, 2))
        self.primary.setText({0: "Começar", 2: "Aplicar ao cadastro"}.get(index, ""))
        if index == 0:
            self.primary.setEnabled(True)
        self.close_btn.setText("Cancelar" if index == 1 else "Fechar")

    def _primary(self) -> None:
        if self.stack.currentIndex() == 0:
            self._start()
        elif self.stack.currentIndex() == 2:
            self._apply()

    def _again(self) -> None:
        self.prep_error.hide()
        self._go(0)

    def _start(self) -> None:
        slave = self._slave_no()
        method = self._off_method()
        dur = DURATIONS[self.duration.value()]
        self._plan = dict(
            off=method,
            on_s=float(self.timings.get("on", dur["on"])),
            off_s=float(self.timings.get("off", dur["off"])),
            interval=float(self.timings.get("interval", 1.0)),
            settle=float(self.timings.get("settle", 2.0)),
        )
        e = self._current_eq()
        if method == "app" and not self.timings.get("skip_confirm"):
            secs = int(self._plan["off_s"] + self._plan["settle"] + 3)
            if not confirm(self, "Desligar o equipamento?",
                           f"Durante o teste, o app vai DESLIGAR \"{e.name if e else f'slave {slave}'}\" por cerca de "
                           f"{secs} segundos e religar sozinho em seguida.\n\nConfirme que é seguro desligar agora.",
                           "Começar o teste", True):
                return
        timeout = max(0.3, min(1.5, self.master.timeout_ms / 1000))
        timeout = float(self.timings.get("timeout", timeout))
        try:
            session = D.DiscoverySession(self.master.host, self.master.port, self.master.protocol, slave,
                                         self.base_profile, timeout=timeout,
                                         reg_end=999 if self.wide.isChecked() else 199,
                                         cancelled=lambda: self._cancel)
        except D.DiscoveryError as exc:
            self._show_prep_error(str(exc))
            return
        self._session = session
        self._cancel = False
        self._running = True
        self._manual_evt.clear()
        self.prep_error.hide()
        self._go(1)
        self._set_steps("scan", {"off"} if method == "none" else set())
        self.run_title.setText("Conectando ao módulo…")
        self.bar.setRange(0, 0)
        self.run_info.setText("")
        if self.ctx.local and self.ctx.engine:
            self.ctx.engine.pause_master(self.master.id, True)
            self._paused_here = True
        plan = dict(self._plan)
        paused = self._paused_here
        bridge = self.bridge

        def wait_manual() -> bool:
            bridge.manual.emit()
            while not self._manual_evt.wait(0.1):
                if self._cancel:
                    return False
            return not self._cancel

        def work():
            if paused:
                time.sleep(0.6)  # deixa o coletor soltar a conexão (o módulo aceita uma por vez)
            return D.run_guided(session, plan["off"], plan["on_s"], plan["off_s"], plan["interval"],
                                plan["settle"], progress=bridge.progress.emit, wait_manual_off=wait_manual)

        run_bg(work, on_ok=self._captured, on_err=self._failed, long=True)

    def _captured(self, capture: D.Capture) -> None:
        self._resume()
        if self._closed:
            return
        if self._cancel:
            self._running = False
            msg = "Teste cancelado."
            if capture.relay_restored:
                msg += " O equipamento foi religado."
            elif capture.relay_restored is False:
                msg += " ATENÇÃO: não foi possível religar o equipamento. Religue-o agora."
            self._show_prep_error(msg, "warning" if capture.relay_restored is not False else "danger")
            return
        self._set_steps("analyze", {"off"} if capture.off_method == "none" else set())
        self.run_title.setText("Reconhecendo as medidas…")
        self.bar.setRange(0, 0)
        self.run_info.setText(f"{len(capture.phase('on'))} leituras ligado, {len(capture.phase('off'))} desligado")
        profile = self.base_profile
        e = self._current_eq()
        master = self.master

        def analyze():
            res = D.analyze(capture, profile)
            txt = D.report_text(res, master.name, e.name if e else "", __version__)
            path = None
            try:
                path = logs_dir() / f"descoberta_{capture.started_at:%Y%m%d_%H%M%S}_slave{capture.slave_no:02d}.txt"
                path.write_text(txt, encoding="utf-8")
            except OSError:
                path = None
            return res, path

        run_bg(analyze, on_ok=self._show_result, on_err=self._failed)

    def _failed(self, exc: Exception) -> None:
        self._resume()
        self._running = False
        if self._closed:
            return
        text = str(exc) if isinstance(exc, D.DiscoveryError) else error_text(exc)
        cap = self._session.capture if self._session else None
        if cap is not None and cap.relay_restored is False:
            text += "\n\nATENÇÃO: o equipamento pode ter ficado desligado. Religue-o pelo Monitoramento ou na máquina."
        self._show_prep_error(text)

    def _show_prep_error(self, text: str, tone: str = "danger") -> None:
        self.prep_error.set(text, tone)
        self.prep_error.show()
        self._go(0)

    def _resume(self) -> None:
        if self._paused_here and self.ctx.engine:
            self.ctx.engine.pause_master(self.master.id, False)
        self._paused_here = False

    def _apply(self) -> None:
        if not self.disc_result:
            return
        chosen = self._chosen()
        if not chosen:
            self.apply_error.setText("Marque ao menos uma medida em \"Usar\".")
            return
        derive = self.derive.isChecked() and self.derive_box.isVisible()
        new = D.apply_to_profile(self.base_profile, self.disc_result, chosen, derive, float(self.volts.value()),
                                 float(self.pf.value()), self.three.isChecked() if derive else None)
        errors = new.validate()
        if errors:
            self.apply_error.setText("\n".join(f"• {x}" for x in errors))
            return
        stamp = datetime.now().strftime("%d/%m %H:%M:%S")
        update_shared = self.t_update.isChecked()
        used = sum(1 for m in self.ctx.topo.masters if m.profile_id == self.master.profile_id)
        if update_shared and used > 1 and not confirm(
                self, "Atualizar o perfil",
                f"O perfil \"{self.base_profile.name}\" é usado por {used} masters. Todos passam a usar o mapa novo "
                "(é o esperado quando os módulos são do mesmo modelo). Continuar?", "Aplicar"):
            return
        repo = self.ctx.repo
        master = copy.deepcopy(self.master)
        base = copy.deepcopy(self.base_profile)
        pid = self.master.profile_id
        others = [copy.deepcopy(m) for m in self.ctx.topo.masters if m.id in self._others]

        def work():
            if update_shared and pid:
                backup = copy.deepcopy(base)
                backup.name = f"{base.name} (antes da descoberta {stamp})"[:120]
                repo.save_profile(None, backup)
                new.name = base.name
                return repo.save_profile(pid, new)
            new.name = f"Mapa de {master.name} ({stamp})"[:120]
            new_id = repo.save_profile(None, new)
            for mm in [master] + others:
                mm.profile_id = new_id
                repo.save_master(mm)
            return new_id

        self.primary.setEnabled(False)
        self.apply_error.setText("")

        def done(_):
            self.applied = True
            self.ctx.reload_topology()
            self.ctx.notify.emit("Mapa aplicado. Em alguns segundos o cartão do equipamento mostra os novos valores.",
                                 "success")
            self.accept()

        def fail(exc):
            self.primary.setEnabled(True)
            self.apply_error.setText(error_text(exc))

        run_bg(work, on_ok=done, on_err=fail)

    def _pick_others(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Usar também em")
        dlg.setMinimumSize(460, 440)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.addWidget(label("Marque só os masters com o MESMO tipo de módulo deste teste.", "Help", wrap=True))
        lst = QListWidget()
        for m in self.ctx.topo.masters:
            if m.id == self.master.id:
                continue
            it = QListWidgetItem(f"{m.name}  ({m.host})")
            it.setData(Qt.ItemDataRole.UserRole, m.id)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if m.id in self._others else Qt.CheckState.Unchecked)
            lst.addItem(it)
        lay.addWidget(lst, 1)
        row = QHBoxLayout()

        def mark(on: bool) -> None:
            for i in range(lst.count()):
                lst.item(i).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

        row.addWidget(button("Marcar todos", None, lambda: mark(True)))
        row.addWidget(button("Desmarcar todos", None, lambda: mark(False)))
        row.addStretch(1)
        row.addWidget(button("OK", "primary", dlg.accept))
        lay.addLayout(row)
        if dlg.exec():
            self._others = {lst.item(i).data(Qt.ItemDataRole.UserRole) for i in range(lst.count())
                            if lst.item(i).checkState() == Qt.CheckState.Checked}
            self.others_btn.setText(f"Usar também em {len(self._others)} outro(s) master(s)…" if self._others
                                    else "Usar também em outros masters…")

    def _open_folder(self) -> None:
        folder = self.report_path.parent if self.report_path else logs_dir()
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _save_copy(self) -> None:
        if not self.disc_result:
            return
        name = self.report_path.name if self.report_path else "descoberta.txt"
        dest, _ = QFileDialog.getSaveFileName(self, "Salvar relatório", name, "Texto (*.txt)")
        if not dest:
            return
        e = self._current_eq()
        try:
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(D.report_text(self.disc_result, self.master.name, e.name if e else "", __version__))
        except OSError as exc:
            self.apply_error.setText(f"Não foi possível salvar: {exc}")

    # -- fechar ---------------------------------------------------------------

    def _shutdown(self) -> None:
        """Ao fechar no meio do teste: cancela; o relé é religado pela própria tarefa de fundo."""
        self._cancel = True
        self._manual_evt.set()
        self._closed = True
        self._resume()

    def reject(self) -> None:
        if self._running and not confirm(self, "Cancelar o teste?",
                                         "O teste ainda está em andamento. Se o app desligou o equipamento, ele é "
                                         "religado antes de parar.", "Cancelar o teste"):
            return
        self._shutdown()
        super().reject()

    def accept(self) -> None:
        self._shutdown()
        super().accept()

    def closeEvent(self, e) -> None:
        self._shutdown()
        super().closeEvent(e)
