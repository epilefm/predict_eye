"""Tokens visuais e folha de estilo (QSS).

Direção (v2): a linguagem das bibliotecas de interface do React (shadcn/ui, Tailwind), adaptada a
um painel industrial. Base neutra (escala "zinc"), cartões brancos com borda fina e cantos de
12 px, controles com 8 px, ícones de traço e tipografia com hierarquia clara. Cor só quando
significa algo: verde = ligado, vermelho = sem comunicação/alarme, âmbar = atenção. O azul fica
para foco, seleção e gráficos; o botão principal é quase preto, como no shadcn.

O app força o tema CLARO. Sem isso, com o Windows no modo escuro, o Qt aplicava a paleta escura
nas partes que a folha de estilo não cobre (as caixas de marcar ficavam pretas).
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QAbstractSpinBox

# -- cores ------------------------------------------------------------------
PAGE = "#F6F6F7"          # área de conteúdo
SURFACE = "#FAFAFA"       # barra lateral, cabeçalhos
RAISED = "#FFFFFF"        # cartões, campos
MUTED = "#F4F4F5"         # trilhos, hover, fundo de abas
MUTED_2 = "#EBEBEE"       # fundo dos controles segmentados
INK = "#18181B"           # texto principal
INK_2 = "#52525B"         # texto secundário
INK_3 = "#71717A"         # texto de apoio
INK_4 = "#A1A1AA"         # placeholder, desativado
BORDER = "#E4E4E7"
BORDER_STRONG = "#D4D4D8"
HAIRLINE = "#F0F0F2"
PRIMARY = "#18181B"
PRIMARY_HOVER = "#3F3F46"
ACCENT = "#2563EB"        # foco, seleção, links
ACCENT_HOVER = "#1D4ED8"
ACCENT_SOFT = "#EFF6FF"
NAV = SURFACE

SUCCESS = "#16A34A"
NEUTRAL = "#71717A"
DANGER = "#DC2626"
WARNING = "#D97706"
INFO = "#2563EB"

SUCCESS_INK = "#15803D"
DANGER_INK = "#B91C1C"
WARNING_INK = "#B45309"
INFO_INK = "#1D4ED8"

SUCCESS_SOFT = "#DCFCE7"
DANGER_SOFT = "#FEE2E2"
WARNING_SOFT = "#FEF3C7"
INFO_SOFT = "#DBEAFE"
NEUTRAL_SOFT = "#F4F4F5"

STATE_COLORS = {
    "on": SUCCESS, "online": SUCCESS,
    "off": NEUTRAL, "disabled": INK_4, "paused": NEUTRAL,
    "offline": DANGER, "alarm": DANGER,
    "error": WARNING, "no_response": WARNING, "mismatch": WARNING,
    "unknown": INFO, "connecting": INFO,
}
STATE_SOFT = {
    "on": SUCCESS_SOFT, "online": SUCCESS_SOFT,
    "off": NEUTRAL_SOFT, "disabled": NEUTRAL_SOFT, "paused": NEUTRAL_SOFT,
    "offline": DANGER_SOFT, "alarm": DANGER_SOFT,
    "error": WARNING_SOFT, "no_response": WARNING_SOFT, "mismatch": WARNING_SOFT,
    "unknown": INFO_SOFT, "connecting": INFO_SOFT,
}
STATE_INK = {
    "on": SUCCESS_INK, "online": SUCCESS_INK,
    "off": INK_2, "disabled": INK_3, "paused": INK_2,
    "offline": DANGER_INK, "alarm": DANGER_INK,
    "error": WARNING_INK, "no_response": WARNING_INK, "mismatch": WARNING_INK,
    "unknown": INFO_INK, "connecting": INFO_INK,
}

# Gráficos: série de energia (azul) e de temperatura (violeta). Nenhuma das duas repete as
# cores de estado, que são reservadas.
SERIES_1 = "#2563EB"
SERIES_2 = "#7C3AED"
GRID = "#EEEEF0"
AXIS = "#D4D4D8"

# -- tipografia -------------------------------------------------------------
_families: dict[str, str] = {}


def _pick(*names: str) -> str:
    available = set(QFontDatabase.families())
    for n in names:
        if n in available:
            return n
    return names[-1]


def family(role: str) -> str:
    """display = números e valores (Bahnschrift, DIN das placas industriais); title = títulos; body = texto."""
    if role not in _families:
        if role == "display":
            _families[role] = _pick("Bahnschrift", "Segoe UI Variable Display", "Segoe UI")
        elif role == "title":
            _families[role] = _pick("Segoe UI Variable Display", "Segoe UI Semibold", "Segoe UI")
        elif role == "mono":
            _families[role] = _pick("Cascadia Mono", "Consolas", "Courier New")
        else:
            _families[role] = _pick("Segoe UI Variable Text", "Segoe UI", "Arial")
    return _families[role]


def font(role: str = "body", px: int = 13, weight: int = 400) -> QFont:
    f = QFont(family(role))
    f.setPixelSize(px)
    f.setWeight(QFont.Weight(weight))
    if role == "display":
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def qcolor(hex_value: str, alpha: int = 255) -> QColor:
    c = QColor(hex_value)
    c.setAlpha(alpha)
    return c


# -- paleta clara (independente do tema do Windows) ---------------------------

def light_palette() -> QPalette:
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: PAGE,
        QPalette.ColorRole.WindowText: INK,
        QPalette.ColorRole.Base: RAISED,
        QPalette.ColorRole.AlternateBase: SURFACE,
        QPalette.ColorRole.Text: INK,
        QPalette.ColorRole.PlaceholderText: INK_4,
        QPalette.ColorRole.Button: RAISED,
        QPalette.ColorRole.ButtonText: INK,
        QPalette.ColorRole.BrightText: "#FFFFFF",
        QPalette.ColorRole.Highlight: ACCENT,
        QPalette.ColorRole.HighlightedText: "#FFFFFF",
        QPalette.ColorRole.ToolTipBase: INK,
        QPalette.ColorRole.ToolTipText: "#FFFFFF",
        QPalette.ColorRole.Link: ACCENT,
        QPalette.ColorRole.Light: "#FFFFFF",
        QPalette.ColorRole.Midlight: MUTED,
        QPalette.ColorRole.Mid: BORDER_STRONG,
        QPalette.ColorRole.Dark: INK_4,
        QPalette.ColorRole.Shadow: INK_2,
    }
    for role, color in roles.items():
        pal.setColor(QPalette.ColorGroup.All, role, QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(INK_4))
    return pal


class _SpinTextMargins(QObject):
    """Recuo do texto dentro dos campos numéricos e de data.

    No Qt 6.12, com borda definida pela folha de estilo, o "padding" desses campos é ignorado e o
    número encosta na borda. A margem é aplicada direto no texto, quando o campo é preparado.
    """

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Polish and isinstance(obj, QAbstractSpinBox):
            edit = obj.lineEdit()
            if edit is not None:
                edit.setTextMargins(10, 0, 6, 0)
        return False


_spin_fix: _SpinTextMargins | None = None


def apply_light_theme(app) -> None:
    """Tema claro fixo + paleta + folha de estilo. Chamar logo depois de criar o QApplication."""
    global _spin_fix
    if _spin_fix is None:
        _spin_fix = _SpinTextMargins()
        app.installEventFilter(_spin_fix)
    try:
        app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    except AttributeError:  # Qt < 6.8
        pass
    app.setStyle("Fusion")
    app.setPalette(light_palette())
    app.setStyleSheet(stylesheet())


# -- imagens da folha de estilo (✓ das caixas de marcar, setas) -----------------

_assets: Path | None = None


def _draw_asset(name: str, px: int) -> QImage:
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(px / 24, px / 24)
    color = {"check": "#FFFFFF", "minus": "#FFFFFF", "dot": "#FFFFFF"}.get(name, INK_3)
    pen = QPen(QColor(color), 3.0 if name in ("check", "minus") else 2.2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    if name == "check":
        path = QPainterPath(QPointF(5.5, 12.5))
        path.lineTo(10, 17)
        path.lineTo(18.5, 7.5)
        p.drawPath(path)
    elif name == "minus":
        p.drawLine(QPointF(6, 12), QPointF(18, 12))
    elif name == "dot":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(12, 12), 5, 5)
    elif name in ("chevron-down", "chevron-up"):
        path = QPainterPath()
        if name == "chevron-down":
            path.moveTo(6, 9)
            path.lineTo(12, 15)
            path.lineTo(18, 9)
        else:
            path.moveTo(6, 15)
            path.lineTo(12, 9)
            path.lineTo(18, 15)
        p.drawPath(path)
    p.end()
    return img


def assets_dir() -> Path:
    """Gera (uma vez por versão) as pequenas imagens usadas pela folha de estilo."""
    global _assets
    if _assets is not None:
        return _assets
    from .. import __version__

    folder = Path(tempfile.gettempdir()) / f"PredictEye-ui-{__version__}"
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("check", "minus", "dot", "chevron-down", "chevron-up"):
        for scale, suffix in ((1, ""), (2, "@2x")):
            target = folder / f"{name}{suffix}.png"
            if not target.exists():
                tmp = folder / f".{name}{suffix}.{id(folder)}.png"
                _draw_asset(name, 16 * scale).save(str(tmp))
                tmp.replace(target)
    _assets = folder
    return folder


def _url(name: str) -> str:
    return (assets_dir() / f"{name}.png").as_posix()


# -- folha de estilo ---------------------------------------------------------

def stylesheet() -> str:
    body = family("body")
    title = family("title")
    display = family("display")
    mono = family("mono")
    check, minus, dot = _url("check"), _url("minus"), _url("dot")
    down, up = _url("chevron-down"), _url("chevron-up")
    return f"""
