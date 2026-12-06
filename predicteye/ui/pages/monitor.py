"""Monitoramento ao vivo: status de cada master e equipamento, em cartões ou em lista."""

from __future__ import annotations

import time
from datetime import datetime, timedelta

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...engine.schedule import next_runs
from ...engine.state import MASTER_STATE_LABELS
from ...model import WEEKDAYS
from .. import theme as T
from ..components import MiniStat, MultiSelect, Segmented, settings
from ..context import AppContext
from ..icons import dot_icon, icon
from ..tasks import run_bg
from ..widgets import (
    EquipmentTile,
    FlowGrid,
    Sparkline,
    StateChip,
    ago,
    button,
    confirm,
    energy_text,
    is_on,
    label,
    num,
    power_parts,
    section,
    set_prop,
    state_text,
    visual_state,
)

STATUS_FILTERS = [
    ("Todos", "all"),
    ("Ligados", "on"),
    ("Desligados", "off"),
    ("Com problema", "problem"),
]


def matches_status(live: dict, status: str) -> bool:
    if status == "all":
        return True
    v = visual_state(live)
    if status == "on":
        return live.get("state") == "on"
    if status == "off":
        return live.get("state") == "off"
    if status == "offline":
        return v == "offline"
    if status == "problem":
        return v in ("offline", "alarm", "error", "mismatch")
    return True


def _day_text(when: datetime, now: datetime) -> str:
    if when.date() == now.date():
        return "hoje"
    if when.date() == (now + timedelta(days=1)).date():
        return "amanhã"
    return f"{WEEKDAYS[when.weekday()].lower()} {when:%d/%m}"


class MonitorKpis(QWidget):
    """Faixa de indicadores do topo: o que importa ver de longe."""

    problems = Signal()
    schedules = Signal()

    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.power = MiniStat("Potência agora", "zap", tip="Soma da potência dos equipamentos das linhas filtradas.")
        self.today = MiniStat("Consumo hoje", "banknote",
                              tip="Desde 00:00, pelos totais gravados no banco (atualiza a cada minuto).")
        self.onoff = MiniStat("Ligados", "power")
        self.attention = MiniStat("Atenção", "alert", clickable=True,
                                  tip="Sem comunicação, alarmes e leituras que não conferem. Clique para filtrar.")
        self.next = MiniStat("Próxima ação automática", "clock", clickable=True,
                             tip="O próximo ligar/desligar programado. Clique para abrir os agendamentos.")
        for w in (self.power, self.today, self.onoff, self.attention, self.next):
            lay.addWidget(w, 1)
        self.attention.clicked.connect(self.problems.emit)
        self.next.clicked.connect(self.schedules.emit)


class MasterChip(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("Card")
        self.setFixedSize(330, 62)
        lay = QGridLayout(self)
        lay.setContentsMargins(14, 9, 14, 9)
        lay.setHorizontalSpacing(8)
        lay.setVerticalSpacing(3)
        head = QHBoxLayout()
        head.setSpacing(7)
        ic = QLabel()
        ic.setPixmap(icon("plug", T.INK_3, 15).pixmap(15, 15))
        head.addWidget(ic)
        self.name = label("", "TileName")
        head.addWidget(self.name, 1)
        lay.addLayout(head, 0, 0)
        self.chip = StateChip()
        lay.addWidget(self.chip, 0, 1, Qt.AlignmentFlag.AlignRight)
        self.addr = label("", "TileSlave")
        self.meta = label("", "TileMeta")
        lay.addWidget(self.addr, 1, 0)
        lay.addWidget(self.meta, 1, 1, Qt.AlignmentFlag.AlignRight)

    def set_data(self, name: str, address: str, st: dict) -> None:
        state = st.get("state", "connecting")
        self.name.setText(self.name.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 150))
        self.name.setToolTip(name)
        self.addr.setText(address)
        self.chip.set(MASTER_STATE_LABELS.get(state, state), state)
        total = st.get("slaves_total", 0)
        lat = st.get("latency_ms")
        meta = f"{st.get('slaves_online', 0)}/{total} slaves"
        if lat is not None and state == "online":
            meta += f" · {num(lat, 0)} ms"
        self.meta.setText(meta)
        self.setToolTip(st.get("error") or f"Última comunicação: {ago(st.get('last_ok_at'))}")


