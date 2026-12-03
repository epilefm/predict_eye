"""Consumo e temperatura por período: Resumo (visão geral) e Detalhado (gráfico + tabela).

Os filtros ficam numa barra só e aplicam sozinhos. Cada consulta tem um número de geração: se o
usuário muda o filtro enquanto a anterior ainda carrega, o resultado antigo é descartado. Assim a
tela nunca mostra dados de um filtro com o título de outro.
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QMenu,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...db.reports import GRANULARITIES, bucket_label, period_presets, step, truncate
from .. import theme as T
from ..components import MultiSelect, Segmented, StatCard, TabView, settings
from ..context import AppContext
from ..tasks import error_text, run_bg
from ..widgets import ColumnChart, RankChart, button, info, label, num, section

METRICS = {
    "energy": ("Energia", "kWh"),
    "cost": ("Custo", "R$"),
    "power": ("Potência média", "kW"),
    "temp_max": ("Temp. máxima", "°C"),
    "temp_avg": ("Temp. média", "°C"),
}

MAX_BUCKETS = {"minute": 60 * 24 * 3, "hour": 24 * 93, "day": 800, "week": 600, "month": 600, "year": 100}
GRAN_WORD = {"minute": "minuto", "hour": "hora", "day": "dia", "week": "semana", "month": "mês", "year": "ano"}



# Atalhos de um clique (texto do botão, nome do período em period_presets)
QUICK_PERIODS = [("Hoje", "Hoje"), ("Ontem", "Ontem"), ("7 dias", "Últimos 7 dias"), ("Este mês", "Este mês"),
                 ("Este ano", "Este ano")]

class NumItem(QTableWidgetItem):
    """Ordena pela grandeza numérica, não pelo texto formatado."""

    def __lt__(self, other) -> bool:
        a = self.data(Qt.ItemDataRole.UserRole)
        b = other.data(Qt.ItemDataRole.UserRole)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return a < b
        return super().__lt__(other)


def _when(dt: datetime, granularity: str, now: datetime | None = None) -> str:
    now = now or datetime.now()
    if granularity == "minute":
        return f"às {dt:%H:%M}"
    day = "hoje" if dt.date() == now.date() else ("ontem" if dt.date() == (now - timedelta(days=1)).date()
                                                   else dt.strftime("%d/%m"))
    return f"{day}, {dt:%H}h"


def _range_text(a: datetime, b: datetime) -> str:
    last = b - timedelta(seconds=1)
    if a.date() == last.date():
        return a.strftime("%d/%m/%Y") + (f" {a:%H:%M}–{b:%H:%M}" if (b - a) < timedelta(days=1) else "")
    return f"{a:%d/%m/%Y} a {last:%d/%m/%Y}"


class ConsumptionPage(QWidget):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self._series = []
        self._totals = []
        self._summary = None
        self._query: dict | None = None
        self._gen = 0
        prefs = settings()

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 16, 24, 0)
        root.setSpacing(10)

        # -- barra de filtros (uma linha) ------------------------------------
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.period = QComboBox()
        for name in list(period_presets().keys()) + ["Personalizado"]:
            self.period.addItem(name)
        self.period.setCurrentText(prefs.value("consumption/period", "Hoje"))
        self.period.setFixedWidth(170)
        self.period.setToolTip("Período")
        bar.addWidget(self.period)
        self.d_from = QDateEdit()
        self.d_to = QDateEdit()
        for de, tip in ((self.d_from, "De"), (self.d_to, "Até (inclusive)")):
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd/MM/yyyy")
            de.setFixedWidth(130)
            de.setToolTip(tip)
            bar.addWidget(de)
        self.gran = QComboBox()
        for k, v in GRANULARITIES.items():
            self.gran.addItem(f"Por {GRAN_WORD[k]}", k)
        self.gran.setFixedWidth(130)
        self.gran.setToolTip("Agrupar por")
        bar.addWidget(self.gran)
        self.lines_sel = MultiSelect("Todas as linhas", "linhas", 190)
        bar.addWidget(self.lines_sel)
        self.equipment = QComboBox()
        self.equipment.setFixedWidth(220)
        self.equipment.setToolTip("Equipamento")
        bar.addWidget(self.equipment)
        bar.addStretch(1)
        self.status = label("", "Muted")
        bar.addWidget(self.status)
        self.refresh_btn = button("", "icon", self.refresh, "Atualizar agora", icon_name="refresh")
        bar.addWidget(self.refresh_btn)
        self.export_btn = button("Exportar", None, None, icon_name="download")
        menu = QMenu(self.export_btn)
        menu.addAction("Série do gráfico (CSV)", self._export_series)
        menu.addAction("Tabela por equipamento (CSV)", self._export_table)
        self.export_btn.setMenu(menu)
        bar.addWidget(self.export_btn)
        root.addLayout(bar)
        row2 = QHBoxLayout()
        row2.setSpacing(12)
        self.quick = Segmented([(text, name) for text, name in QUICK_PERIODS], None)
        self.quick.setToolTip("Atalhos de período (um clique). Os outros períodos ficam na lista ao lado.")
        self.quick.changed.connect(lambda name: self.period.setCurrentText(name))
        row2.addWidget(self.quick)
        self.scope_line = label("", "Help")
        row2.addWidget(self.scope_line, 1)
        root.addLayout(row2)

        # -- abas -------------------------------------------------------------
        self.tabs = TabView()
        self.tabs.addTab(self._build_summary(), "Resumo", "layout")
        self.tabs.addTab(self._build_detail(), "Detalhado", "list")
        self.tabs.setCurrentIndex(int(prefs.value("consumption/tab", 0) or 0))
        self.tabs.currentChanged.connect(lambda i: settings().setValue("consumption/tab", i))
        root.addWidget(self.tabs, 1)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(250)
        self._debounce.timeout.connect(self.refresh)
        self.period.currentIndexChanged.connect(self._period_changed)
        for w in (self.d_from, self.d_to):
            w.dateChanged.connect(self._schedule)
        self.gran.currentIndexChanged.connect(self._schedule)
        self.lines_sel.changed.connect(self._lines_changed)
        self.equipment.currentIndexChanged.connect(self._schedule)
        ctx.topology_changed.connect(self._fill_filters)
        self._period_changed(schedule=False)

    # -- montagem -------------------------------------------------------------

    def _scroll(self, inner: QWidget) -> QScrollArea:
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setWidget(inner)
        return sc

    def _build_summary(self) -> QWidget:
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 8, 16)
        lay.setSpacing(12)
        kpis = QHBoxLayout()
        kpis.setSpacing(12)
        self.k_energy = StatCard("Consumo total", "zap")
        self.k_cost = StatCard("Custo estimado", "banknote")
        self.k_peak = StatCard("Maior potência", "trending-up")
        self.k_temp = StatCard("Maior temperatura", "thermometer")
        for k in (self.k_energy, self.k_cost, self.k_peak, self.k_temp):
            kpis.addWidget(k, 1)
        lay.addLayout(kpis)

        chart_box, cl = section(None)
        head = QHBoxLayout()
        self.s_chart_title = label("Consumo", "SectionTitle")
        head.addWidget(self.s_chart_title)
        head.addStretch(1)
        self.s_chart_hint = label("", "Muted")
        head.addWidget(self.s_chart_hint)
        cl.addLayout(head)
        self.s_chart = ColumnChart()
        self.s_chart.setMinimumHeight(260)
        cl.addWidget(self.s_chart)
        lay.addWidget(chart_box)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        by_line, bl = section("Consumo por linha", "Parte de cada linha no total do período.")
        self.rank_lines = RankChart(T.SERIES_1, "Sem consumo registrado no período", 12)
        bl.addWidget(self.rank_lines)
        bl.addStretch(1)
        top_eq, tl = section("Maiores consumidores", "Os 8 equipamentos que mais gastaram.")
        self.rank_eq = RankChart(T.SERIES_1, "Sem consumo registrado no período", 8)
        tl.addWidget(self.rank_eq)
        tl.addStretch(1)
        temp_box, tb = section("Temperatura máxima por equipamento")
        self.temp_hint = label("", "Help", wrap=True)
        tb.addWidget(self.temp_hint)
        self.rank_temp = RankChart(T.SERIES_2, "Sem leituras de temperatura no período", 8)
        tb.addWidget(self.rank_temp)
        tb.addStretch(1)
        grid.addWidget(by_line, 0, 0)
        grid.addWidget(top_eq, 0, 1)
        grid.addWidget(temp_box, 1, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        lay.addStretch(1)
        return self._scroll(body)

    def _build_detail(self) -> QWidget:
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 8, 16)
        lay.setSpacing(12)
        chart_box, cl = section(None)
        head = QHBoxLayout()
        self.chart_title = label("", "SectionTitle")
        head.addWidget(self.chart_title)
        head.addStretch(1)
        self.metric_seg = Segmented([(v[0], k) for k, v in METRICS.items()], settings().value("consumption/metric", "energy"))
        self.metric_seg.changed.connect(self._metric_changed)
        head.addWidget(self.metric_seg)
        cl.addLayout(head)
        self.chart = ColumnChart()
        self.chart.setMinimumHeight(300)
        cl.addWidget(self.chart)
        self.note = label("", "Muted", wrap=True)
        cl.addWidget(self.note)
        lay.addWidget(chart_box)

        tbl_box, tl = section("Por equipamento", "Clique no título de uma coluna para ordenar.")
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["Equipamento", "Linha", "Energia (kWh)", "Participação",
                                              "Custo (R$)", "Horas ligado", "Pico (kW)", "Temp. máx (°C)"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSortingEnabled(True)
        hh = self.table.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c, w in ((1, 190), (2, 120), (3, 110), (4, 110), (5, 110), (6, 100), (7, 120)):
            self.table.setColumnWidth(c, w)
        self.table.setMinimumHeight(320)
        tl.addWidget(self.table)
        lay.addWidget(tbl_box)
        lay.addStretch(1)
        return self._scroll(body)

    # -- filtros ------------------------------------------------------------

    def _fill_filters(self) -> None:
        opts = [(ln.name, ln.id) for ln in self.ctx.topo.lines]
        if any(e.line_id is None for e in self.ctx.topo.equipment):
            opts.append(("Sem linha", -1))
        self.lines_sel.set_options(opts)
        self._fill_equipment()

    def _fill_equipment(self) -> None:
        cur = self.equipment.currentData()
        self.equipment.blockSignals(True)
        self.equipment.clear()
        self.equipment.addItem("Todos os equipamentos", "all")
        for e in self.ctx.topo.equipment:
            if self.lines_sel.accepts(e.line_id if e.line_id is not None else -1):
                self.equipment.addItem(e.name, e.id)
        self.equipment.setCurrentIndex(max(0, self.equipment.findData(cur)))
        self.equipment.blockSignals(False)

    def _lines_changed(self) -> None:
        self._fill_equipment()
        self._schedule()

    def _period_changed(self, *_args, schedule: bool = True) -> None:
        name = self.period.currentText()
        settings().setValue("consumption/period", name)
        if name in dict((n, 1) for _, n in QUICK_PERIODS):
            self.quick.set_value(name, emit=False)
        else:
            self.quick.clear()
        custom = name == "Personalizado"
        self.d_from.setVisible(custom)
        self.d_to.setVisible(custom)
        presets = period_presets()
        if name in presets:
            a, b, g = presets[name]
            for w in (self.gran, self.d_from, self.d_to):
                w.blockSignals(True)
            self.gran.setCurrentIndex(self.gran.findData(g))
            last = (b - timedelta(seconds=1)).date()
            self.d_from.setDate(QDate(a.year, a.month, a.day))
            self.d_to.setDate(QDate(last.year, last.month, last.day))
            for w in (self.gran, self.d_from, self.d_to):
                w.blockSignals(False)
        if schedule:
            self._schedule()

    def _metric_changed(self, value) -> None:
        settings().setValue("consumption/metric", value)
        self._redraw_detail()

    def _schedule(self, *_args) -> None:
        self._debounce.start()

    def _range(self) -> tuple[datetime, datetime]:
        name = self.period.currentText()
        presets = period_presets()
        if name in presets:
            a, b, _ = presets[name]
            return a, b
        qa, qb = self.d_from.date(), self.d_to.date()
        a = datetime(qa.year(), qa.month(), qa.day())
        b = datetime(qb.year(), qb.month(), qb.day()) + timedelta(days=1)
        return a, b

    def _scope(self) -> tuple[list[int] | None, str]:
        eq = self.equipment.currentData()
        if eq not in ("all", None):
            return [eq], self.equipment.currentText()
        sel = self.lines_sel.selected()
        if not sel:
            return None, "Todas as linhas"
        ids = [e.id for e in self.ctx.topo.equipment if (e.line_id if e.line_id is not None else -1) in sel]
        return ids, self.lines_sel.text()

    # -- consulta -------------------------------------------------------------

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if self._query is None:
            self._fill_filters()
            self.refresh()

    def refresh(self) -> None:
        self._debounce.stop()
        start, end = self._range()
        if end <= start:
            self.status.setText("A data final precisa ser depois da inicial.")
            return
        g = self.gran.currentData()
        note = ""
        n, cur = 0, truncate(start, g)
        while cur < end and n <= MAX_BUCKETS[g]:
            cur = step(cur, g)
            n += 1
        if n > MAX_BUCKETS[g]:
            order = list(GRANULARITIES)
            for alt in order[order.index(g) + 1:]:
                cnt, c2 = 0, truncate(start, alt)
                while c2 < end and cnt <= MAX_BUCKETS[alt]:
                    c2 = step(c2, alt)
                    cnt += 1
                if cnt <= MAX_BUCKETS[alt]:
                    self.gran.blockSignals(True)
                    self.gran.setCurrentIndex(self.gran.findData(alt))
                    self.gran.blockSignals(False)
                    g = alt
                    note = f"Período longo demais para agrupar por {GRAN_WORD[order[order.index(alt) - 1]]}: " \
                           f"agrupado por {GRAN_WORD[alt]}."
                    break
        if g == "minute":
            note = (note + " " if note else "") + ("Por minuto usa o histórico detalhado (gravado a cada "
                                                   f"{self.ctx.settings.store_interval_s} s).")
        ids, scope_text = self._scope()
        self._gen += 1
        gen = self._gen
        query = {"start": start, "end": end, "g": g, "scope": scope_text, "period": self.period.currentText(),
                 "note": note, "ids": ids}
        self.status.setText("Atualizando…")
        self.refresh_btn.setEnabled(False)
        reports = self.ctx.reports
        window = self.ctx.settings.store_interval_s

        def work():
            return (reports.timeseries(g, start, end, ids), reports.by_equipment(start, end, ids, g, window),
                    reports.summary(start, end, ids, g))

        def done(res):
            if gen != self._gen:
                return  # o filtro mudou enquanto carregava: este resultado é velho
            self.refresh_btn.setEnabled(True)
            self.status.setText("")
            self._series, self._totals, self._summary = res
            self._query = query
            self._redraw()

        def fail(exc):
            if gen != self._gen:
                return
            self.refresh_btn.setEnabled(True)
            self.status.setText("")
            info(self, "Não foi possível consultar", error_text(exc), True)

        run_bg(work, on_ok=done, on_err=fail)

    # -- desenho --------------------------------------------------------------

    def _redraw(self) -> None:
        q = self._query
        if q is None:
            return
        self.scope_line.setText(f"{q['scope']}  ·  {q['period']} ({_range_text(q['start'], q['end'])})  ·  "
                                f"por {GRAN_WORD[q['g']]}")
        self._redraw_summary()
        self._redraw_detail()

    def _redraw_summary(self) -> None:
        q, sm = self._query, self._summary
        if q is None or sm is None:
            return
        tariff = self.ctx.settings.tariff_kwh
        g = q["g"]
        names = {e.id: e for e in self.ctx.topo.equipment}

        def eq_name(i):
            e = names.get(i)
            return e.name if e else f"Removido (#{i})"

        # Consumo + comparação com o mesmo trecho do período anterior
        delta = sm.delta_pct
        if delta is None:
            sub, tone = "sem dados do período anterior para comparar", ""
        else:
            arrow = "▲" if delta > 0.5 else ("▼" if delta < -0.5 else "=")
            if delta > 300:  # "2.111%" não diz nada; "22×" diz
                sub = f"{arrow} {num(sm.energy_kwh / sm.prev_energy_kwh, 0)}× o período anterior"
            else:
                sub = f"{arrow} {num(abs(delta), 0)}% vs. período anterior"
            tone = "up" if delta > 0.5 else ("down" if delta < -0.5 else "")
        val, unit = (num(sm.energy_kwh / 1000, 2), "MWh") if sm.energy_kwh >= 10000 else \
            (num(sm.energy_kwh, 1 if sm.energy_kwh >= 100 else 2), "kWh")
        hours = sm.elapsed_h
        prev_txt = f"anterior: {num(sm.prev_energy_kwh, 1)} kWh ({_range_text(sm.prev_start, sm.prev_end)})"             if delta is not None else ""
        self.k_energy.set(val, unit, sub, tone, sub2=prev_txt)
        if hours > 26:
            avg = f"média de R$ {num(sm.energy_kwh * tariff / (hours / 24), 2)} por dia"
        elif hours > 0:
            avg = f"média de R$ {num(sm.energy_kwh * tariff / hours, 2)} por hora"
        else:
            avg = ""
        self.k_cost.set(f"R$ {num(sm.energy_kwh * tariff, 2)}", "", avg,
                        sub2=f"tarifa R$ {num(tariff, 2)}/kWh (Configurações)")
        if sm.peak:
            eq_id, when, w = sm.peak
            self.k_peak.set(num(w / 1000, 2), "kW", eq_name(eq_id), sub2=_when(when, g))
        else:
            self.k_peak.set("—", "", "sem leituras no período")
        if sm.temp:
            eq_id, when, t = sm.temp
            e = names.get(eq_id)
            limit = (e.alarm_temp_c if e and e.alarm_temp_c else self.ctx.settings.default_alarm_temp_c) or 0
            over = bool(limit) and t >= limit
            self.k_temp.set(num(t, 1), "°C", eq_name(eq_id),
                            "up" if over else "", sub2=_when(when, g) + (f" · acima do limite de {num(limit, 0)} °C"
                                                                         if over else ""))
        else:
            self.k_temp.set("—", "", "sem leituras no período")

        # Gráfico: consumo por período
        series = self._series
        labels = [bucket_label(b.start, g) for b in series]
        tips = [b.start.strftime("%d/%m/%Y %H:%M" if g in ("minute", "hour") else "%d/%m/%Y") for b in series]
        vals = [b.energy_kwh if b.has_data else None for b in series]
        self.s_chart.set_data(labels, vals, "kWh", tips, T.SERIES_1, 2)
        self.s_chart_title.setText(f"Consumo por {GRAN_WORD[g]}")
        best = max(((b.energy_kwh, b.start) for b in series if b.has_data), default=None)
        self.s_chart_hint.setText(f"maior: {num(best[0], 1)} kWh em {tips[[b.start for b in series].index(best[1])]}"
                                  if best and best[0] > 0 else "")

        # Por linha
        total = sum(t.energy_kwh for t in self._totals) or 0.0
        per_line: dict = {}
        for t in self._totals:
            e = names.get(t.equipment_id)
            key = self.ctx.topo.line_name(e.line_id) if e else "Removidos"
            per_line[key] = per_line.get(key, 0.0) + t.energy_kwh
        rows = sorted(per_line.items(), key=lambda x: x[1], reverse=True)
        self.rank_lines.set_rows([(n, v, f"{num(v, 1)} kWh · {num(v / total * 100, 0) if total else '0'}%")
                                  for n, v in rows])
        self.rank_eq.set_rows([(eq_name(t.equipment_id), t.energy_kwh, f"{num(t.energy_kwh, 1)} kWh")
                               for t in self._totals if t.energy_kwh > 0])
        temps = sorted((t for t in self._totals if t.temp_max_c is not None), key=lambda t: t.temp_max_c, reverse=True)
        limit = self.ctx.settings.default_alarm_temp_c or None
        self.rank_temp.set_rows([(eq_name(t.equipment_id), t.temp_max_c, f"{num(t.temp_max_c, 1)} °C")
                                 for t in temps], marker=limit)
        if True:
            self.temp_hint.setText("Os 8 mais quentes no período." + (
                f" Linha tracejada = limite de alarme padrão ({num(limit, 0)} °C)." if limit else ""))

    def _redraw_detail(self) -> None:
        q = self._query
        if q is None:
            return
        g = q["g"]
        tariff = self.ctx.settings.tariff_kwh
        metric = self.metric_seg.value()
        title, unit = METRICS[metric]
        vals = []
        for b in self._series:
            if metric == "energy":
                vals.append(b.energy_kwh if b.has_data else None)
            elif metric == "cost":
                vals.append(b.energy_kwh * tariff if b.has_data else None)
            elif metric == "power":
                vals.append(b.power_avg_w / 1000 if b.power_avg_w is not None else None)
            elif metric == "temp_max":
                vals.append(b.temp_max_c)
            else:
                vals.append(b.temp_avg_c)
        labels = [bucket_label(b.start, g) for b in self._series]
        tips = [b.start.strftime("%d/%m/%Y %H:%M" if g in ("minute", "hour") else "%d/%m/%Y") for b in self._series]
        color = T.SERIES_2 if metric.startswith("temp") else T.SERIES_1
        self.chart.set_data(labels, vals, unit, tips, color, 2 if metric in ("energy", "cost", "power") else 1)
        self.chart_title.setText(f"{title} por {GRAN_WORD[g]}")
        self.note.setText(q["note"])
        self.note.setVisible(bool(q["note"]))

        names = {e.id: e for e in self.ctx.topo.equipment}
        total = sum(t.energy_kwh for t in self._totals) or 0.0
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        for t in self._totals:
            e = names.get(t.equipment_id)
            r = self.table.rowCount()
            self.table.insertRow(r)
            share = t.energy_kwh / total * 100 if total else 0.0
            cells = [
                (e.name if e else f"Removido (#{t.equipment_id})", None),
                (self.ctx.topo.line_name(e.line_id) if e else "—", None),
                (num(t.energy_kwh, 2), t.energy_kwh),
                (f"{num(share, 1)}%", share),
                (num(t.energy_kwh * tariff, 2), t.energy_kwh * tariff),
                (num(t.on_hours, 1), t.on_hours),
                (num(t.power_max_w / 1000, 2) if t.power_max_w is not None else "—", t.power_max_w or 0),
                (num(t.temp_max_c, 1) if t.temp_max_c is not None else "—", t.temp_max_c or 0),
            ]
            for c, (text, sort) in enumerate(cells):
                it = NumItem(text) if sort is not None else QTableWidgetItem(text)
                if sort is not None:
                    it.setData(Qt.ItemDataRole.UserRole, sort)
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, c, it)
        self.table.setSortingEnabled(True)
        if not getattr(self, "_sorted_once", False):
            self.table.sortByColumn(2, Qt.SortOrder.DescendingOrder)  # quem mais gastou primeiro
            self._sorted_once = True

    # -- exportação -------------------------------------------------------------

    def _ask_file(self, name: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(self, "Salvar CSV", name, "CSV (*.csv)")
        return path or None

    def _export_series(self) -> None:
        if not self._series:
            info(self, "Nada para exportar", "Ainda não há dados carregados.")
            return
        path = self._ask_file(f"consumo_{datetime.now():%Y%m%d_%H%M}.csv")
        if not path:
            return
        tariff = self.ctx.settings.tariff_kwh
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f, delimiter=";")
                w.writerow(["inicio", "energia_kwh", "custo_rs", "potencia_media_kw", "potencia_max_kw",
                            "temp_media_c", "temp_max_c"])
                for b in self._series:
                    w.writerow([b.start.strftime("%Y-%m-%d %H:%M"), _c(b.energy_kwh), _c(b.energy_kwh * tariff),
                                _c(b.power_avg_w / 1000 if b.power_avg_w is not None else None),
                                _c(b.power_max_w / 1000 if b.power_max_w is not None else None),
                                _c(b.temp_avg_c), _c(b.temp_max_c)])
        except OSError as exc:
            info(self, "Não foi possível salvar", str(exc), True)
            return
        self.ctx.notify.emit(f"Arquivo salvo: {path}", "success")

    def _export_table(self) -> None:
        if self.table.rowCount() == 0:
            info(self, "Nada para exportar", "Ainda não há dados carregados.")
            return
        path = self._ask_file(f"consumo_por_equipamento_{datetime.now():%Y%m%d_%H%M}.csv")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f, delimiter=";")
                w.writerow([self.table.horizontalHeaderItem(c).text() for c in range(self.table.columnCount())])
                for r in range(self.table.rowCount()):
                    w.writerow([self.table.item(r, c).text() if self.table.item(r, c) else ""
                                for c in range(self.table.columnCount())])
        except OSError as exc:
            info(self, "Não foi possível salvar", str(exc), True)
            return
        self.ctx.notify.emit(f"Arquivo salvo: {path}", "success")


def _c(v) -> str:
    """Número no formato do Excel em português (vírgula decimal)."""
    return "" if v is None else f"{v:.4f}".replace(".", ",")