* {{ font-family: "{body}"; font-size: 13px; color: {INK}; }}
QMainWindow, QDialog {{ background: {PAGE}; }}
QDialog {{ background: {RAISED}; }}
QWidget#Page {{ background: {PAGE}; }}
QToolTip {{ background: {INK}; color: #FFFFFF; border: none; border-radius: 6px; padding: 6px 9px; font-size: 12px; }}
QLabel {{ background: transparent; }}

/* ---------- barra lateral ---------- */
QWidget#NavRail {{ background: {SURFACE}; border-right: 1px solid {BORDER}; }}
QLabel#Brand {{ font-family: "{title}"; font-size: 17px; font-weight: 700; color: {INK}; }}
QLabel#BrandSub {{ color: {INK_3}; font-size: 11px; }}
QLabel#NavGroup {{ color: {INK_4}; font-size: 11px; font-weight: 600; padding: 0 10px; }}
QPushButton#NavButton {{
    text-align: left; padding: 7px 10px; border: none; border-radius: 8px;
    color: {INK_2}; background: transparent; font-size: 13px; font-weight: 500;
}}
QPushButton#NavButton:hover {{ background: {MUTED}; color: {INK}; }}
QPushButton#NavButton:checked {{ background: {MUTED_2}; color: {INK}; font-weight: 600; }}
QPushButton#NavButton:focus {{ outline: none; }}
QLabel#NavFoot {{ color: {INK_3}; font-size: 11px; }}
QLabel#NavBadge {{ background: {DANGER}; color: #FFFFFF; border-radius: 9px; padding: 1px 7px;
    font-size: 11px; font-weight: 700; }}

