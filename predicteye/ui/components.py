"""Componentes no estilo shadcn/ui: controle segmentado, abas, multi-seleção, cartão de indicador e
campo numérico compacto."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QSettings, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QButtonGroup,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import theme as T
from .icons import icon, pixmap
from .widgets import label, set_prop


def settings() -> QSettings:
    """Preferências de tela por usuário (visualização escolhida, filtros). Não vão para o banco.

    PREDICTEYE_UI_INI troca o registro do Windows por um arquivo (usado nos testes).
    """
    import os

    ini = os.environ.get("PREDICTEYE_UI_INI")
    if ini:
        return QSettings(ini, QSettings.Format.IniFormat)
    return QSettings("PredictEye", "PredictEye")


class Segmented(QFrame):
    """Grupo de opções exclusivas (como o Tabs/ToggleGroup do shadcn)."""

    changed = Signal(object)

    def __init__(self, options: list[tuple[str, object]] | list[tuple[str, object, str]], value=None):
        super().__init__()
        self.setObjectName("Segmented")
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(3, 3, 3, 3)
        self._lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[object, QPushButton] = {}
        self._value = None
        for opt in options:
            self.add_option(opt[0], opt[1], opt[2] if len(opt) > 2 else None)
        if options:
            self.set_value(value if value is not None else options[0][1], emit=False)

    def add_option(self, text: str, val, icon_name: str | None = None) -> QPushButton:
        b = QPushButton(text)
        b.setObjectName("SegButton")
        b.setCheckable(True)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        if icon_name:
            b.setIcon(icon(icon_name, T.INK_3, 15, color_on=T.INK))
        b.clicked.connect(lambda _=False, v=val: self._click(v))
        self.group.addButton(b)
        self._lay.addWidget(b)
        self.buttons[val] = b
        if self._value is None:
            self.set_value(val, emit=False)
        return b

    def _click(self, v) -> None:
        if v != self._value:
            self._value = v
            self.changed.emit(v)

    def value(self):
        return self._value

    def set_value(self, v, emit: bool = True) -> None:
        if v not in self.buttons:
            return
        self.buttons[v].setChecked(True)
        if v != self._value:
            self._value = v
            if emit:
                self.changed.emit(v)

    def set_text(self, v, text: str) -> None:
        """Troca o texto de uma opção (ex.: contagem ao vivo "Ligados 18")."""
        b = self.buttons.get(v)
        if b is not None and b.text() != text:
            b.setText(text)

    def clear(self) -> None:
        """Nenhuma opção marcada (quando o valor atual veio de outro controle)."""
        self.group.setExclusive(False)
        for b in self.buttons.values():
            b.setChecked(False)
        self.group.setExclusive(True)
        self._value = None


class TabView(QWidget):
    """Abas no estilo shadcn (controle segmentado + páginas). Subconjunto da API do QTabWidget."""

    currentChanged = Signal(int)

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.bar = QHBoxLayout()
        self.bar.setContentsMargins(0, 0, 0, 0)
        self._seg_holder = QHBoxLayout()
        self.bar.addLayout(self._seg_holder)
        self.bar.addStretch(1)
        lay.addLayout(self.bar)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.seg = Segmented([])
        self.seg.changed.connect(self.setCurrentIndex)
        self._seg_holder.addWidget(self.seg)

    def addTab(self, widget: QWidget, title: str, icon_name: str | None = None) -> int:
        self.stack.addWidget(widget)
        index = self.stack.count() - 1
        self.seg.add_option(title, index, icon_name)
        return index

    def add_bar_widget(self, w: QWidget) -> None:
        """Widget à direita da barra de abas (ex.: botão de exportar)."""
        self.bar.addWidget(w)

    def setCurrentIndex(self, i: int) -> None:
        if 0 <= i < self.stack.count():
            changed = i != self.stack.currentIndex()
            self.stack.setCurrentIndex(i)
            self.seg.set_value(i, emit=False)
            if changed:
                self.currentChanged.emit(i)

    def currentIndex(self) -> int:
        return self.stack.currentIndex()

    def widget(self, i: int) -> QWidget:
        return self.stack.widget(i)

    def count(self) -> int:
        return self.stack.count()


class _Popover(QFrame):
    def __init__(self, parent: QWidget):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("Popover")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)


class MultiSelect(QPushButton):
    """Lista de seleção múltipla (como o Combobox com caixas do shadcn).

    Nada marcado = todos. `changed` dispara a cada clique, então o filtro aplica na hora.
    """

    changed = Signal()

    def __init__(self, all_text: str = "Todas", plural: str = "itens", width: int = 220):
        super().__init__(all_text)
        self.setObjectName("Select")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedWidth(width)
        self.all_text = all_text
        self.plural = plural
        self._options: list[tuple[str, object]] = []
        self._selected: set = set()
        self._chev = QLabel(self)
        self._chev.setPixmap(pixmap("chevron-down", T.INK_3, 14, self.devicePixelRatioF() or 2))
        self._chev.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.clicked.connect(self._open)
        self._pop: _Popover | None = None

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._chev.move(self.width() - 24, (self.height() - 14) // 2)

    def set_options(self, options: list[tuple[str, object]]) -> None:
        self._options = list(options)
        valid = {v for _, v in options}
        self._selected &= valid
        self._update_text()

    def selected(self) -> set:
        """Conjunto vazio = todos."""
        return set(self._selected)

    def set_selected(self, values) -> None:
        valid = {v for _, v in self._options}
        self._selected = {v for v in values if v in valid}
        if len(self._selected) == len(self._options):
            self._selected = set()
        self._update_text()

    def accepts(self, value) -> bool:
        return not self._selected or value in self._selected

    def _update_text(self) -> None:
        if not self._selected:
            text = self.all_text
        elif len(self._selected) == 1:
            v = next(iter(self._selected))
            text = next((t for t, val in self._options if val == v), self.all_text)
        else:
            text = f"{len(self._selected)} {self.plural}"
        fm = self.fontMetrics()
        self.setText(fm.elidedText(text, Qt.TextElideMode.ElideRight, self.width() - 44))
        self.setToolTip(", ".join(t for t, v in self._options if v in self._selected) or self.all_text)

    def _open(self) -> None:
        pop = _Popover(self)
        lay = QVBoxLayout(pop)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        lst = QListWidget()
        lst.setObjectName("PopoverList")
        lst.setFrameShape(QFrame.Shape.NoFrame)
        lst.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        all_item = QListWidgetItem(self.all_text)
        all_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        all_item.setCheckState(Qt.CheckState.Checked if not self._selected else Qt.CheckState.Unchecked)
        all_item.setData(Qt.ItemDataRole.UserRole, "__all__")
        lst.addItem(all_item)
        for text, val in self._options:
            it = QListWidgetItem(text)
            it.setFlags(Qt.ItemFlag.ItemIsEnabled)
            it.setCheckState(Qt.CheckState.Checked if val in self._selected else Qt.CheckState.Unchecked)
            it.setData(Qt.ItemDataRole.UserRole, val)
            lst.addItem(it)
        rows = min(12, lst.count())
        lst.setFixedHeight(rows * 32 + 4)
        lay.addWidget(lst)

        def sync_checks() -> None:
            lst.blockSignals(True)
            all_item.setCheckState(Qt.CheckState.Checked if not self._selected else Qt.CheckState.Unchecked)
            for i in range(1, lst.count()):
                it = lst.item(i)
                it.setCheckState(Qt.CheckState.Checked if it.data(Qt.ItemDataRole.UserRole) in self._selected
                                 else Qt.CheckState.Unchecked)
            lst.blockSignals(False)

        def clicked(it: QListWidgetItem) -> None:
            val = it.data(Qt.ItemDataRole.UserRole)
            if val == "__all__":
                self._selected = set()
            elif val in self._selected:
                self._selected.discard(val)
            else:
                self._selected.add(val)
                if len(self._selected) == len(self._options):
                    self._selected = set()
            sync_checks()
            self._update_text()
            self.changed.emit()

        # Os itens não são "marcáveis" pelo Qt: o clique (no texto ou na caixa) é tratado só aqui,
        # para nunca alternar duas vezes.
        lst.itemClicked.connect(clicked)
        pop.setFixedWidth(max(self.width(), 220))
        pop.adjustSize()
        pop.move(self.mapToGlobal(QPoint(0, self.height() + 4)))
        self._pop = pop
        pop.show()


class StatCard(QFrame):
    """Cartão de indicador: título + ícone, valor grande, linha de apoio."""

    def __init__(self, title: str, icon_name: str | None = None):
        super().__init__()
        self.setObjectName("Card")
        self.setMinimumWidth(200)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(4)
        top = QHBoxLayout()
        top.addWidget(label(title, "KpiTitle"), 1)
        if icon_name:
            ic = QLabel()
            ic.setPixmap(pixmap(icon_name, T.INK_4, 16))
            top.addWidget(ic)
        lay.addLayout(top)
        val = QHBoxLayout()
        val.setSpacing(6)
        self.value = label("—", "KpiValue")
        self.unit = label("", "KpiUnit")
        val.addWidget(self.value)
        val.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        val.addStretch(1)
        lay.addLayout(val)
        self.sub = label("", "KpiSub", wrap=True)
        lay.addWidget(self.sub)
        self.sub2 = label("", "KpiSub", wrap=True)
        lay.addWidget(self.sub2)
        lay.addStretch(1)

    def set(self, value: str, unit: str = "", sub: str = "", tone: str = "", sub2: str = "") -> None:
        self.value.setText(value)
        self.unit.setText(unit)
        self.sub.setText(sub)
        set_prop(self.sub, "tone", tone)
        self.sub2.setText(sub2 or " ")  # sempre ocupa a linha: os cartões ficam da mesma altura


class MiniStat(QFrame):
    """Indicador compacto (faixa do topo do Monitoramento). Clicável quando leva a algum lugar."""

    clicked = Signal()

    def __init__(self, title: str, icon_name: str | None = None, clickable: bool = False, tip: str = ""):
        super().__init__()
        self.setObjectName("CardLink" if clickable else "Card")
        self._clickable = clickable
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tip)
        self.setMinimumWidth(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(label(title, "KpiTitle"), 1)
        self.icon = QLabel()
        if icon_name:
            self.icon.setPixmap(pixmap(icon_name, T.INK_4, 15))
        top.addWidget(self.icon)
        lay.addLayout(top)
        val = QHBoxLayout()
        val.setSpacing(5)
        self.value = label("—", "KpiValueSm")
        self.unit = label("", "KpiUnit")
        val.addWidget(self.value)
        val.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        val.addStretch(1)
        lay.addLayout(val)
        self.sub = label(" ", "KpiSub")
        self.sub.setMinimumWidth(10)
        lay.addWidget(self.sub)

    def set(self, value: str, unit: str = "", sub: str = "", tone: str = "") -> None:
        self.value.setText(value)
        self.unit.setText(unit)
        fm = self.sub.fontMetrics()
        self.sub.setText(fm.elidedText(sub or " ", Qt.TextElideMode.ElideRight, max(60, self.width() - 32)))
        self.sub.setToolTip(sub if fm.horizontalAdvance(sub) > self.width() - 32 else "")
        set_prop(self.sub, "tone", tone)

    def mouseReleaseEvent(self, e) -> None:
        if self._clickable and e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(e)


class CompactDoubleSpinBox(QDoubleSpinBox):
    """Mostra 0,1 em vez de 0,100000: só as casas decimais necessárias."""

    def textFromValue(self, value: float) -> str:
        text = f"{value:.{self.decimals()}f}".rstrip("0").rstrip(".")
        if text in ("-0", ""):
            text = "0"
        return text.replace(".", self.locale().decimalPoint())

    @staticmethod
    def parse(text: str) -> float:
        """Aceita vírgula OU ponto como decimal ("0,1" e "0.1" = 0,1). Com os dois, o último é o decimal."""
        clean = text.strip().replace(" ", "")
        if "," in clean and "." in clean:
            if clean.rfind(",") > clean.rfind("."):
                clean = clean.replace(".", "").replace(",", ".")
            else:
                clean = clean.replace(",", "")
        else:
            clean = clean.replace(",", ".")
        return float(clean)

    def _strip(self, text: str) -> str:
        if self.prefix() and text.startswith(self.prefix()):
            text = text[len(self.prefix()):]
        if self.suffix() and text.endswith(self.suffix()):
            text = text[: -len(self.suffix())]
        return text.strip()

    def valueFromText(self, text: str) -> float:
        try:
            return self.parse(self._strip(text))
        except ValueError:
            return self.value()

    def validate(self, text: str, pos: int):
        from PySide6.QtGui import QValidator

        clean = self._strip(text)
        if clean in ("", "-", ",", ".", "-,", "-."):
            return QValidator.State.Intermediate, text, pos
        try:
            v = self.parse(clean)
        except ValueError:
            return QValidator.State.Invalid, text, pos
        if self.minimum() <= v <= self.maximum():
            return QValidator.State.Acceptable, text, pos
        return QValidator.State.Intermediate, text, pos


def no_buttons(spin: QAbstractSpinBox) -> QAbstractSpinBox:
    """Campo numérico sem as setinhas (mais espaço para o número, como os inputs do shadcn).

    As setinhas ficam com largura zero pela folha de estilo. NÃO usar ButtonSymbols.NoButtons: no
    Qt 6.12, com borda estilizada, isso deixa a área do texto com 1 px e o número some.
    """
    spin.setProperty("buttons", "none")
    return spin


def int_spin(lo: int, hi: int, suffix: str = "", buttons: bool = True) -> QSpinBox:
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setSuffix(suffix)
    if not buttons:
        no_buttons(s)
    return s