class LineSection(QWidget):
    bulk = Signal(object, str)  # line_id, action

    def __init__(self, line_id: int | None, title: str):
        super().__init__()
        self.line_id = line_id
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 10)
        lay.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.title = label(title, "LineTitle")
        head.addWidget(self.title)
        self.kw = label("—", "LinePower")
        self.kw_unit = label("kW agora", "Unit")
        head.addSpacing(4)
        head.addWidget(self.kw, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(self.kw_unit, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addSpacing(6)
        self.c_on = label("", "Count")
        self.c_off = label("", "Count")
        self.c_bad = label("", "Count")
        self.c_on.setProperty("tone", "success")
        self.c_bad.setProperty("tone", "danger")
        for c in (self.c_on, self.c_off, self.c_bad):
            head.addWidget(c, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        self.btn_off = button("Desligar linha", "off", lambda: self.bulk.emit(self.line_id, "off"), icon_name="power")
        self.btn_on = button("Ligar linha", "on", lambda: self.bulk.emit(self.line_id, "on"), icon_name="power")
        head.addWidget(self.btn_off)
        head.addWidget(self.btn_on)
        lay.addLayout(head)
        self.grid = FlowGrid()
        lay.addWidget(self.grid)

    def set_summary(self, total_w: float | None, on: int, off: int, offline: int, alarm: int, can_cmd: bool) -> None:
        v, u = power_parts(total_w)
        self.kw.setText(v)
        self.kw_unit.setText(f"{u} agora")
        self.c_on.setText(f"{on} ligado(s)")
        self.c_off.setText(f"{off} desligado(s)")
        bad = []
        if offline:
            bad.append(f"{offline} sem comunicação")
        if alarm:
            bad.append(f"{alarm} em alarme")
        self.c_bad.setText(" · ".join(bad))
        self.c_bad.setVisible(bool(bad))
        self.btn_off.setEnabled(can_cmd)
        self.btn_on.setEnabled(can_cmd)


class NumItem(QTableWidgetItem):
    """Ordena pela grandeza numérica, não pelo texto formatado."""

    def __lt__(self, other) -> bool:
        a = self.data(Qt.ItemDataRole.UserRole)
        b = other.data(Qt.ItemDataRole.UserRole)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return a < b
        return super().__lt__(other)


class EquipmentTable(QTableWidget):
    """Visualização em lista: uma linha por equipamento, compacta e ordenável."""

    selected_eq = Signal(int)
    toggle = Signal(int, str)

    COLS = ["Situação", "Equipamento", "Linha", "Slave", "Master · IP", "Potência", "Corrente", "Tensão",
            "Temperatura", "Atualizado", ""]
    STATE_ORDER = {"offline": 0, "alarm": 1, "error": 2, "unknown": 3, "on": 4, "off": 5, "disabled": 6}
    EQ_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self):
        super().__init__(0, len(self.COLS))
        self.setHorizontalHeaderLabels(self.COLS)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(40)
        self.setShowGrid(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWordWrap(False)
        self.setIconSize(QSize(10, 10))
        hh = self.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(False)
        hh.setMinimumSectionSize(48)
        widths = {0: 160, 1: 220, 2: 160, 3: 60, 4: 150, 5: 92, 6: 80, 7: 72, 8: 100, 9: 92, 10: 124}
        for c, width in widths.items():
            self.setColumnWidth(c, width)
        hh.setSectionResizeMode(10, QHeaderView.ResizeMode.Fixed)
        self.setSortingEnabled(True)
        self.sortByColumn(2, Qt.SortOrder.AscendingOrder)
        self.buttons: dict[int, QPushButton] = {}
        self.itemSelectionChanged.connect(self._sel)
        self._suppress = False

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        # O nome ocupa a sobra de espaço, mas nunca fica menor que 200 px (aí aparece a rolagem lateral)
        others = sum(self.columnWidth(c) for c in range(self.columnCount()) if c != 1)
        self.setColumnWidth(1, max(200, self.viewport().width() - others))

    def _sel(self) -> None:
        if self._suppress:
            return
        rows = self.selectionModel().selectedRows()
        if rows:
            it = self.item(rows[0].row(), 1)
            if it is not None:
                self.selected_eq.emit(int(it.data(self.EQ_ROLE)))

    def set_equipment(self, eqs: list, topo) -> None:
        self._suppress = True
        self.setSortingEnabled(False)
        self.clearContents()
        self.setRowCount(len(eqs))
        self.buttons = {}
        for r, e in enumerate(eqs):
            m = topo.master(e.master_id)
            values = [("", 0), (e.name, None), (topo.line_name(e.line_id), None), (f"S{e.slave_no:02d}", e.slave_no),
                      (f"{m.host}:{m.port}" if m else "?", None), ("—", -1), ("—", -1), ("—", -1), ("—", -1),
                      ("", 0)]
            for c, (text, sort) in enumerate(values):
                it = NumItem(text) if sort is not None else QTableWidgetItem(text)
                if sort is not None:
                    it.setData(Qt.ItemDataRole.UserRole, sort)
                if c in (5, 6, 7, 8):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if c == 1:
                    it.setData(self.EQ_ROLE, e.id)
                    it.setToolTip(e.name + (f" · código {e.code}" if e.code else ""))
                if c == 4 and m:
                    it.setToolTip(f"{m.name} · {m.host}:{m.port}")
                if c in (3, 4):
                    it.setFont(T.font("mono", 12))
                self.setItem(r, c, it)
            b = QPushButton("")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(28)
            b.setProperty("eq_id", e.id)
            b.clicked.connect(lambda _=False, btn=b: self.toggle.emit(int(btn.property("eq_id")),
                                                                      str(btn.property("next"))))
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(6, 0, 10, 0)
            hl.addWidget(b)
            self.setCellWidget(r, 10, holder)
            self.buttons[e.id] = b
        self.setSortingEnabled(True)
        self._suppress = False

    def update_live(self, snap_eq: dict, topo, ctx, selected: int | None) -> None:
        self._suppress = True
        self.setSortingEnabled(False)
        can_cmd = ctx.commands_enabled()
        for r in range(self.rowCount()):
            name_item = self.item(r, 1)
            if name_item is None:
                continue
            eq_id = int(name_item.data(self.EQ_ROLE))
            e = topo.eq(eq_id)
            if e is None:
                continue
            live = snap_eq.get(eq_id) or {"state": "disabled" if not e.enabled else "unknown"}
            v = visual_state(live)
            st = self.item(r, 0)
            st.setText(state_text(live))
            st.setIcon(dot_icon(T.STATE_COLORS.get(v, T.INK_4), 10))
            st.setForeground(T.qcolor(T.STATE_INK.get(v, T.INK_2)))
            st.setData(Qt.ItemDataRole.UserRole, self.STATE_ORDER.get(v, 9))
            pw = live.get("power_w")
            pv, pu = power_parts(pw)
            self._set_num(r, 5, f"{pv} {pu}" if pw is not None else "—", pw)
            cur = live.get("current_a")
            self._set_num(r, 6, f"{num(cur, 1)} A" if cur is not None else "—", cur)
            volt = live.get("voltage_v")
            self._set_num(r, 7, f"{num(volt, 0)} V" if volt is not None else "—", volt)
            t = live.get("temp_c")
            self._set_num(r, 8, f"{num(t, 1)} °C" if t is not None else "—", t)
            hot = "temp" in (live.get("alarms") or [])
            self.item(r, 8).setForeground(T.qcolor(T.DANGER_INK if hot else T.INK))
            last = live.get("last_ok_at")
            upd = self.item(r, 9)
            upd.setText(ago(last))
            upd.setData(Qt.ItemDataRole.UserRole, last.timestamp() if last else 0)
            upd.setForeground(T.qcolor(T.INK_3))
            b = self.buttons.get(eq_id)
            if b is not None:
                on = is_on(live)
                busy = ctx.is_busy(eq_id)
                b.setProperty("next", "off" if on else "on")
                if not e.controllable:
                    b.setText("Só monitora")
                elif busy:
                    b.setText("Enviando…")
                else:
                    b.setText("Desligar" if on else "Ligar")
                b.setEnabled(e.controllable and can_cmd and live.get("state") in ("on", "off", "online") and not busy)
                set_prop(b, "kind", "off" if on else "on")
        self.setSortingEnabled(True)
        if selected is not None:
            for r in range(self.rowCount()):
                it = self.item(r, 1)
                if it is not None and it.data(self.EQ_ROLE) == selected:
                    if not it.isSelected():
                        self.selectRow(r)
                    break
        else:
            self.clearSelection()
        self._suppress = False

    def _set_num(self, r: int, c: int, text: str, value) -> None:
        it = self.item(r, c)
        it.setText(text)
        it.setData(Qt.ItemDataRole.UserRole, float(value) if value is not None else -1.0)


class DetailPanel(QFrame):
    command = Signal(int, str)
    closed = Signal()
    edit = Signal(int)

    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.eq_id: int | None = None
        self.setObjectName("Card")
        self.setFixedWidth(340)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(8)
        top = QHBoxLayout()
        self.title = label("", "SectionTitle", wrap=True)
        top.addWidget(self.title, 1)
        close = QPushButton("")
        close.setProperty("kind", "icon")
        close.setIcon(icon("x", T.INK_3, 16))
        close.setIconSize(QSize(16, 16))
        close.setFixedSize(30, 30)
        close.setToolTip("Fechar detalhes")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(self.closed.emit)
        top.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(top)
        self.where = label("", "Help", wrap=True)
        lay.addWidget(self.where)
        self.chip = StateChip()
        lay.addWidget(self.chip)
        big = QHBoxLayout()
        self.big = label("—", "Hero")
        self.big_unit = label("kW", "Unit")
        big.addWidget(self.big)
        big.addWidget(self.big_unit, 0, Qt.AlignmentFlag.AlignBottom)
        big.addStretch(1)
        lay.addLayout(big)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(5)
        self.values: dict[str, QLabel] = {}
        rows = [("current", "Corrente"), ("voltage", "Tensão"), ("temp", "Temperatura"), ("pf", "Fator de potência"),
                ("energy", "Energia acumulada"), ("ip", "Master · IP"), ("last", "Última leitura")]
        for i, (k, t) in enumerate(rows):
            grid.addWidget(label(t, "Muted"), i, 0)
            v = label("—", "Mono" if k == "ip" else None)
            v.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.values[k] = v
            grid.addWidget(v, i, 1)
        lay.addLayout(grid)
        self.error = label("", "Error", wrap=True)
        lay.addWidget(self.error)
        lay.addSpacing(4)
        lay.addWidget(label("Potência nas últimas 2 h", "FieldLabel"))
        self.spark_p = Sparkline(T.SERIES_1)
        lay.addWidget(self.spark_p)
        lay.addWidget(label("Temperatura nas últimas 2 h", "FieldLabel"))
        self.spark_t = Sparkline(T.SERIES_2)
        lay.addWidget(self.spark_t)
        btns = QHBoxLayout()
        self.btn_on = button("Ligar", "on", lambda: self.eq_id and self.command.emit(self.eq_id, "on"),
                             icon_name="power")
        self.btn_off = button("Desligar", "off", lambda: self.eq_id and self.command.emit(self.eq_id, "off"),
                              icon_name="power")
        btns.addWidget(self.btn_on)
        btns.addWidget(self.btn_off)
        lay.addLayout(btns)
        lay.addSpacing(4)
        lay.addWidget(label("Últimos comandos", "FieldLabel"))
        self.cmds = label("", "Help", wrap=True)
        self.cmds.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.cmds)
        lay.addStretch(1)
        lay.addWidget(button("Editar no cadastro", "ghost", lambda: self.eq_id and self.edit.emit(self.eq_id),
                             icon_name="pencil"), 0, Qt.AlignmentFlag.AlignLeft)
        self._hist_timer = QTimer(self)
        self._hist_timer.timeout.connect(self._load_history)
        self._hist_timer.start(60000)

    def show_equipment(self, eq_id: int) -> None:
        self.eq_id = eq_id
        self.spark_p.set_values([])
        self.spark_t.set_values([])
        self.cmds.setText("carregando…")
        self.refresh()
        # cliques rápidos em vários cartões: só o último busca o histórico no banco
        if not hasattr(self, "_hist_timer"):
            self._hist_timer = QTimer(self)
            self._hist_timer.setSingleShot(True)
            self._hist_timer.setInterval(250)
            self._hist_timer.timeout.connect(self._load_history)
        self._hist_timer.start()

    def _load_history(self) -> None:
        if self.eq_id is None or not self.isVisible():
            return
        eq_id = self.eq_id
        repo = self.ctx.repo

        def load():
            rows = repo.recent_readings(eq_id, datetime.now() - timedelta(hours=2))
            cmds = repo.recent_commands(eq_id, 5)
            return rows, cmds

        def done(res):
            if eq_id != self.eq_id:
                return
            rows, cmds = res
            live_p = list(self.ctx.history[eq_id]["power"])[-5:]
            live_t = list(self.ctx.history[eq_id]["temp"])[-5:]
            self.spark_p.set_values([r["power_w"] for r in rows] + live_p)
            self.spark_t.set_values([r["temp_c"] for r in rows] + live_t)
            if cmds:
                lines = []
                for c in cmds:
                    verb = "Ligar" if c["action"] == "on" else "Desligar"
                    ok = "ok" if c["status"] == "ok" else ("falhou" if c["status"] == "failed" else c["status"])
                    when = c["requested_at"].strftime("%d/%m %H:%M") if c["requested_at"] else ""
                    who = c["requested_by"] or c["source"]
                    lines.append(f"{when}  {verb} — {ok} ({who})")
                self.cmds.setText("\n".join(lines))
            else:
                self.cmds.setText("Nenhum comando registrado.")

        run_bg(load, on_ok=done, on_err=lambda e: self.cmds.setText("Não foi possível ler o histórico."))

    def refresh(self) -> None:
        if self.eq_id is None:
            return
        eq = self.ctx.topo.eq(self.eq_id)
        if eq is None:
            self.closed.emit()
            return
        st = self.ctx.eq_live(self.eq_id)
        m = self.ctx.topo.master(eq.master_id)
        self.title.setText(eq.name)
        self.where.setText(f"{self.ctx.topo.line_name(eq.line_id)} · slave {eq.slave_no}"
                           + (f" · código {eq.code}" if eq.code else ""))
        state = st.get("state", "unknown")
        self.chip.set(state_text(st), visual_state(st))
        v, u = power_parts(st.get("power_w"))
        self.big.setText(v)
        self.big_unit.setText(u)
        parts = st.get("current_parts") or []
        if len(parts) > 1:
            each = " + ".join("?" if x is None else num(x, 1) for x in parts)
            self.values["current"].setText(f"{num(st.get('current_a'), 2)} A · soma de {len(parts)}")
            self.values["current"].setToolTip(f"Soma de {len(parts)} medições (uma por fase): {each} A")
        else:
            self.values["current"].setText(f"{num(st.get('current_a'), 2)} A")
            self.values["current"].setToolTip("")
        self.values["voltage"].setText(f"{num(st.get('voltage_v'), 1)} V")
        self.values["temp"].setText(f"{num(st.get('temp_c'), 1)} °C")
        self.values["pf"].setText(num(st.get("pf"), 2))
        self.values["energy"].setText(energy_text(st.get("energy_kwh")))
        self.values["ip"].setText(f"{m.host}:{m.port}" if m else "?")
        self.values["ip"].setToolTip(m.name if m else "")
        self.values["last"].setText(ago(st.get("last_ok_at")))
        err = st.get("error") or ""
        if st.get("alarms"):
            names = {"temp": "Temperatura acima do limite", "current": "Corrente acima do limite"}
            err = " · ".join(names.get(a, a) for a in st["alarms"]) + (f"\n{err}" if err else "")
        if st.get("unreadable"):
            from ...device.profile import MEASUREMENTS

            names = ", ".join(MEASUREMENTS.get(k, (k,))[0]
                              for k in st["unreadable"])
            err = (f"O módulo recusou o endereço de: {names}. As outras medidas seguem normais; confira o "
                   "perfil." + (f"\n{err}" if err else ""))
        if st.get("relay_mismatch"):
            err = ("A leitura do relé diz DESLIGADO, mas o equipamento está consumindo: por isso ele aparece como "
                   "ligado. Confira o mapa em Diagnóstico → Descobrir mapa." + (f"\n{err}" if err else ""))
        self.error.setText(err)
        self.error.setVisible(bool(err))
        can = self.ctx.commands_enabled() and eq.controllable and state in ("on", "off", "online") \
            and not self.ctx.is_busy(eq.id)
        self.btn_on.setEnabled(can and state != "on")
        self.btn_off.setEnabled(can and state != "off")


class MonitorPage(QWidget):
    go_to = Signal(str, object)  # página, argumento

    def __init__(self, ctx: AppContext):
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.selected: int | None = None
        self.tiles: dict[int, EquipmentTile] = {}
        self.sections: list[LineSection] = []
        self.master_chips: dict[int, MasterChip] = {}
        self._visible_ids: list[int] = []
        prefs = settings()

        root = QHBoxLayout(self)
        root.setContentsMargins(24, 16, 24, 16)
        root.setSpacing(16)
        main = QVBoxLayout()
        main.setSpacing(12)
        root.addLayout(main, 1)

        self.kpis = MonitorKpis()
        self.kpis.problems.connect(lambda: self.status.set_value("problem"))
        self.kpis.schedules.connect(lambda: self.go_to.emit("schedules", None))
        main.addWidget(self.kpis)
        self._slow_inflight = False
        self._slow_at = 0.0
        self.kpi_timer = QTimer(self)
        self.kpi_timer.setInterval(60_000)
        self.kpi_timer.timeout.connect(self._refresh_slow_kpis)
        self.kpi_timer.start()

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.lines_sel = MultiSelect("Todas as linhas", "linhas", 190)
        self.lines_sel.changed.connect(self._filters_changed)
        bar.addWidget(self.lines_sel)
        saved_status = prefs.value("monitor/status", "all")
        saved_status = "problem" if saved_status == "offline" else saved_status
        self.status = Segmented([(text, val) for text, val in STATUS_FILTERS],
                                saved_status if saved_status in dict((v, 1) for _, v in STATUS_FILTERS) else "all")
        self.status.setToolTip("Mostrar só os equipamentos nesta situação (um clique).")
        self.status.changed.connect(self._filters_changed)
        bar.addWidget(self.status)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar equipamento, código ou IP")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search", T.INK_4, 15), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setMinimumWidth(170)
        self.search.setMaximumWidth(300)
        self.search.textChanged.connect(self._rebuild)
        bar.addWidget(self.search, 1)
        bar.addStretch(0)
        view = prefs.value("monitor/view", "cards")
        self.view = Segmented([("Cartões", "cards", "grid"), ("Lista", "list", "list")],
                              view if view in ("cards", "list") else "cards")
        self.view.setToolTip("Cartões: visão detalhada. Lista: visão compacta, ordenável por coluna.")
        self.view.changed.connect(self._view_changed)
        bar.addWidget(self.view)
        main.addLayout(bar)

        self.masters_row = FlowGrid(item_width=330, spacing=10)
        main.addWidget(self.masters_row)

        self.stack = QStackedWidget()
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.content = QWidget()
        self.content_lay = QVBoxLayout(self.content)
        self.content_lay.setContentsMargins(0, 0, 8, 0)
        self.content_lay.setSpacing(6)
        self.scroll_area.setWidget(self.content)
        self.stack.addWidget(self.scroll_area)
        self.table = EquipmentTable()
        self.table.selected_eq.connect(self._select)
        self.table.toggle.connect(self._command_one)
        self.stack.addWidget(self.table)
        main.addWidget(self.stack, 1)
        self.no_match = label("Nenhum equipamento corresponde aos filtros.", "Help")
        self.no_match.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_match.hide()
        main.addWidget(self.no_match, 1)

        self.empty = self._build_empty()
        main.addWidget(self.empty)
        self.empty.hide()

        self.detail = DetailPanel(ctx)
        self.detail.hide()
        self.detail.closed.connect(self._close_detail)
        self.detail.command.connect(self._command_one)
        self.detail.edit.connect(lambda i: self.go_to.emit("registry", i))
        root.addWidget(self.detail)

        saved = prefs.value("monitor/lines", []) or []
        self._saved_lines: list[str] | None = [saved] if isinstance(saved, str) else list(saved)
        self.stack.setCurrentIndex(0 if self.view.value() == "cards" else 1)
        ctx.topology_changed.connect(self._rebuild)
        ctx.snapshot_updated.connect(self._on_snapshot)

    # -- estado vazio (primeiros passos) ------------------------------------

    def _build_empty(self) -> QWidget:
        frame, lay = section("Primeiros passos",
                             "Ainda não há equipamentos cadastrados. Siga a ordem abaixo — cada passo leva poucos minutos.")
        steps = [
            ("Conecte o banco de dados", "Em Configurações → Banco de dados. O SQL Server do PC servidor ou um arquivo local para testes.",
             "Abrir configurações", "settings"),
            ("Procure os módulos na rede", "O app acha os módulos (IP, porta, protocolo e slaves) e cadastra as "
             "linhas, os masters e os equipamentos de uma vez. Não precisa do ezTCP Manager.",
             "Procurar na rede", "scan"),
            ("Descubra o mapa", "Em Diagnóstico → Descobrir mapa: o app reconhece consumo, corrente e temperatura "
             "comparando o equipamento ligado e desligado.", "Abrir diagnóstico", "diagnostics"),
            ("Teste o liga/desliga", "Em Diagnóstico → passo 5: o app envia o comando, pergunta se o equipamento "
             "obedeceu e salva no perfil (ou desfaz).", "Abrir diagnóstico", "diagnostics"),
            ("Dê nomes", "Em Cadastro, renomeie as linhas e os equipamentos como são conhecidos na fábrica.",
             "Abrir cadastro", "registry"),
        ]
        for i, (title, text, action, page) in enumerate(steps, 1):
            row = QHBoxLayout()
            row.setSpacing(12)
            n = QLabel(str(i))
            n.setObjectName("Step")
            n.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addWidget(n, 0, Qt.AlignmentFlag.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(2)
            col.addWidget(label(title, "FieldLabel"))
            col.addWidget(label(text, "Help", wrap=True))
            row.addLayout(col, 1)
            if page == "scan":
                row.addWidget(button(action, "primary", lambda _=False: self.go_to.emit("registry", "scan"),
                                     icon_name="search"))
            else:
                row.addWidget(button(action, None, lambda _=False, p=page: self.go_to.emit(p, None)))
            lay.addLayout(row)
        return frame

    # -- filtros ------------------------------------------------------------

    def _line_options(self) -> list[tuple[str, object]]:
        topo = self.ctx.topo
        opts: list[tuple[str, object]] = [(ln.name, ln.id) for ln in topo.lines]
        if any(e.line_id is None for e in topo.equipment):
            opts.append(("Sem linha", -1))
        return opts

    def _filters_changed(self) -> None:
        prefs = settings()
        prefs.setValue("monitor/lines", [str(v) for v in self.lines_sel.selected()])
        prefs.setValue("monitor/status", self.status.value())
        self._rebuild()
        self._refresh_slow_kpis(force=True)

    def _view_changed(self, value) -> None:
        settings().setValue("monitor/view", value)
        self.stack.setCurrentIndex(0 if value == "cards" else 1)
        self._on_snapshot(self.ctx.snapshot)

    def _in_lines(self) -> list:
        return [e for e in self.ctx.topo.equipment
                if self.lines_sel.accepts(e.line_id if e.line_id is not None else -1)]

    def _base_filtered(self) -> list:
        """Linhas + busca (sem o filtro de situação: base das contagens do seletor)."""
        q = self.search.text().strip().lower()
        if not q:
            return self._in_lines()
        masters = {m.id: m for m in self.ctx.topo.masters}
        out = []
        for e in self._in_lines():
            m = masters.get(e.master_id)
            hay = " ".join([e.name.lower(), (e.code or "").lower(), m.host if m else "", f"s{e.slave_no:02d}"])
            if q in hay:
                out.append(e)
        return out

    def _filtered(self) -> list:
        topo = self.ctx.topo
        status = self.status.value() or "all"
        snap = self.ctx.snapshot.get("equipment", {})
        out = []
        for e in self._base_filtered():
            live = snap.get(e.id) or {"state": "disabled" if not e.enabled else "unknown"}
            if not matches_status(live, status):
                continue
            out.append(e)
        line_order = {ln.id: i for i, ln in enumerate(topo.lines)}
        out.sort(key=lambda e: (line_order.get(e.line_id, 9999), e.sort_order, e.name))
        return out

    # -- montagem -----------------------------------------------------------

    def _rebuild(self) -> None:
        topo = self.ctx.topo
        opts = self._line_options()
        self.lines_sel.set_options(opts)
        if self._saved_lines is not None and opts:
            valid = {str(v): v for _, v in opts}
            self.lines_sel.set_selected([valid[s] for s in self._saved_lines if s in valid])
            self._saved_lines = None
        has_eq = bool(topo.equipment)
        self.empty.setVisible(not has_eq)
        chips = []
        for m in topo.masters:
            chip = self.master_chips.get(m.id) or MasterChip()
            self.master_chips[m.id] = chip
            chips.append(chip)
        for mid in list(self.master_chips):
            if topo.master(mid) is None:
                self.master_chips.pop(mid).deleteLater()
        self.masters_row.set_items(chips)
        self.masters_row.setVisible(bool(chips))

        eqs = self._filtered()
        self._visible_ids = [e.id for e in eqs]
        self.stack.setVisible(has_eq and bool(eqs))
        self.no_match.setVisible(has_eq and not eqs)

        # cartões por linha (os cartões são reaproveitados)
        for s in self.sections:
            for t in s.grid.items:
                t.setParent(None)
        while self.content_lay.count():
            item = self.content_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self.sections = []
        groups: list[tuple[int | None, str]] = [(ln.id, ln.name) for ln in topo.lines]
        groups.append((None, "Sem linha"))
        for line_id, name in groups:
            line_eqs = [e for e in eqs if e.line_id == line_id]
            if not line_eqs:
                continue
            sec = LineSection(line_id, name)
            sec.bulk.connect(self._command_line)
            tiles = []
            for e in line_eqs:
                tile = self.tiles.get(e.id)
                if tile is None:
                    tile = EquipmentTile(e.id)
                    tile.clicked.connect(self._select)
                    tile.toggle.connect(self._command_one)
                    self.tiles[e.id] = tile
                tiles.append(tile)
            sec.grid.set_items(tiles)
            self.content_lay.addWidget(sec)
            self.sections.append(sec)
        for eq_id in list(self.tiles):
            if topo.eq(eq_id) is None:
                self.tiles.pop(eq_id).deleteLater()
        self.content_lay.addStretch(1)
        self.table.set_equipment(eqs, topo)
        self._on_snapshot(self.ctx.snapshot)

    # -- ao vivo ---------------------------------------------------------------

    def _on_snapshot(self, snap: dict) -> None:
        topo = self.ctx.topo
        eqs = snap.get("equipment", {})
        self._update_kpis(eqs)
        # Filtro por situação: se alguém mudou de estado, a lista visível muda junto
        if (self.status.value() or "all") != "all":
            if [e.id for e in self._filtered()] != self._visible_ids:
                self._rebuild()
                return
        can_cmd = self.ctx.commands_enabled()
        for m in topo.masters:
            chip = self.master_chips.get(m.id)
            if chip:
                st = snap.get("masters", {}).get(m.id) or {"state": "disabled" if not m.enabled else "connecting"}
                chip.set_data(m.name, f"{m.host}:{m.port} · {'TCP' if m.protocol == 'tcp' else 'RTU/TCP'}", st)
        if self.stack.currentIndex() == 1:
            self.table.update_live(eqs, topo, self.ctx, self.selected)
        else:
            for sec in self.sections:
                for tile in sec.grid.items:
                    e = topo.eq(tile.eq_id)
                    if e is None:
                        continue
                    live = eqs.get(tile.eq_id) or {"state": "disabled" if not e.enabled else "unknown"}
                    tile.set_data(e.name, f"S{e.slave_no:02d}", live, e.controllable, self.ctx.is_busy(tile.eq_id),
                                  tile.eq_id == self.selected, can_cmd)
        for sec in self.sections:
            total, on, off, offline, alarm = 0.0, 0, 0, 0, 0
            any_power = False
            for tile in sec.grid.items:
                st = eqs.get(tile.eq_id) or {}
                if st.get("power_w") is not None:
                    total += st["power_w"]
                    any_power = True
                s = st.get("state")
                on += s == "on"
                off += s == "off"
                offline += s == "offline"
                alarm += bool(st.get("alarms"))
            sec.set_summary(total if any_power else None, on, off, offline, alarm, can_cmd)
        if self.detail.isVisible():
            self.detail.refresh()

    # -- indicadores -----------------------------------------------------------

    def _update_kpis(self, eqs: dict) -> None:
        lines_eqs = [e for e in self._in_lines() if e.enabled]
        total_w, any_power = 0.0, False
        on = off = offline = alarm = err = mism = cons = 0
        for e in lines_eqs:
            st = eqs.get(e.id) or {}
            if st.get("power_w") is not None:
                total_w += st["power_w"]
                any_power = True
            s, v = st.get("state"), visual_state(st)
            on += s == "on"
            off += s == "off"
            offline += s == "offline"
            err += s == "error"
            alarm += bool(st.get("alarms"))
            mism += v == "mismatch"
            cons += st.get("consuming") is True
        pv, pu = power_parts(total_w if any_power else None)
        self.kpis.power.set(pv, pu, f"{cons} consumindo agora" if any_power else "Sem medição de potência")
        self.kpis.onoff.set(str(on), f"de {len(lines_eqs)}",
                            f"{off} desligado(s)" + (f" · {offline} sem comunicação" if offline else ""))
        parts = [f"{offline} sem comunicação" if offline else "", f"{alarm} em alarme" if alarm else "",
                 f"{err} erro de leitura" if err else "", f"{mism} relé não confere" if mism else ""]
        n = offline + alarm + err + mism
        self.kpis.attention.set(str(n), "", " · ".join(p for p in parts if p) or "Tudo certo", "up" if n else "down")
        # contagens do seletor de situação (linhas + busca)
        counts = {"all": 0, "on": 0, "off": 0, "problem": 0}
        for e in self._base_filtered():
            st = eqs.get(e.id) or {"state": "disabled" if not e.enabled else "unknown"}
            counts["all"] += 1
            for key in ("on", "off", "problem"):
                counts[key] += matches_status(st, key)
        for text, val in STATUS_FILTERS:
            self.status.set_text(val, f"{text}  {counts[val]}")
        if time.monotonic() - self._slow_at > 60:
            self._refresh_slow_kpis()

    def _refresh_slow_kpis(self, force: bool = False) -> None:
        """Consumo de hoje e próximo agendamento: vêm do banco, a cada minuto (ou ao trocar o filtro)."""
        if self._slow_inflight or (not force and time.monotonic() - self._slow_at < 20):
            return
        self._slow_inflight = True
        self._slow_at = time.monotonic()
        ctx = self.ctx
        all_lines = not self.lines_sel.selected()
        ids = None if all_lines else [e.id for e in self._in_lines()]
        tariff = ctx.settings.tariff_kwh
        paused = ctx.settings.schedules_paused
        now = datetime.now()

        def load():
            today = now.replace(hour=0, minute=0, second=0, microsecond=0)
            kwh = ctx.reports.total_kwh(today, today + timedelta(days=1), ids)
            return kwh, next_runs(ctx.repo.list_schedules(), now, count=1)

        def done(res):
            self._slow_inflight = False
            kwh, runs = res
            self.kpis.today.set(num(kwh, 1 if kwh < 1000 else 0), "kWh",
                                f"≈ R$ {num(kwh * tariff, 2)} (tarifa R$ {num(tariff, 2)}/kWh)")
            if paused:
                self.kpis.next.set("Pausados", "", "Os agendamentos estão pausados (Configurações)", "up")
            elif not runs:
                self.kpis.next.set("—", "", "Nenhum agendamento. Clique para criar um.")
            else:
                r = runs[0]
                self.kpis.next.set(r.when.strftime("%H:%M"), _day_text(r.when, now), f"{r.label} · {r.schedule.name}")

        def fail(_exc):
            self._slow_inflight = False
            self.kpis.today.set("—", "", "Banco indisponível agora", "up")

        run_bg(load, on_ok=done, on_err=fail)

    # -- ações ---------------------------------------------------------------

    def _select(self, eq_id: int) -> None:
        self.selected = eq_id
        self.detail.show()
        self.detail.show_equipment(eq_id)
        self._on_snapshot(self.ctx.snapshot)

    def _close_detail(self) -> None:
        self.selected = None
        self.detail.hide()
        self._on_snapshot(self.ctx.snapshot)

    def select_equipment(self, eq_id: int) -> None:
        if self.ctx.topo.eq(eq_id):
            self._select(eq_id)

    def _command_one(self, eq_id: int, action: str) -> None:
        e = self.ctx.topo.eq(eq_id)
        if e is None:
            return
        verb = "Ligar" if action == "on" else "Desligar"
        if not confirm(self, f"{verb} equipamento", f"{verb} {e.name} ({self.ctx.topo.line_name(e.line_id)})?",
                       verb, danger=action == "off"):
            return
        self.ctx.send_command([eq_id], action, self._show_results)
        self._on_snapshot(self.ctx.snapshot)

    def _command_line(self, line_id, action: str) -> None:
        eqs = [e for e in self.ctx.topo.equipment
               if e.line_id == line_id and e.controllable and e.enabled
               and self.ctx.eq_live(e.id).get("state") in ("on", "off", "online")]
        if not eqs:
            from ..widgets import info

            info(self, "Nada a fazer", "Nenhum equipamento desta linha está comunicando e liberado para comando.")
            return
        verb = "Ligar" if action == "on" else "Desligar"
        delay = self.ctx.settings.group_delay_ms / 1000
        text = (f"{verb} {len(eqs)} equipamento(s) de {self.ctx.topo.line_name(line_id)}?\n\n"
                f"Eles serão acionados um por vez, com {num(delay, 1)} s de intervalo, para evitar pico na rede elétrica.")
        if not confirm(self, f"{verb} linha", text, f"{verb} {len(eqs)}", danger=action == "off"):
            return
        self.ctx.send_command([e.id for e in eqs], action, self._show_results)
        self._on_snapshot(self.ctx.snapshot)

    def _show_results(self, results: list[tuple[int, bool, str]]) -> None:
        ok = [r for r in results if r[1]]
        bad = [r for r in results if not r[1]]
        names = {e.id: e.name for e in self.ctx.topo.equipment}
        if bad:
            first = bad[0]
            msg = f"{len(bad)} falha(s). {names.get(first[0], '')}: {first[2]}"
            if ok:
                msg = f"{len(ok)} ok, " + msg
            self.ctx.notify.emit(msg, "danger")
        elif len(ok) == 1:
            self.ctx.notify.emit(f"{names.get(ok[0][0], '')}: {ok[0][2]}", "success")
        else:
            self.ctx.notify.emit(f"{len(ok)} equipamento(s) acionados com sucesso.", "success")
        self._on_snapshot(self.ctx.snapshot)
        if self.detail.isVisible():
            self.detail._load_history()