/* ---------- cabeçalho ---------- */
QWidget#Header {{ background: {RAISED}; border-bottom: 1px solid {BORDER}; }}
QLabel#PageTitle {{ font-family: "{title}"; font-size: 20px; font-weight: 700; }}
QLabel#PageHint {{ color: {INK_3}; font-size: 12px; }}
QLabel#Clock {{ font-family: "{display}"; color: {INK_2}; font-size: 13px; }}
QLabel#Pill {{ border-radius: 11px; padding: 3px 10px; font-size: 12px; font-weight: 600; border: 1px solid transparent; }}
QLabel#Pill[tone="success"] {{ background: #F0FDF4; color: {SUCCESS_INK}; border-color: #BBF7D0; }}
QLabel#Pill[tone="danger"] {{ background: #FEF2F2; color: {DANGER_INK}; border-color: #FECACA; }}
QLabel#Pill[tone="warning"] {{ background: #FFFBEB; color: {WARNING_INK}; border-color: #FDE68A; }}
QLabel#Pill[tone="info"] {{ background: {ACCENT_SOFT}; color: {INFO_INK}; border-color: #BFDBFE; }}
QLabel#Pill[tone="neutral"] {{ background: {MUTED}; color: {INK_2}; border-color: {BORDER}; }}

QFrame#Banner {{ border-radius: 10px; }}
QFrame#Banner[tone="warning"] {{ background: #FFFBEB; border: 1px solid #FDE68A; }}
QFrame#Banner[tone="danger"] {{ background: #FEF2F2; border: 1px solid #FECACA; }}
QFrame#Banner[tone="info"] {{ background: {ACCENT_SOFT}; border: 1px solid #BFDBFE; }}
QFrame#Banner[tone="success"] {{ background: #F0FDF4; border: 1px solid #BBF7D0; }}
QLabel#BannerText {{ font-size: 13px; }}
QFrame#Banner[tone="warning"] QLabel#BannerText {{ color: #78350F; }}
QFrame#Banner[tone="danger"] QLabel#BannerText {{ color: #7F1D1D; }}
QFrame#Banner[tone="info"] QLabel#BannerText {{ color: #1E3A8A; }}
QFrame#Banner[tone="success"] QLabel#BannerText {{ color: #14532D; }}

