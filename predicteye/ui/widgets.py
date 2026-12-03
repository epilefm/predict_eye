"""Componentes visuais reutilizáveis."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from . import theme as T

# ---------------------------------------------------------------------------
# Formatação pt-BR
# ---------------------------------------------------------------------------


def num(value: float | None, decimals: int = 1, dash: str = "—") -> str:
    if value is None or (isinstance(value, float) and (math.isnan(value) or math.isinf(value))):
        return dash
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "X").replace(".", ",").replace("X", ".")


def power_parts(watts: float | None) -> tuple[str, str]:
    if watts is None:
        return "—", "kW"
    if abs(watts) < 1000:
        return num(watts, 0), "W"
    return num(watts / 1000.0, 2 if abs(watts) < 10000 else 1), "kW"


def energy_text(kwh: float | None) -> str:
    if kwh is None:
        return "—"
    if abs(kwh) >= 10000:
        return f"{num(kwh / 1000, 2)} MWh"
    return f"{num(kwh, 1 if kwh >= 100 else 2)} kWh"


def money(value: float | None) -> str:
    return "—" if value is None else f"R$ {num(value, 2)}"


def ago(ts: datetime | None) -> str:
    if ts is None:
        return "nunca"
    s = int((datetime.now() - ts).total_seconds())
    if s < 5:
        return "agora"
    if s < 60:
        return f"há {s} s"
    if s < 3600:
        return f"há {s // 60} min"
    if s < 86400:
        return f"há {s // 3600} h"
    return ts.strftime("%d/%m %H:%M")


def repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


def set_prop(w: QWidget, name: str, value) -> None:
    if w.property(name) != value:
        w.setProperty(name, value)
        repolish(w)


# ---------------------------------------------------------------------------
# Peças simples
# ---------------------------------------------------------------------------


class Pill(QLabel):
    """Selo do cabeçalho: ponto colorido + texto."""

    DOT = {"success": T.SUCCESS, "danger": T.DANGER, "warning": T.WARNING, "info": T.INFO, "neutral": T.INK_4}

    def __init__(self, text: str = "", tone: str = "neutral"):
        super().__init__()
        self.setObjectName("Pill")
        self.setProperty("tone", tone)
        self.setTextFormat(Qt.TextFormat.RichText)
        self._render(text, tone)

    def _render(self, text: str, tone: str) -> None:
        from html import escape

        self.setText(f'<span style="color:{self.DOT.get(tone, T.INK_4)}">●</span>&nbsp;{escape(text)}')
        self.plain = text

    def set(self, text: str, tone: str, tip: str = "") -> None:
        self._render(text, tone)
        self.setToolTip(tip)
        set_prop(self, "tone", tone)


class StateChip(QLabel):
    def __init__(self, text: str = "", state: str = "unknown"):
        super().__init__(text)
        self.setObjectName("StateChip")
        self.setProperty("state", state)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set(self, text: str, state: str) -> None:
        self.setText(text)
        set_prop(self, "state", state)


class Banner(QFrame):
    def __init__(self, text: str = "", tone: str = "warning", action: str | None = None,
                 on_action: Callable[[], None] | None = None):
        super().__init__()
        self.setObjectName("Banner")
        self.setProperty("tone", tone)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 8, 8)
        self.label = QLabel(text)
        self.label.setObjectName("BannerText")
        self.label.setWordWrap(True)
        lay.addWidget(self.label, 1)
        self.button = QPushButton(action or "")
        self.button.setVisible(bool(action))
        if on_action:
            self.button.clicked.connect(on_action)
        lay.addWidget(self.button)

    def set(self, text: str, tone: str | None = None, action: str | None = None) -> None:
        self.label.setText(text)
        if tone:
            set_prop(self, "tone", tone)
        if action is not None:
            self.button.setText(action)
            self.button.setVisible(bool(action))


def label(text: str = "", name: str | None = None, wrap: bool = False) -> QLabel:
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    return lb


def button(text: str, kind: str | None = None, on_click: Callable | None = None, tip: str = "",
           icon_name: str | None = None) -> QPushButton:
    b = QPushButton(text)
    if kind:
        b.setProperty("kind", kind)
    if on_click:
        b.clicked.connect(on_click)
    if tip:
        b.setToolTip(tip)
    if icon_name:
        from .icons import icon

        color = {"primary": "#FFFFFF", "danger": T.DANGER_INK, "on": T.SUCCESS_INK}.get(kind or "", T.INK_2)
        b.setIcon(icon(icon_name, color, 15))
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


def section(title: str | None = None, hint: str | None = None, name: str = "Section") -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName(name)
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(16, 14, 16, 16)
    lay.setSpacing(10)
    if title:
        lay.addWidget(label(title, "SectionTitle"))
    if hint:
        lay.addWidget(label(hint, "Help", wrap=True))
    return frame, lay


class Field(QWidget):
    """Rótulo + campo + explicação + mensagem de erro (formulários didáticos)."""

    def __init__(self, title: str, widget: QWidget, help_text: str = "", example: str = ""):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(label(title, "FieldLabel"))
        if example:
            head.addWidget(label(f"ex.: {example}", "Muted"))
        head.addStretch(1)
        lay.addLayout(head)
        lay.addWidget(widget)
        self.widget = widget
        self.help = label(help_text, "Help", wrap=True)
        self.help.setVisible(bool(help_text))
        lay.addWidget(self.help)
        self.error = label("", "Error", wrap=True)
        self.error.hide()
        lay.addWidget(self.error)

    def set_error(self, text: str = "") -> None:
        self.error.setText(text)
        self.error.setVisible(bool(text))
        set_prop(self.widget, "invalid", bool(text))


def confirm(parent: QWidget, title: str, text: str, ok_text: str = "Confirmar", danger: bool = False) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Warning if danger else QMessageBox.Icon.Question)
    box.setText(text)
    ok = box.addButton(ok_text, QMessageBox.ButtonRole.AcceptRole)
    cancel = box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
    ok.setProperty("kind", "primary")
    box.setDefaultButton(cancel)
    box.exec()
    return box.clickedButton() is ok


def info(parent: QWidget, title: str, text: str, error: bool = False) -> None:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Critical if error else QMessageBox.Icon.Information)
    box.setText(text)
    box.exec()


class Toast(QFrame):
    """Aviso curto no canto inferior direito (estilo "sonner" do shadcn)."""

    TONES = {"success": T.SUCCESS, "danger": T.DANGER, "warning": T.WARNING, "info": T.INFO}

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("Toast")
        self.setMaximumWidth(440)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 11, 14, 11)
        lay.setSpacing(10)
        self.bar = QFrame()
        self.bar.setObjectName("ToastBar")
        self.bar.setFixedWidth(4)
        lay.addWidget(self.bar)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setMaximumWidth(400)
        lay.addWidget(self.label, 1)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, tone: str = "info", ms: int = 5000) -> None:
        self.bar.setStyleSheet(f"background:{self.TONES.get(tone, T.INK)}; border-radius:2px;")
        self.label.setText(text)
        self.adjustSize()
        p = self.parentWidget()
        if p:
            self.move(p.width() - self.width() - 24, p.height() - self.height() - 24)
        self.raise_()
        self.show()
        self._timer.start(ms)

    def text(self) -> str:  # compatível com quem lia o texto do aviso
        return self.label.text()


# ---------------------------------------------------------------------------
# Cartão de equipamento
# ---------------------------------------------------------------------------

STATE_TEXT = {
    "on": "Ligado", "off": "Desligado", "offline": "Sem comunicação", "error": "Erro de leitura",
    "unknown": "Aguardando", "disabled": "Desativado", "online": "Comunicando", "alarm": "Alarme",
}
ALARM_TEXT = {"temp": "Temperatura alta", "current": "Corrente alta"}


def visual_state(live: dict) -> str:
    state = live.get("state", "unknown")
    if live.get("alarms") and state in ("on", "off", "online"):
        return "alarm"
    if live.get("relay_mismatch") and state == "on":
        return "mismatch"   # relé lido como desligado, mas consumindo: o mapa do relé não confere
    return state


def state_text(live: dict) -> str:
    v = visual_state(live)
    if v == "alarm":
        return " · ".join(ALARM_TEXT.get(a, a) for a in live.get("alarms", []))
    if v == "mismatch":
        return "Ligado · relé não confere"
    if v == "on" and live.get("relay_on") and live.get("consuming") is False:
        return "Ligado · sem consumo"
    return STATE_TEXT.get(v, v)


def is_on(live: dict) -> bool:
    """Ligado como mostrado na tela (relé + consumo). É o que decide o botão Ligar/Desligar."""
    return live.get("state") == "on"


def live_meta(live: dict) -> str:
    parts = []
    if live.get("current_a") is not None:
        parts.append(f"{num(live['current_a'], 1)} A")
    if live.get("voltage_v") is not None:
        parts.append(f"{num(live['voltage_v'], 0)} V")
    if live.get("temp_c") is not None:
        parts.append(f"{num(live['temp_c'], 1)} °C")
    return "  ·  ".join(parts)


class EquipmentTile(QFrame):
    clicked = Signal(int)
    toggle = Signal(int, str)

    WIDTH, HEIGHT = 240, 152

    def __init__(self, eq_id: int):
        super().__init__()
        self.eq_id = eq_id
        self.setObjectName("Tile")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.WIDTH, self.HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 12, 12)
        lay.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.name = label("", "TileName")
        self.name.setMinimumWidth(10)
        self.slave = label("", "TileSlave")
        top.addWidget(self.name, 1)
        top.addWidget(self.slave)
        lay.addLayout(top)
        self.chip = StateChip()
        lay.addWidget(self.chip)
        lay.addSpacing(2)
        val = QHBoxLayout()
        val.setSpacing(4)
        self.value = label("—", "TileValue")
        self.unit = label("kW", "TileUnit")
        val.addWidget(self.value)
        val.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        val.addStretch(1)
        lay.addLayout(val)
        self.meta = label("", "TileMeta")
        lay.addWidget(self.meta)
        lay.addStretch(1)
        self.action = QPushButton("")
        self.action.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action.clicked.connect(self._on_action)
        self.action.setFixedHeight(30)
        lay.addWidget(self.action)
        self._next_action = "off"
        self._icon_kind = ""
        self._accent = ""

    def set_data(self, name: str, slave_text: str, live: dict | None, controllable: bool, busy: bool,
                 selected: bool, commands_enabled: bool) -> None:
        live = live or {}
        state = live.get("state", "unknown")
        visual = visual_state(live)
        fm = self.name.fontMetrics()
        self.name.setText(fm.elidedText(name, Qt.TextElideMode.ElideRight, self.WIDTH - 70))
        self.name.setToolTip(name)
        self.slave.setText(slave_text)
        self.chip.set(state_text(live), visual)
        v, u = power_parts(live.get("power_w"))
        self.value.setText(v)
        self.unit.setText(u)
        if state == "offline":
            self.meta.setText(f"Última leitura: {ago(live.get('last_ok_at'))}")
        elif state == "error":
            self.meta.setText("Responde, mas o mapa não confere")
        else:
            self.meta.setText(live_meta(live) or " ")
        self.setToolTip(live.get("error") or "")
        on = is_on(live)
        self._next_action = "off" if on else "on"
        can = controllable and commands_enabled and state in ("on", "off", "online") and not busy
        if busy:
            self.action.setText("Enviando…")
        elif not controllable:
            self.action.setText("Somente monitoramento")
        else:
            self.action.setText("Desligar" if on else "Ligar")
        kind = "off" if on else "on"
        if controllable and kind != self._icon_kind:
            from .icons import icon

            self._icon_kind = kind
            self.action.setIcon(icon("power", T.INK_2 if on else T.SUCCESS_INK, 14))
        elif not controllable:
            self.action.setIcon(QIcon())
            self._icon_kind = ""
        self.action.setEnabled(can)
        set_prop(self.action, "kind", kind)
        set_prop(self, "state", visual)
        set_prop(self, "selected", "true" if selected else "false")
        if visual != self._accent:
            self._accent = visual
            self.update()

    def paintEvent(self, e) -> None:
        """Faixa colorida à esquerda: o estado se lê de longe (verde ligado, cinza desligado…)."""
        super().paintEvent(e)
        color = T.STATE_COLORS.get(self._accent)
        if not color:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
        p.setClipPath(path)
        p.fillRect(QRectF(0, 0, 5, self.height()), QColor(color))
        p.end()

    def _on_action(self) -> None:
        self.toggle.emit(self.eq_id, self._next_action)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.eq_id)
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self.eq_id)
            return
        super().keyPressEvent(e)


class FlowGrid(QWidget):
    """Grade que redistribui os cartões conforme a largura disponível."""

    def __init__(self, item_width: int = 240, spacing: int = 12):
        super().__init__()
        self.item_width = item_width
        self.spacing = spacing
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(spacing)
        self.grid.setVerticalSpacing(spacing)
        self.items: list[QWidget] = []
        self._cols = 0
        # A largura vem do pai (não do mínimo das colunas atuais): assim a grade
        # encolhe quando o painel de detalhes abre, em vez de criar rolagem lateral.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_items(self, items: list[QWidget]) -> None:
        for w in self.items:
            self.grid.removeWidget(w)
            if w not in items:
                w.setParent(None)
        self.items = list(items)
        self._cols = 0
        self._relayout()

    def _relayout(self) -> None:
        width = max(self.width(), self.item_width)
        cols = max(1, (width + self.spacing) // (self.item_width + self.spacing))
        if cols == self._cols:
            return
        self._cols = cols
        for w in self.items:
            self.grid.removeWidget(w)
        for i, w in enumerate(self.items):
            self.grid.addWidget(w, i // cols, i % cols, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.grid.setColumnStretch(cols, 1)
        for c in range(cols):
            self.grid.setColumnStretch(c, 0)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._relayout()


# ---------------------------------------------------------------------------
# Gráficos (desenhados à mão: leves, nítidos, sem dependências)
# ---------------------------------------------------------------------------


def nice_ticks(vmax: float, n: int = 4) -> list[float]:
    if vmax <= 0:
        return [0, 1]
    raw = vmax / n
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        if step >= raw:
            break
    top = math.ceil(vmax / step) * step
    return [i * step for i in range(int(round(top / step)) + 1)]


class Sparkline(QWidget):
    def __init__(self, color: str = T.SERIES_1, height: int = 46):
        super().__init__()
        self.color = color
        self.values: list[float | None] = []
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_values(self, values: list[float | None]) -> None:
        self.values = values[-180:]
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 4, -6, -4)
        p.setPen(QPen(T.qcolor(T.GRID), 1))
        p.drawLine(r.bottomLeft(), r.bottomRight())
        pts = [(i, v) for i, v in enumerate(self.values) if v is not None]
        if len(pts) < 2:
            p.setPen(T.qcolor(T.INK_3))
            p.setFont(T.font("body", 11))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, "coletando…")
            return
        lo = min(v for _, v in pts)
        hi = max(v for _, v in pts)
        if hi - lo < 1e-9:
            hi = lo + 1
        n = max(1, len(self.values) - 1)
        path = QPainterPath()
        area = QPainterPath()
        first = True
        for i, v in pts:
            x = r.left() + r.width() * i / n
            y = r.bottom() - (v - lo) / (hi - lo) * r.height()
            if first:
                path.moveTo(x, y)
                area.moveTo(x, r.bottom())
                area.lineTo(x, y)
                first = False
            else:
                path.lineTo(x, y)
                area.lineTo(x, y)
        area.lineTo(path.currentPosition().x(), r.bottom())
        area.closeSubpath()
        p.fillPath(area, T.qcolor(self.color, 26))
        pen = QPen(T.qcolor(self.color), 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPath(path)
        end = path.currentPosition()
        p.setBrush(T.qcolor(self.color))
        p.setPen(QPen(QColor("#FFFFFF"), 2))
        p.drawEllipse(end, 4, 4)


class ColumnChart(QWidget):
    """Colunas por período: uma série, grade discreta, dica ao passar o mouse."""

    def __init__(self):
        super().__init__()
        self.labels: list[str] = []
        self.tips: list[str] = []
        self.values: list[float | None] = []
        self.unit = ""
        self.color = T.SERIES_1
        self.decimals = 1
        self._hover = -1
        self._bars: list[QRectF] = []
        self.setMouseTracking(True)
        self.setMinimumHeight(240)
        self.empty_text = "Sem dados no período"

    def set_data(self, labels: list[str], values: list[float | None], unit: str, tips: list[str] | None = None,
                 color: str = T.SERIES_1, decimals: int = 1) -> None:
        self.labels, self.values, self.unit = labels, values, unit
        self.tips = tips or labels
        self.color = color
        self.decimals = decimals
        self._hover = -1
        self.update()

    def _fmt_tick(self, t: float, top: float) -> str:
        return num(t, 0 if top >= 10 else (1 if top >= 1 else 2))

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(T.font("body", 11))
        fm = p.fontMetrics()
        vals = [v for v in self.values if v is not None]
        vmax = max(vals) if vals else 0
        ticks = nice_ticks(vmax if vmax > 0 else 1)
        top = ticks[-1] or 1
        left_w = max(fm.horizontalAdvance(self._fmt_tick(t, top)) for t in ticks) + 10
        plot = QRectF(left_w + 6, 26, self.width() - left_w - 16, self.height() - 52)
        p.setPen(T.qcolor(T.INK_3))
        p.drawText(QRectF(0, 0, 200, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.unit)
        for t in ticks:
            y = plot.bottom() - t / top * plot.height()
            pen = QPen(T.qcolor(T.AXIS if t == 0 else T.GRID), 1)
            if t:
                pen.setStyle(Qt.PenStyle.DashLine)
                pen.setDashPattern([3, 4])
            p.setPen(pen)
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(T.qcolor(T.INK_3))
            p.drawText(QRectF(0, y - 8, left_w, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       self._fmt_tick(t, top))
        n = len(self.values)
        self._bars = []
        if n == 0 or not vals:
            p.setPen(T.qcolor(T.INK_3))
            p.setFont(T.font("body", 13))
            p.drawText(plot, Qt.AlignmentFlag.AlignCenter, self.empty_text)
            return
        slot = plot.width() / n
        bw = max(2.0, min(28.0, slot - 2.0 if slot < 6 else slot * 0.62))
        label_every = max(1, int(math.ceil((max(fm.horizontalAdvance(x) for x in self.labels) + 12) / slot)))
        for i, v in enumerate(self.values):
            cx = plot.left() + slot * (i + 0.5)
            hit = QRectF(plot.left() + slot * i, plot.top(), slot, plot.height())
            self._bars.append(hit)
            if i == self._hover:
                p.fillRect(hit, T.qcolor(T.MUTED))
            if v is not None and v > 0:
                h = max(1.5, v / top * plot.height())
                rect = QRectF(cx - bw / 2, plot.bottom() - h, bw, h)
                path = QPainterPath()
                rad = min(4.0, bw / 2, h)
                path.moveTo(rect.left(), rect.bottom())
                path.lineTo(rect.left(), rect.top() + rad)
                path.quadTo(rect.left(), rect.top(), rect.left() + rad, rect.top())
                path.lineTo(rect.right() - rad, rect.top())
                path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + rad)
                path.lineTo(rect.right(), rect.bottom())
                path.closeSubpath()
                alpha = 255 if (self._hover in (-1, i)) else 110
                p.fillPath(path, T.qcolor(self.color, alpha))
            if i % label_every == 0:
                p.setPen(T.qcolor(T.INK_3))
                p.drawText(QRectF(cx - slot * label_every / 2, plot.bottom() + 6, slot * label_every, 16),
                           Qt.AlignmentFlag.AlignHCenter, self.labels[i])

    def mouseMoveEvent(self, e) -> None:
        idx = -1
        for i, r in enumerate(self._bars):
            if r.contains(e.position()):
                idx = i
                break
        if idx != self._hover:
            self._hover = idx
            self.update()
        if idx >= 0:
            v = self.values[idx]
            text = f"{self.tips[idx]}\n{num(v, self.decimals) if v is not None else 'sem dados'} {self.unit}"
            QToolTip.showText(e.globalPosition().toPoint(), text, self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, _e) -> None:
        self._hover = -1
        self.update()


class RankChart(QWidget):
    """Barras horizontais com trilho: nome à esquerda, valor à direita."""

    ROW = 30

    def __init__(self, color: str = T.SERIES_1, empty_text: str = "Sem consumo registrado no período",
                 max_rows: int = 15):
        super().__init__()
        self.rows: list[tuple[str, float, str]] = []
        self.color = color
        self.empty_text = empty_text
        self.max_rows = max_rows
        self.marker: float | None = None  # ex.: limite de alarme
        self.setMinimumHeight(120)
        self.setMouseTracking(True)

    def set_rows(self, rows: list[tuple[str, float, str]], marker: float | None = None) -> None:
        self.rows = rows[: self.max_rows]
        self.marker = marker
        h = max(90, self.ROW * len(self.rows) + 8)
        self.setMinimumHeight(h)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(400, max(90, self.ROW * len(self.rows) + 8))

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setFont(T.font("body", 12))
        fm = p.fontMetrics()
        if not self.rows:
            p.setPen(T.qcolor(T.INK_3))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.empty_text)
            return
        name_w = min(int(self.width() * 0.38), max(fm.horizontalAdvance(r[0]) for r in self.rows) + 14)
        val_w = max(fm.horizontalAdvance(r[2]) for r in self.rows) + 14
        maxv = max([r[1] for r in self.rows] + ([self.marker] if self.marker else [])) or 1
        bar_area = max(20, self.width() - name_w - val_w - 4)
        for i, (name, v, text) in enumerate(self.rows):
            y = 4 + i * self.ROW
            p.setPen(T.qcolor(T.INK))
            p.drawText(QRectF(0, y, name_w - 12, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(name, Qt.TextElideMode.ElideRight, name_w - 14))
            track = QRectF(name_w, y + 6, bar_area, 10)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.qcolor(T.MUTED))
            p.drawRoundedRect(track, 5, 5)
            w = max(4.0, v / maxv * bar_area) if v > 0 else 0
            if w:
                p.setBrush(T.qcolor(self.color))
                p.drawRoundedRect(QRectF(name_w, y + 6, w, 10), 5, 5)
            p.setPen(T.qcolor(T.INK_2))
            p.drawText(QRectF(name_w + bar_area + 4, y, val_w, 22),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
        if self.marker:
            x = name_w + self.marker / maxv * bar_area
            pen = QPen(T.qcolor(T.DANGER), 1.5)
            pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(x, 2), QPointF(x, 4 + len(self.rows) * self.ROW - 6))


class WeekTimeline(QWidget):
    """Semana (seg→dom × 0–24 h) com faixas de "desligado" e marcadores de ação."""

    DAYS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]

    def __init__(self):
        super().__init__()
        self.bands: list[tuple[int, int, int]] = []
        self.markers: list[tuple[int, int, str]] = []
        self.today_index: int | None = None
        self.now_minute: int | None = None
        self.setMinimumHeight(7 * 26 + 30)
        self.setMouseTracking(True)

    def set_data(self, bands, markers, today_index: int | None = None, now_minute: int | None = None) -> None:
        self.bands, self.markers = bands, markers
        self.today_index, self.now_minute = today_index, now_minute
        self.update()

    def _geom(self):
        left = 44
        top = 22
        w = self.width() - left - 10
        row = 26
        return left, top, w, row

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        left, top, w, row = self._geom()
        p.setFont(T.font("body", 11))
        # horas
        for h in range(0, 25, 3):
            x = left + w * h / 24
            p.setPen(QPen(T.qcolor(T.GRID), 1))
            p.drawLine(QPointF(x, top), QPointF(x, top + row * 7))
            p.setPen(T.qcolor(T.INK_3))
            p.drawText(QRectF(x - 20, 2, 40, 16), Qt.AlignmentFlag.AlignHCenter, f"{h:02d}h")
        for d in range(7):
            y = top + d * row
            p.setPen(T.qcolor(T.INK if d == self.today_index else T.INK_2))
            p.setFont(T.font("display", 13, 600 if d == self.today_index else 400))
            p.drawText(QRectF(0, y, left - 8, row), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       self.DAYS[d])
            track = QRectF(left, y + 5, w, row - 10)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(T.qcolor(T.SUCCESS_SOFT))
            p.drawRoundedRect(track, 3, 3)
        p.setFont(T.font("body", 11))
        for d, m0, m1 in self.bands:
            y = top + d * row
            rect = QRectF(left + w * m0 / 1440, y + 5, max(2.0, w * (m1 - m0) / 1440), row - 10)
            p.setBrush(T.qcolor(T.NEUTRAL))
            p.drawRoundedRect(rect, 3, 3)
        for d, m, action in self.markers:
            y = top + d * row
            x = left + w * m / 1440
            color = T.SUCCESS if action == "on" else T.INK
            p.setPen(QPen(QColor("#FFFFFF"), 2))
            p.setBrush(T.qcolor(color))
            p.drawEllipse(QPointF(x, y + row / 2), 5, 5)
        if self.today_index is not None and self.now_minute is not None:
            x = left + w * self.now_minute / 1440
            y = top + self.today_index * row
            p.setPen(QPen(T.qcolor(T.DANGER), 2))
            p.drawLine(QPointF(x, y + 1), QPointF(x, y + row - 1))

    def mouseMoveEvent(self, e) -> None:
        left, top, w, row = self._geom()
        x, y = e.position().x(), e.position().y()
        if x < left or y < top or y > top + 7 * row:
            QToolTip.hideText()
            return
        d = int((y - top) // row)
        minute = int((x - left) / w * 1440)
        minute = max(0, min(1439, minute))
        off = any(dd == d and m0 <= minute < m1 for dd, m0, m1 in self.bands)
        txt = f"{self.DAYS[d]} {minute // 60:02d}:{minute % 60:02d} — {'desligado por este agendamento' if off else 'sem bloqueio'}"
        QToolTip.showText(e.globalPosition().toPoint(), txt, self)


class LegendDot(QWidget):
    def __init__(self, color: str, text: str, square: bool = True):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        sw = QLabel()
        sw.setFixedSize(12, 12)
        sw.setStyleSheet(f"background:{color}; border-radius:{2 if square else 6}px;")
        lay.addWidget(sw)
        lay.addWidget(label(text, "Muted"))
