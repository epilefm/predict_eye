"""Eventos: falhas de comunicação, alarmes, comandos (quem ligou/desligou) e agendamentos."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import theme as T
from ..context import AppContext
from ..tasks import error_text, run_bg
from ..widgets import Field, button, info, label

LEVELS = {"info": "Informação", "warning": "Atenção", "alarm": "Alarme", "error": "Erro"}
KINDS = {"offline": "Comunicação", "online": "Comunicação", "alarm": "Alarme", "command": "Comando",
         "schedule": "Agendamento", "system": "Sistema"}
LEVEL_COLORS = {"warning": T.WARNING, "alarm": T.DANGER, "error": T.DANGER}


class EventsPage(QWidget):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 16, 24, 16)
        root.setSpacing(10)
        bar = QHBoxLayout()
        self.level = QComboBox()
        self.level.addItem("Todos os níveis", None)
        self.level.addItem("Só alarmes e erros", ["alarm", "error"])
        self.level.addItem("Atenção ou pior", ["warning", "alarm", "error"])
        self.kind = QComboBox()
        self.kind.addItem("Todos os tipos", None)
        self.kind.addItem("Comunicação", ["offline", "online"])
        self.kind.addItem("Alarmes", ["alarm"])
        self.kind.addItem("Comandos (quem ligou/desligou)", ["command"])
        self.kind.addItem("Agendamentos", ["schedule"])
        self.kind.addItem("Sistema", ["system"])
        self.d_from = QDateEdit()
        self.d_to = QDateEdit()
        today = QDate.currentDate()
        self.d_from.setDate(today.addDays(-7))
        self.d_to.setDate(today)
        for de in (self.d_from, self.d_to):
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd/MM/yyyy")
        self.search_text = QLineEdit()
        self.search_text.setPlaceholderText("Contém o texto…")
        self.search_text.returnPressed.connect(self.refresh)
        bar.addWidget(Field("Nível", self.level))
        bar.addWidget(Field("Tipo", self.kind))
        bar.addWidget(Field("De", self.d_from))
        bar.addWidget(Field("Até", self.d_to))
        bar.addWidget(Field("Busca", self.search_text), 1)
        bar.addWidget(button("Filtrar", "primary", self.refresh), 0, Qt.AlignmentFlag.AlignBottom)
        bar.addWidget(button("Exportar CSV", None, self._export), 0, Qt.AlignmentFlag.AlignBottom)
        root.addLayout(bar)
        self.count = label("", "Muted")
        root.addWidget(self.count)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Quando", "Nível", "Tipo", "Equipamento / master", "Mensagem"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setWordWrap(True)
        hdr = self.table.horizontalHeader()
        for c in range(4):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)
        for w in (self.level, self.kind):
            w.currentIndexChanged.connect(self.refresh)
        self._auto = QTimer(self)
        self._auto.timeout.connect(self._auto_refresh)
        self._auto.start(15000)

    def _auto_refresh(self) -> None:
        if self.isVisible() and self.d_to.date() >= QDate.currentDate():
            self.refresh()

    def refresh(self) -> None:
        qa, qb = self.d_from.date(), self.d_to.date()
        start = datetime(qa.year(), qa.month(), qa.day())
        end = datetime(qb.year(), qb.month(), qb.day()) + timedelta(days=1)
        levels, kinds, text = self.level.currentData(), self.kind.currentData(), self.search_text.text().strip()

        def done(rows):
            self._fill(rows)

        run_bg(self.ctx.repo.list_events, start, end, levels, kinds, None, text, 2000, on_ok=done,
               on_err=lambda e: self.count.setText("✖ " + error_text(e)))

    def _fill(self, rows: list[dict]) -> None:
        names = {e.id: e.name for e in self.ctx.topo.equipment}
        mnames = {m.id: m.name for m in self.ctx.topo.masters}
        self.table.setRowCount(len(rows))
        for r, ev in enumerate(rows):
            who = names.get(ev["equipment_id"]) or mnames.get(ev["master_id"]) or ""
            cells = [ev["ts"].strftime("%d/%m/%Y %H:%M:%S") if ev["ts"] else "", LEVELS.get(ev["level"], ev["level"]),
                     KINDS.get(ev["kind"], ev["kind"]), who, ev["message"]]
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if c == 1 and ev["level"] in LEVEL_COLORS:
                    it.setForeground(QBrush(QColor(LEVEL_COLORS[ev["level"]])))
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                self.table.setItem(r, c, it)
        self.table.resizeRowsToContents()
        self.count.setText(f"{len(rows)} evento(s)" + (" — mostrando os 2000 mais recentes" if len(rows) >= 2000 else ""))

    def _export(self) -> None:
        if self.table.rowCount() == 0:
            info(self, "Nada para exportar", "Nenhum evento na lista.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Salvar CSV", f"eventos_{datetime.now():%Y%m%d_%H%M}.csv",
                                              "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f, delimiter=";")
                w.writerow(["quando", "nivel", "tipo", "equipamento", "mensagem"])
                for r in range(self.table.rowCount()):
                    w.writerow([self.table.item(r, c).text() for c in range(5)])
        except OSError as exc:
            info(self, "Não foi possível salvar", str(exc), True)
            return
        self.ctx.notify.emit(f"Arquivo salvo: {path}", "success")