/* ---------- superfícies ---------- */
QFrame#Card, QFrame#Section, QFrame#CardLink {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#CardLink:hover {{ border-color: {BORDER_STRONG}; background: {SURFACE}; }}
QLabel#KpiValueSm {{ font-family: "{display}"; font-size: 22px; font-weight: 600; }}
QLabel#SectionTitle {{ font-family: "{title}"; font-size: 15px; font-weight: 600; }}
QLabel#Muted {{ color: {INK_3}; font-size: 12px; }}
QLabel#Help {{ color: {INK_3}; font-size: 12px; }}
QLabel#FieldLabel {{ color: {INK}; font-weight: 600; font-size: 12px; }}
QLabel#Error {{ color: {DANGER_INK}; font-size: 12px; }}
QLabel#Mono, QLineEdit#Mono {{ font-family: "{mono}"; }}
QLabel#Big {{ font-family: "{display}"; font-size: 28px; font-weight: 600; }}
QLabel#Hero {{ font-family: "{display}"; font-size: 40px; font-weight: 600; }}
QLabel#Unit {{ font-family: "{display}"; color: {INK_3}; font-size: 14px; }}
QLabel#LineTitle {{ font-family: "{title}"; font-size: 16px; font-weight: 700; }}
QLabel#LinePower {{ font-family: "{display}"; font-size: 22px; font-weight: 600; }}
QLabel#Step {{ font-family: "{display}"; font-size: 14px; font-weight: 600; color: #FFFFFF;
    background: {PRIMARY}; border-radius: 13px; min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px; }}
QLabel#KpiTitle {{ color: {INK_3}; font-size: 12px; font-weight: 600; }}
QLabel#KpiValue {{ font-family: "{display}"; font-size: 28px; font-weight: 600; }}
QLabel#KpiUnit {{ font-family: "{display}"; font-size: 15px; color: {INK_3}; }}
QLabel#KpiSub {{ color: {INK_3}; font-size: 12px; }}
QLabel#KpiSub[tone="up"] {{ color: {DANGER_INK}; }}
QLabel#KpiSub[tone="down"] {{ color: {SUCCESS_INK}; }}
QLabel#Count {{ background: {MUTED}; color: {INK_2}; border-radius: 9px; padding: 1px 8px; font-size: 12px; font-weight: 600; }}
QLabel#Count[tone="success"] {{ background: {SUCCESS_SOFT}; color: {SUCCESS_INK}; }}
QLabel#Count[tone="danger"] {{ background: {DANGER_SOFT}; color: {DANGER_INK}; }}
QLabel#Count[tone="warning"] {{ background: {WARNING_SOFT}; color: {WARNING_INK}; }}

