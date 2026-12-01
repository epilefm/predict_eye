"""Agendamentos: liga/desliga programado, como um Agendador de Tarefas para os equipamentos."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, time, timedelta

from PySide6.QtCore import QDate, Qt, QTime, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QTreeWidgetItemIterator,
    QVBoxLayout,
    QWidget,
)

from ...engine.schedule import describe_rule, find_conflicts, next_runs, week_bands
from ...model import ACTIONS, LAST_DAY, RULE_KINDS, WEEKDAYS, Rule, Schedule, Target
from .. import theme as T
from ..context import AppContext
from ..tasks import error_text, run_bg
from ..widgets import Banner, Field, LegendDot, WeekTimeline, button, confirm, info, label, section, set_prop


class RuleEditor(QFrame):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("Card")
        self.rule: Rule | None = None
        self._loading = False
        lay = QGridLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setHorizontalSpacing(14)
        lay.setVerticalSpacing(10)

        act = QHBoxLayout()
        act.setSpacing(0)
        self.btn_off = QPushButton("Desligar")
        self.btn_on = QPushButton("Ligar")
        for b in (self.btn_off, self.btn_on):
            b.setProperty("kind", "seg")
            b.setCheckable(True)
            act.addWidget(b)
        act.addStretch(1)
        self.btn_off.clicked.connect(lambda: self._set_action("off"))
        self.btn_on.clicked.connect(lambda: self._set_action("on"))
        lay.addWidget(label("Ação", "FieldLabel"), 0, 0)
        lay.addLayout(act, 1, 0)

        self.kind = QComboBox()
        for k in ("weekly", "daily", "monthly", "once"):
            self.kind.addItem(RULE_KINDS[k], k)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        lay.addWidget(Field("Quando", self.kind), 0, 1, 2, 1)

        self.at = QTimeEdit()
        self.at.setDisplayFormat("HH:mm")
        self.at.timeChanged.connect(self._emit)
        lay.addWidget(Field("Horário", self.at), 0, 2, 2, 1)

        # dias da semana
        self.days_box = QWidget()
        dl = QVBoxLayout(self.days_box)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(0)
        self.day_btns = []
        for i, d in enumerate(WEEKDAYS):
            b = QPushButton(d)
            b.setProperty("kind", "seg")
            b.setCheckable(True)
            b.setFixedWidth(52)
            b.toggled.connect(self._emit)
            row.addWidget(b)
            self.day_btns.append(b)
        row.addStretch(1)
        dl.addLayout(row)
        quick = QHBoxLayout()
        quick.addWidget(button("Seg a Sex", "ghost", lambda: self._set_days(0b0011111)))
        quick.addWidget(button("Fim de semana", "ghost", lambda: self._set_days(0b1100000)))
        quick.addWidget(button("Todos", "ghost", lambda: self._set_days(0b1111111)))
        quick.addStretch(1)
        dl.addLayout(quick)
        lay.addWidget(self.days_box, 2, 0, 1, 3)

        self.month_box = QWidget()
        ml = QHBoxLayout(self.month_box)
        ml.setContentsMargins(0, 0, 0, 0)
        self.month_days = QLineEdit()
        self.month_days.setPlaceholderText("1, 15, 28")
        self.month_days.textChanged.connect(self._emit)
        self.last_day = QCheckBox("e no último dia do mês")
        self.last_day.toggled.connect(self._emit)
        ml.addWidget(Field("Dias do mês (separados por vírgula)", self.month_days,
                           "Dia 31 só acontece nos meses que têm 31 dias. Para o fim do mês, use 'último dia'."), 1)
        ml.addWidget(self.last_day, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addWidget(self.month_box, 2, 0, 1, 3)

        self.once_date = QDateEdit()
        self.once_date.setCalendarPopup(True)
        self.once_date.setDisplayFormat("dd/MM/yyyy")
        self.once_date.dateChanged.connect(self._emit)
        self.once_box = Field("Data", self.once_date)
        lay.addWidget(self.once_box, 2, 0, 1, 1)

        rev = QHBoxLayout()
        self.revert = QCheckBox()
        self.revert.toggled.connect(self._emit)
        self.rev_h = QSpinBox()
        self.rev_h.setRange(0, 744)
        self.rev_h.setSuffix(" h")
        self.rev_m = QSpinBox()
        self.rev_m.setRange(0, 59)
        self.rev_m.setSuffix(" min")
        self.rev_h.valueChanged.connect(self._emit)
        self.rev_m.valueChanged.connect(self._emit)
        rev.addWidget(self.revert)
        rev.addWidget(self.rev_h)
        rev.addWidget(self.rev_m)
        rev.addStretch(1)
        lay.addLayout(rev, 3, 0, 1, 3)
        lay.addWidget(label("Exemplo: desligar segunda às 05:00 e ligar de novo automaticamente após 3 h. "
                            "Para ligar em outro dia (ex.: desligar sábado 22:00 e ligar segunda 05:00), "
                            "crie duas regras.", "Muted", wrap=True), 4, 0, 1, 3)
        self.setEnabled(False)

    def load(self, rule: Rule | None) -> None:
        self._loading = True
        self.rule = rule
        self.setEnabled(rule is not None)
        r = rule or Rule()
        self.btn_off.setChecked(r.action == "off")
        self.btn_on.setChecked(r.action == "on")
        self.kind.setCurrentIndex(max(0, self.kind.findData(r.kind)))
        self.at.setTime(QTime(r.at_time.hour, r.at_time.minute))
        for i, b in enumerate(self.day_btns):
            b.setChecked(bool(r.weekdays >> i & 1))
        self.month_days.setText(", ".join(str(d) for d in r.month_days if d != LAST_DAY))
        self.last_day.setChecked(LAST_DAY in r.month_days)
        d = r.once_date or date.today() + timedelta(days=1)
        self.once_date.setDate(QDate(d.year, d.month, d.day))
        self.revert.setChecked(bool(r.revert_after_min))
        mins = r.revert_after_min or 180
        self.rev_h.setValue(mins // 60)
        self.rev_m.setValue(mins % 60)
        self._loading = False
        self._kind_changed()
        self._update_revert_text()

    def _set_action(self, action: str) -> None:
        self.btn_off.setChecked(action == "off")
        self.btn_on.setChecked(action == "on")
        self._emit()

    def _set_days(self, mask: int) -> None:
        self._loading = True
        for i, b in enumerate(self.day_btns):
            b.setChecked(bool(mask >> i & 1))
        self._loading = False
        self._emit()

    def _kind_changed(self) -> None:
        k = self.kind.currentData()
        self.days_box.setVisible(k == "weekly")
        self.month_box.setVisible(k == "monthly")
        self.once_box.setVisible(k == "once")
        self._emit()

    def _update_revert_text(self) -> None:
        other = "ligar" if self.btn_off.isChecked() else "desligar"
        self.revert.setText(f"Depois, {other} de novo automaticamente após")
        self.rev_h.setEnabled(self.revert.isChecked())
        self.rev_m.setEnabled(self.revert.isChecked())

    def _emit(self, *_):
        if self._loading or self.rule is None:
            return
        self._update_revert_text()
        r = self.rule
        r.action = "off" if self.btn_off.isChecked() else "on"
        r.kind = self.kind.currentData()
        t = self.at.time()
        r.at_time = time(t.hour(), t.minute())
        r.weekdays = sum(1 << i for i, b in enumerate(self.day_btns) if b.isChecked())
        days = []
        for part in self.month_days.text().replace(";", ",").split(","):
            part = part.strip()
            if part.isdigit() and 1 <= int(part) <= 31:
                days.append(int(part))
        if self.last_day.isChecked():
            days.append(LAST_DAY)
        r.month_days = sorted(set(days))
        qd = self.once_date.date()
        r.once_date = date(qd.year(), qd.month(), qd.day())
        mins = self.rev_h.value() * 60 + self.rev_m.value()
        r.revert_after_min = mins if self.revert.isChecked() and mins > 0 else None
        self.changed.emit()


class SchedulesPage(QWidget):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.schedules: list[Schedule] = []
        self.editing: Schedule | None = None
        self.dirty = False
        self._loading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 16, 24, 16)
        root.setSpacing(12)
        self.paused_banner = Banner("Todos os agendamentos estão pausados. Nada será ligado ou desligado "
                                    "automaticamente.", "warning", "Retomar agendamentos", self._resume_all)
        self.paused_banner.hide()
        root.addWidget(self.paused_banner)

        split = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(split, 1)

        # -- lista ------------------------------------------------------------
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 8, 0)
        ll.addWidget(button("Novo agendamento", "primary", self._new))
        self.list = QListWidget()
        self.list.setObjectName("ScheduleList")
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(self._select)
        ll.addWidget(self.list, 1)
        self.pause_btn = button("Pausar todos os agendamentos", None, self._pause_all,
                                "Útil em paradas de manutenção: nada é acionado automaticamente até retomar.")
        ll.addWidget(self.pause_btn)
        left.setMinimumWidth(280)
        split.addWidget(left)

        # -- editor -----------------------------------------------------------
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        editor = QWidget()
        el = QVBoxLayout(editor)
        el.setContentsMargins(8, 0, 8, 0)
        el.setSpacing(12)
        self.empty = label("Escolha um agendamento na lista ou crie um novo.", "Help")
        el.addWidget(self.empty)
        self.form = QWidget()
        fl = QVBoxLayout(self.form)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(12)

        head, hl = section(None, None)
        row = QHBoxLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("Ex.: Desligar fim de expediente — Linha 01")
        self.name.textChanged.connect(self._mark_dirty)
        row.addWidget(Field("Nome do agendamento", self.name), 1)
        self.enabled = QCheckBox("Ativo")
        self.enabled.toggled.connect(self._mark_dirty)
        row.addWidget(self.enabled, 0, Qt.AlignmentFlag.AlignBottom)
        hl.addLayout(row)
        vrow = QHBoxLayout()
        self.use_from = QCheckBox("Começa em")
        self.valid_from = QDateEdit()
        self.use_to = QCheckBox("Termina em")
        self.valid_to = QDateEdit()
        for de in (self.valid_from, self.valid_to):
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd/MM/yyyy")
            de.dateChanged.connect(self._mark_dirty)
        for cb in (self.use_from, self.use_to):
            cb.toggled.connect(self._mark_dirty)
        vrow.addWidget(self.use_from)
        vrow.addWidget(self.valid_from)
        vrow.addSpacing(16)
        vrow.addWidget(self.use_to)
        vrow.addWidget(self.valid_to)
        vrow.addStretch(1)
        hl.addWidget(label("Validade (opcional)", "FieldLabel"))
        hl.addLayout(vrow)
        fl.addWidget(head)

        mid = QVBoxLayout()
        mid.setSpacing(12)
        tbox, tl = section("1. Em quais equipamentos", "Marcar a linha inteira inclui também os equipamentos que "
                                                        "forem cadastrados nela no futuro.")
        self.all_check = QCheckBox("Todos os equipamentos da fábrica")
        self.all_check.toggled.connect(self._all_toggled)
        tl.addWidget(self.all_check)
        self.targets = QTreeWidget()
        self.targets.setHeaderHidden(True)
        self.targets.setMinimumHeight(220)
        self.targets.setMaximumHeight(300)
        self.targets.itemChanged.connect(self._mark_dirty)
        tl.addWidget(self.targets, 1)
        mid.addWidget(tbox)

        rbox, rl = section("2. Quando ligar ou desligar", None)
        self.rules = QListWidget()
        self.rules.setMinimumHeight(90)
        self.rules.setMaximumHeight(150)
        self.rules.currentRowChanged.connect(self._rule_selected)
        rl.addWidget(self.rules)
        rrow = QHBoxLayout()
        rrow.addWidget(button("Adicionar regra", None, self._add_rule))
        self.rm_rule = button("Remover regra", "danger", self._remove_rule)
        rrow.addWidget(self.rm_rule)
        rrow.addStretch(1)
        rl.addLayout(rrow)
        self.rule_editor = RuleEditor()
        self.rule_editor.changed.connect(self._rule_changed)
        rl.addWidget(self.rule_editor)
        mid.addWidget(rbox)
        fl.addLayout(mid)

        pbox, pl = section("3. Confira a semana", "Faixas cinza: período em que este agendamento deixa os "
                                                  "equipamentos desligados. Pontos: momento de cada ação.")
        legend = QHBoxLayout()
        legend.addWidget(LegendDot(T.NEUTRAL, "desligado pelo agendamento"))
        legend.addWidget(LegendDot(T.SUCCESS_SOFT, "sem bloqueio"))
        legend.addWidget(LegendDot(T.INK, "desligar", square=False))
        legend.addWidget(LegendDot(T.SUCCESS, "ligar", square=False))
        legend.addStretch(1)
        pl.addLayout(legend)
        self.timeline = WeekTimeline()
        pl.addWidget(self.timeline)
        nrow = QHBoxLayout()
        ncol = QVBoxLayout()
        ncol.addWidget(label("Próximas execuções", "FieldLabel"))
        self.next_label = label("", "Help", wrap=True)
        self.next_label.setTextFormat(Qt.TextFormat.PlainText)
        ncol.addWidget(self.next_label)
        ncol.addStretch(1)
        nrow.addLayout(ncol, 1)
        ccol = QVBoxLayout()
        ccol.addWidget(label("Conflitos com outros agendamentos", "FieldLabel"))
        self.conflicts = label("", "Help", wrap=True)
        ccol.addWidget(self.conflicts)
        ccol.addStretch(1)
        nrow.addLayout(ccol, 1)
        pl.addLayout(nrow)
        fl.addWidget(pbox)

        self.errors = label("", "Error", wrap=True)
        fl.addWidget(self.errors)
        foot = QHBoxLayout()
        self.del_btn = button("Excluir agendamento", "danger", self._delete)
        foot.addWidget(self.del_btn)
        foot.addStretch(1)
        self.discard_btn = button("Descartar alterações", None, self._discard)
        self.save_btn = button("Salvar agendamento", "primary", self._save)
        foot.addWidget(self.discard_btn)
        foot.addWidget(self.save_btn)
        fl.addLayout(foot)
        el.addWidget(self.form)
        el.addStretch(1)
        scroll.setWidget(editor)
        split.addWidget(scroll)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([300, 900])

        # -- retornos pendentes ----------------------------------------------
        pend, pdl = section("Retornos automáticos aguardando", None)
        self.pending = QTableWidget(0, 5)
        self.pending.setHorizontalHeaderLabels(["Quando", "Equipamento", "Ação", "Origem", ""])
        self.pending.verticalHeader().hide()
        self.pending.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.pending.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.pending.setMaximumHeight(160)
        pdl.addWidget(self.pending)
        self.pending_empty = label("Nenhum retorno automático pendente.", "Muted")
        pdl.addWidget(self.pending_empty)
        root.addWidget(pend)

        self.form.hide()
        ctx.topology_changed.connect(self._topology_changed)
        ctx.settings_changed.connect(self._settings_changed)

    # -- dados ----------------------------------------------------------------

    def refresh(self) -> None:
        def load():
            return self.ctx.repo.list_schedules(), self.ctx.repo.list_pending_actions()

        run_bg(load, on_ok=self._loaded, on_err=lambda e: self.errors.setText(error_text(e)))

    def _loaded(self, res) -> None:
        self.schedules, pending = res
        self._fill_list()
        self._fill_pending(pending)

    def _fill_list(self) -> None:
        cur = self.editing.id if self.editing else None
        self.list.blockSignals(True)
        self.list.clear()
        now = datetime.now()
        for sc in self.schedules:
            nxt = next_runs([sc], now, 1, only_enabled=True)
            first = describe_rule(sc.rules[0]) if sc.rules else "sem regras"
            more = f" (+{len(sc.rules) - 1})" if len(sc.rules) > 1 else ""
            when = f"Próximo: {nxt[0].when:%d/%m %H:%M} — {nxt[0].label.lower()}" if nxt else "Sem próximas execuções"
            status = "" if sc.enabled else "  [inativo]"
            it = QListWidgetItem(f"{sc.name}{status}\n{first}{more}\n{when}")
            it.setData(Qt.ItemDataRole.UserRole, sc.id)
            if not sc.enabled:
                it.setForeground(Qt.GlobalColor.gray)
            self.list.addItem(it)
            if sc.id == cur:
                self.list.setCurrentItem(it)
        self.list.blockSignals(False)

    def _fill_pending(self, pending: list[dict]) -> None:
        names = {e.id: e.name for e in self.ctx.topo.equipment}
        self.pending.setRowCount(0)
        for p in pending:
            r = self.pending.rowCount()
            self.pending.insertRow(r)
            self.pending.setItem(r, 0, QTableWidgetItem(p["due_at"].strftime("%d/%m %H:%M")))
            self.pending.setItem(r, 1, QTableWidgetItem(names.get(p["equipment_id"], f"#{p['equipment_id']}")))
            self.pending.setItem(r, 2, QTableWidgetItem(ACTIONS.get(p["action"], p["action"])))
            self.pending.setItem(r, 3, QTableWidgetItem(p["origin"]))
            b = button("Cancelar", "ghost", lambda _=False, pid=p["id"]: self._cancel_pending(pid))
            self.pending.setCellWidget(r, 4, b)
        self.pending.setVisible(bool(pending))
        self.pending_empty.setVisible(not pending)

    def _cancel_pending(self, pid: int) -> None:
        if not confirm(self, "Cancelar retorno automático", "O equipamento NÃO será religado/desligado "
                                                             "automaticamente. Continuar?", "Cancelar retorno", True):
            return
        run_bg(self.ctx.repo.cancel_pending, pid, on_ok=lambda _: self.refresh(),
               on_err=lambda e: info(self, "Erro", error_text(e), True))

    def _topology_changed(self) -> None:
        if self.editing is not None and not self.dirty:
            self._load_targets(self.editing)
        self.refresh()

    def _settings_changed(self) -> None:
        paused = self.ctx.settings.schedules_paused
        self.paused_banner.setVisible(paused)
        self.pause_btn.setVisible(not paused)

    # -- seleção / edição ------------------------------------------------------

    def _select(self, item, _prev=None) -> None:
        if item is None:
            return
        sid = item.data(Qt.ItemDataRole.UserRole)
        if self.editing is not None and self.dirty and self.editing.id != sid:
            if not confirm(self, "Alterações não salvas", "Descartar as alterações do agendamento atual?",
                           "Descartar"):
                self._fill_list()
                return
        sc = next((s for s in self.schedules if s.id == sid), None)
        if sc:
            self._edit(deepcopy(sc))

    def _new(self) -> None:
        if self.editing is not None and self.dirty and not confirm(
                self, "Alterações não salvas", "Descartar as alterações do agendamento atual?", "Descartar"):
            return
        sc = Schedule(name="", enabled=True, rules=[Rule(action="off", kind="weekly", at_time=time(18, 0),
                                                         weekdays=0b0011111)])
        self.list.clearSelection()
        self._edit(sc)
        self.name.setFocus()

    def _edit(self, sc: Schedule) -> None:
        self._loading = True
        self.editing = sc
        self.empty.hide()
        self.form.show()
        self.name.setText(sc.name)
        self.enabled.setChecked(sc.enabled)
        today = date.today()
        vf = sc.valid_from or today
        vt = sc.valid_to or today + timedelta(days=30)
        self.use_from.setChecked(sc.valid_from is not None)
        self.use_to.setChecked(sc.valid_to is not None)
        self.valid_from.setDate(QDate(vf.year, vf.month, vf.day))
        self.valid_to.setDate(QDate(vt.year, vt.month, vt.day))
        self._load_targets(sc)
        self._fill_rules()
        if sc.rules:
            self.rules.setCurrentRow(0)
        else:
            self.rule_editor.load(None)
        self.del_btn.setVisible(sc.id is not None)
        self.errors.setText("")
        self._loading = False
        self.dirty = sc.id is None
        self._update_preview()

    def _load_targets(self, sc: Schedule) -> None:
        self.targets.blockSignals(True)
        self.targets.clear()
        topo = self.ctx.topo
        line_targets = {t.id for t in sc.targets if t.type == "line"}
        eq_targets = {t.id for t in sc.targets if t.type == "equipment"}
        is_all = any(t.type == "all" for t in sc.targets)
        self.all_check.blockSignals(True)
        self.all_check.setChecked(is_all)
        self.all_check.blockSignals(False)
        groups = [(ln.id, ln.name) for ln in topo.lines]
        if any(e.line_id is None for e in topo.equipment):
            groups.append((None, "Sem linha"))
        for line_id, name in groups:
            eqs = [e for e in topo.equipment if e.line_id == line_id]
            top = QTreeWidgetItem([f"{name}  ({len(eqs)})"])
            top.setData(0, Qt.ItemDataRole.UserRole, ("line", line_id))
            flags = top.flags() | Qt.ItemFlag.ItemIsUserCheckable
            if eqs:
                flags |= Qt.ItemFlag.ItemIsAutoTristate
            top.setFlags(flags)
            self.targets.addTopLevelItem(top)
            for e in eqs:
                it = QTreeWidgetItem([e.name + ("" if e.controllable else "  (só monitora)")])
                it.setData(0, Qt.ItemDataRole.UserRole, ("eq", e.id))
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Checked if (e.id in eq_targets or line_id in line_targets)
                                 else Qt.CheckState.Unchecked)
                if not e.controllable:
                    it.setForeground(0, Qt.GlobalColor.gray)
                top.addChild(it)
            if not eqs:
                top.setCheckState(0, Qt.CheckState.Checked if line_id in line_targets else Qt.CheckState.Unchecked)
            top.setExpanded(True)
        self.targets.setEnabled(not is_all)
        self.targets.blockSignals(False)

    def _all_toggled(self, on: bool) -> None:
        self.targets.setEnabled(not on)
        self._mark_dirty()

    def _collect_targets(self) -> list[Target]:
        if self.all_check.isChecked():
            return [Target("all")]
        out = []
        for i in range(self.targets.topLevelItemCount()):
            top = self.targets.topLevelItem(i)
            kind, line_id = top.data(0, Qt.ItemDataRole.UserRole)
            state = top.checkState(0)
            if state == Qt.CheckState.Checked and line_id is not None:
                out.append(Target("line", line_id))
                continue
            for j in range(top.childCount()):
                ch = top.child(j)
                if ch.checkState(0) == Qt.CheckState.Checked:
                    out.append(Target("equipment", ch.data(0, Qt.ItemDataRole.UserRole)[1]))
        return out

    def _fill_rules(self) -> None:
        cur = self.rules.currentRow()
        self.rules.blockSignals(True)
        self.rules.clear()
        for i, r in enumerate(self.editing.rules if self.editing else [], 1):
            self.rules.addItem(f"{i}. {describe_rule(r)}")
        self.rules.blockSignals(False)
        if 0 <= cur < self.rules.count():
            self.rules.setCurrentRow(cur)
        self.rm_rule.setEnabled(self.rules.count() > 0)

    def _rule_selected(self, row: int) -> None:
        if self.editing is None or not 0 <= row < len(self.editing.rules):
            self.rule_editor.load(None)
            return
        self.rule_editor.load(self.editing.rules[row])

    def _add_rule(self) -> None:
        if self.editing is None:
            return
        last = self.editing.rules[-1] if self.editing.rules else None
        r = Rule(action="on" if last and last.action == "off" else "off", kind=last.kind if last else "weekly",
                 at_time=time(6, 0) if last and last.action == "off" else time(18, 0),
                 weekdays=last.weekdays if last else 0b0011111)
        self.editing.rules.append(r)
        self._fill_rules()
        self.rules.setCurrentRow(len(self.editing.rules) - 1)
        self._mark_dirty()

    def _remove_rule(self) -> None:
        row = self.rules.currentRow()
        if self.editing is None or not 0 <= row < len(self.editing.rules):
            return
        del self.editing.rules[row]
        self._fill_rules()
        self.rules.setCurrentRow(min(row, len(self.editing.rules) - 1))
        self._mark_dirty()

    def _rule_changed(self) -> None:
        row = self.rules.currentRow()
        if self.editing and 0 <= row < len(self.editing.rules):
            self.rules.item(row).setText(f"{row + 1}. {describe_rule(self.editing.rules[row])}")
        self._mark_dirty()

    def _mark_dirty(self, *_):
        if self._loading:
            return
        self.dirty = True
        self._update_preview()

    def _sync_editing(self) -> Schedule:
        sc = self.editing
        sc.name = self.name.text().strip()
        sc.enabled = self.enabled.isChecked()
        qf, qt = self.valid_from.date(), self.valid_to.date()
        sc.valid_from = date(qf.year(), qf.month(), qf.day()) if self.use_from.isChecked() else None
        sc.valid_to = date(qt.year(), qt.month(), qt.day()) if self.use_to.isChecked() else None
        sc.targets = self._collect_targets()
        return sc

    def _update_preview(self) -> None:
        if self.editing is None:
            return
        sc = self._sync_editing()
        now = datetime.now()
        week_start = now.date() - timedelta(days=now.weekday())
        bands, markers = week_bands(sc, week_start)
        self.timeline.set_data(bands, markers, now.weekday(), now.hour * 60 + now.minute)
        runs = next_runs([sc], now, 8, only_enabled=False)
        if not sc.enabled:
            self.next_label.setText("Agendamento inativo: nada será executado.")
        elif runs:
            self.next_label.setText("\n".join(
                f"{WEEKDAYS[r.when.weekday()].lower()} {r.when:%d/%m %H:%M}  —  {r.label}" for r in runs))
        else:
            self.next_label.setText("Nenhuma execução futura (confira datas e dias).")
        conflicts = find_conflicts(self.schedules, self.ctx.topo.equipment, now, editing=sc) if sc.enabled else []
        self.conflicts.setText("\n".join(conflicts) if conflicts else "Nenhum conflito nos próximos 14 dias.")
        self.conflicts.setObjectName("Error" if conflicts else "Help")
        self.conflicts.style().unpolish(self.conflicts)
        self.conflicts.style().polish(self.conflicts)
        self.save_btn.setEnabled(self.dirty)
        self.discard_btn.setEnabled(self.dirty and sc.id is not None)

    # -- salvar ---------------------------------------------------------------

    def _save(self) -> None:
        sc = self._sync_editing()
        errors = self.ctx.repo.validate_schedule(sc)
        if errors:
            self.errors.setText("\n".join(f"• {e}" for e in errors))
            return
        self.errors.setText("")
        self.save_btn.setEnabled(False)

        def done(sid):
            sc.id = sid
            self.dirty = False
            self.ctx.notify.emit(f"Agendamento '{sc.name}' salvo. O coletor aplica em poucos segundos.", "success")
            self.refresh()
            self._update_preview()

        def fail(exc):
            self.save_btn.setEnabled(True)
            self.errors.setText(error_text(exc))

        run_bg(self.ctx.repo.save_schedule, sc, on_ok=done, on_err=fail)

    def _discard(self) -> None:
        if self.editing and self.editing.id:
            sc = next((s for s in self.schedules if s.id == self.editing.id), None)
            if sc:
                self._edit(deepcopy(sc))

    def _delete(self) -> None:
        if not self.editing or not self.editing.id:
            return
        if not confirm(self, "Excluir agendamento", f"Excluir '{self.editing.name}'? Retornos automáticos "
                                                    "pendentes dele também serão cancelados.", "Excluir", True):
            return
        sid = self.editing.id

        def done(_):
            self.editing = None
            self.dirty = False
            self.form.hide()
            self.empty.show()
            self.refresh()

        run_bg(self.ctx.repo.delete_schedule, sid, on_ok=done, on_err=lambda e: info(self, "Erro", error_text(e), True))

    def _pause_all(self) -> None:
        if not confirm(self, "Pausar agendamentos", "Nenhum agendamento nem retorno automático será executado até "
                                                    "você retomar. Continuar?", "Pausar"):
            return
        self._set_paused(True)

    def _resume_all(self) -> None:
        self._set_paused(False)

    def _set_paused(self, paused: bool) -> None:
        def work():
            st = self.ctx.repo.get_settings()
            st.schedules_paused = paused
            self.ctx.repo.save_settings(st)

        run_bg(work, on_ok=lambda _: self.ctx.reload_topology(),
               on_err=lambda e: info(self, "Erro", error_text(e), True))

    def has_unsaved(self) -> bool:
        return self.editing is not None and self.dirty