/* ---------- cartões de equipamento ---------- */
QFrame#Tile {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 12px; }}
QFrame#Tile:hover {{ border-color: {BORDER_STRONG}; }}
QFrame#Tile[state="offline"] {{ background: #FEF2F2; border-color: #FECACA; }}
QFrame#Tile[state="alarm"] {{ border-color: #FCA5A5; }}
QFrame#Tile[state="error"], QFrame#Tile[state="mismatch"] {{ border-color: #FDE68A; }}
QFrame#Tile[state="disabled"] {{ background: {SURFACE}; }}
QFrame#Tile[selected="true"] {{ border: 2px solid {ACCENT}; }}
QLabel#TileName {{ font-size: 13px; font-weight: 600; }}
QLabel#TileValue {{ font-family: "{display}"; font-size: 26px; font-weight: 600; }}
QLabel#TileUnit {{ font-family: "{display}"; font-size: 13px; color: {INK_3}; }}
QLabel#TileMeta {{ color: {INK_3}; font-size: 12px; }}
QLabel#TileSlave {{ font-family: "{mono}"; color: {INK_3}; font-size: 11px; }}
QLabel#StateChip {{ border-radius: 6px; padding: 2px 8px; font-size: 11px; font-weight: 600; }}
QLabel#StateChip[state="on"], QLabel#StateChip[state="online"] {{ background: {SUCCESS_SOFT}; color: {SUCCESS_INK}; }}
QLabel#StateChip[state="off"], QLabel#StateChip[state="paused"] {{ background: {MUTED}; color: {INK_2}; }}
QLabel#StateChip[state="offline"], QLabel#StateChip[state="alarm"] {{ background: {DANGER}; color: #FFFFFF; }}
QLabel#StateChip[state="error"], QLabel#StateChip[state="no_response"], QLabel#StateChip[state="mismatch"] {{ background: {WARNING_SOFT}; color: {WARNING_INK}; }}
QLabel#StateChip[state="unknown"], QLabel#StateChip[state="connecting"] {{ background: {INFO_SOFT}; color: {INFO_INK}; }}
QLabel#StateChip[state="disabled"] {{ background: {MUTED}; color: {INK_3}; }}

/* ---------- botões ---------- */
QPushButton {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px 14px;
    font-weight: 500; min-height: 20px; }}
QPushButton:hover {{ background: {MUTED}; }}
QPushButton:pressed {{ background: {MUTED_2}; }}
QPushButton:disabled {{ color: {INK_4}; background: {RAISED}; border-color: {HAIRLINE}; }}
QPushButton:focus {{ outline: none; border-color: {INK_4}; }}
QPushButton[kind="primary"] {{ background: {PRIMARY}; border: 1px solid {PRIMARY}; color: #FFFFFF; }}
QPushButton[kind="primary"]:hover {{ background: {PRIMARY_HOVER}; border-color: {PRIMARY_HOVER}; }}
QPushButton[kind="primary"]:disabled {{ background: {INK_4}; border-color: {INK_4}; color: #FAFAFA; }}
QPushButton[kind="on"] {{ color: {SUCCESS_INK}; font-weight: 600; }}
QPushButton[kind="on"]:hover {{ background: #F0FDF4; border-color: #BBF7D0; }}
QPushButton[kind="off"] {{ color: {INK}; font-weight: 600; }}
QPushButton[kind="danger"] {{ color: {DANGER_INK}; }}
QPushButton[kind="danger"]:hover {{ background: #FEF2F2; border-color: #FECACA; }}
QPushButton[kind="ghost"] {{ border: 1px solid transparent; background: transparent; color: {INK_2}; padding: 5px 8px; }}
QPushButton[kind="ghost"]:hover {{ background: {MUTED}; color: {INK}; }}
QPushButton[kind="link"] {{ border: none; background: transparent; color: {ACCENT}; padding: 4px 2px; }}
QPushButton[kind="link"]:hover {{ text-decoration: underline; }}
QPushButton[kind="icon"] {{ border: 1px solid transparent; background: transparent; padding: 5px; min-height: 0; }}
QPushButton[kind="icon"]:hover {{ background: {MUTED}; }}
QPushButton[kind="seg"] {{ border-radius: 8px; padding: 5px 12px; margin-right: 4px; }}
QPushButton[kind="seg"]:checked {{ background: {PRIMARY}; border-color: {PRIMARY}; color: #FFFFFF; font-weight: 600; }}
QPushButton#Select {{ text-align: left; padding: 6px 30px 6px 10px; font-weight: 400; }}
QPushButton#Select:hover {{ background: {RAISED}; border-color: {BORDER_STRONG}; }}
QFrame#Segmented {{ background: {MUTED_2}; border: none; border-radius: 10px; }}
QPushButton#SegButton {{ background: transparent; border: 1px solid transparent; border-radius: 7px; padding: 5px 12px;
    color: {INK_2}; font-weight: 500; min-height: 18px; }}
QPushButton#SegButton:hover {{ color: {INK}; }}
QPushButton#SegButton:checked {{ background: {RAISED}; border-color: {BORDER}; color: {INK}; }}
QToolButton {{ border: 1px solid transparent; border-radius: 8px; padding: 4px; background: transparent; }}
QToolButton:hover {{ background: {MUTED}; }}

/* ---------- campos ---------- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit, QTimeEdit, QDateTimeEdit, QPlainTextEdit, QTextEdit {{
    background: {RAISED}; border: 1px solid {BORDER}; border-radius: 8px; padding: 6px 10px; min-height: 20px;
    selection-background-color: {ACCENT}; selection-color: #FFFFFF;
}}
QLineEdit:hover, QAbstractSpinBox:hover, QComboBox:hover {{ border-color: {BORDER_STRONG}; }}
QLineEdit:focus, QAbstractSpinBox:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {ACCENT}; }}
QLineEdit[invalid="true"], QAbstractSpinBox[invalid="true"], QComboBox[invalid="true"] {{ border-color: {DANGER}; }}
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {{ background: {SURFACE}; color: {INK_4}; }}
QLineEdit:read-only {{ background: {SURFACE}; }}
QComboBox {{ padding-right: 4px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; width: 22px; border: none; }}
QComboBox::down-arrow {{ image: url("{down}"); width: 14px; height: 14px; }}
QComboBox QAbstractItemView {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 8px; padding: 4px;
    selection-background-color: {MUTED}; selection-color: {INK}; outline: none; }}
QAbstractSpinBox {{ padding-left: 0; padding-right: 0; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ subcontrol-origin: border; width: 22px; border: none;
    background: transparent; }}
QAbstractSpinBox::up-button {{ subcontrol-position: top right; border-top-right-radius: 8px; margin: 1px 1px 0 0; }}
QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; border-bottom-right-radius: 8px; margin: 0 1px 1px 0; }}
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: {MUTED}; }}
QAbstractSpinBox::up-arrow {{ image: url("{up}"); width: 11px; height: 11px; }}
QAbstractSpinBox::down-arrow {{ image: url("{down}"); width: 11px; height: 11px; }}
QAbstractSpinBox::up-arrow:disabled, QAbstractSpinBox::up-arrow:off,
QAbstractSpinBox::down-arrow:disabled, QAbstractSpinBox::down-arrow:off {{ image: none; }}
QAbstractSpinBox[buttons="none"]::up-button, QAbstractSpinBox[buttons="none"]::down-button {{ width: 0px; border: none; }}
QAbstractSpinBox[buttons="none"]::up-arrow, QAbstractSpinBox[buttons="none"]::down-arrow {{ image: none; width: 0px; height: 0px; }}
QDateEdit::drop-down, QDateTimeEdit::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right;
    width: 26px; border: none; }}
QDateEdit::down-arrow, QDateTimeEdit::down-arrow {{ image: url("{down}"); width: 14px; height: 14px; }}
QCalendarWidget QWidget {{ alternate-background-color: {SURFACE}; }}
QCalendarWidget QToolButton {{ color: {INK}; font-weight: 600; padding: 4px 8px; }}
QCalendarWidget QAbstractItemView {{ selection-background-color: {PRIMARY}; selection-color: #FFFFFF; border: none; }}

QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {INK_4}; }}
QCheckBox::indicator, QTreeView::indicator, QTableView::indicator, QListView::indicator {{
    width: 16px; height: 16px; border: 1px solid {BORDER_STRONG}; border-radius: 4px; background: {RAISED}; }}
QCheckBox::indicator:hover, QTreeView::indicator:hover, QTableView::indicator:hover, QListView::indicator:hover {{
    border-color: {INK_4}; }}
QCheckBox::indicator:checked, QTreeView::indicator:checked, QTableView::indicator:checked, QListView::indicator:checked {{
    background: {PRIMARY}; border-color: {PRIMARY}; image: url("{check}"); }}
QCheckBox::indicator:indeterminate, QTreeView::indicator:indeterminate {{
    background: {PRIMARY}; border-color: {PRIMARY}; image: url("{minus}"); }}
QCheckBox::indicator:disabled {{ background: {MUTED}; border-color: {BORDER}; }}
QCheckBox::indicator:checked:disabled {{ background: {INK_4}; border-color: {INK_4}; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border: 1px solid {BORDER_STRONG}; border-radius: 9px; background: {RAISED}; }}
QRadioButton::indicator:hover {{ border-color: {INK_4}; }}
QRadioButton::indicator:checked {{ background: {PRIMARY}; border-color: {PRIMARY}; image: url("{dot}"); }}

/* ---------- tabelas e listas ---------- */
QTableView, QTreeView, QListView {{
    background: {RAISED}; border: 1px solid {BORDER}; border-radius: 12px; gridline-color: {HAIRLINE};
    selection-background-color: {ACCENT_SOFT}; selection-color: {INK}; alternate-background-color: {SURFACE};
    outline: none;
}}
QTableView::item, QTreeView::item {{ padding: 0 8px; border: none; }}
QListView::item {{ padding: 4px 8px; }}
QTableView::item:hover, QTreeView::item:hover, QListView::item:hover {{ background: {SURFACE}; }}
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {{ background: {ACCENT_SOFT}; color: {INK}; }}
QTableWidget#CellTable {{ gridline-color: transparent; }}
QTableWidget#CellTable QComboBox, QTableWidget#CellTable QAbstractSpinBox {{ margin: 4px 6px; padding-top: 3px; padding-bottom: 3px; }}
QListWidget#ScheduleList::item {{ padding: 10px 10px; border-bottom: 1px solid {HAIRLINE}; }}
QListWidget#ScheduleList::item:selected {{ background: {ACCENT_SOFT}; }}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{ background: {SURFACE}; border: none; border-bottom: 1px solid {BORDER};
    padding: 8px 8px; font-weight: 600; font-size: 12px; color: {INK_3}; }}
QHeaderView::section:first {{ border-top-left-radius: 12px; }}
QHeaderView::section:last {{ border-top-right-radius: 12px; }}
QTableCornerButton::section {{ background: {SURFACE}; border: none; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; padding: 7px 14px; border: none; border-bottom: 2px solid transparent;
    color: {INK_3}; font-weight: 500; }}
QTabBar::tab:selected {{ color: {INK}; border-bottom: 2px solid {PRIMARY}; font-weight: 600; }}
QTabBar::tab:hover {{ color: {INK}; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {BORDER_STRONG}; border-radius: 3px; min-height: 32px; margin: 2px 2px; }}
QScrollBar::handle:vertical:hover {{ background: {INK_4}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {BORDER_STRONG}; border-radius: 3px; min-width: 32px; margin: 2px 2px; }}
QScrollBar::handle:horizontal:hover {{ background: {INK_4}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QProgressBar {{ background: {MUTED}; border: none; border-radius: 3px; max-height: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {PRIMARY}; border-radius: 3px; }}
QSplitter::handle {{ background: {PAGE}; }}
QMenu {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 10px; padding: 4px; }}
QMenu::item {{ padding: 6px 14px; border-radius: 6px; }}
QMenu::item:selected {{ background: {MUTED}; color: {INK}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 6px; }}
QFrame#Popover {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 10px; }}
QListWidget#PopoverList {{ border: none; background: transparent; }}
QListWidget#PopoverList::item {{ padding: 6px 6px; border-radius: 6px; }}
QListWidget#PopoverList::item:hover {{ background: {MUTED}; }}
QListWidget#PopoverList::item:selected {{ background: transparent; color: {INK}; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 12px; margin-top: 18px; padding: 12px; background: {RAISED}; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; font-weight: 600; color: {INK}; }}
QMessageBox {{ background: {RAISED}; }}
QMessageBox QLabel {{ font-size: 13px; }}
QFrame#Toast {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 10px; }}
QFrame#Toast QLabel {{ font-size: 13px; }}
QFrame#ToastBar {{ border-radius: 2px; }}
"""
