"""Marca do Predict Eye: um olho cuja íris é o símbolo de liga/desliga (IEC 5009).

É desenhada por código, então a mesma fonte gera o ícone da janela, da bandeja, do menu
lateral e o arquivo .ico do executável (ferramentas/gerar_instalador.py). Em tamanhos
pequenos o desenho perde detalhes de propósito, para continuar legível a 16 px.
"""

from __future__ import annotations

import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

TILE_TOP = "#26394A"
TILE_BOTTOM = "#18232D"
TILE_EDGE = "#3A5266"
SCLERA = "#E9EEF2"
IRIS = "#2F9467"
IRIS_RING = "#1F6B49"
GLYPH = "#F5F8FA"
ALERT = "#D33B32"

ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def paint_mark(p: QPainter, size: float, x: float = 0.0, y: float = 0.0) -> None:
    """Desenha a marca num quadrado de `size` px com canto superior esquerdo em (x, y)."""
    s = float(size)
    p.save()
    p.translate(x, y)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    small = s < 28

    # Ladrilho: cinza-azulado escuro do menu lateral do app, com leve gradiente.
    inset = 0.5 if small else s * 0.055
    tile = QRectF(inset, inset, s - 2 * inset, s - 2 * inset)
    radius = s * (0.2 if small else 0.21)
    grad = QLinearGradient(tile.topLeft(), tile.bottomLeft())
    grad.setColorAt(0.0, QColor(TILE_TOP))
    grad.setColorAt(1.0, QColor(TILE_BOTTOM))
    p.setBrush(grad)
    if s >= 48:
        p.setPen(QPen(QColor(TILE_EDGE), max(1.0, s / 128)))
    else:
        p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(tile, radius, radius)

    # Olho (amêndoa)
    cx = cy = s / 2
    half_w = s * (0.40 if small else 0.355)
    half_h = s * (0.25 if small else 0.215)
    bulge = half_h / 0.75  # ponto de controle da curva de Bézier que dá essa altura
    left, right = cx - half_w, cx + half_w
    eye = QPainterPath(QPointF(left, cy))
    eye.cubicTo(QPointF(left + half_w * 0.5, cy - bulge), QPointF(right - half_w * 0.5, cy - bulge),
                QPointF(right, cy))
    eye.cubicTo(QPointF(right - half_w * 0.5, cy + bulge), QPointF(left + half_w * 0.5, cy + bulge),
                QPointF(left, cy))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(SCLERA))
    p.drawPath(eye)

    # Íris verde = "ligado", a mesma cor de estado do app
    r_iris = s * (0.215 if small else 0.178)
    p.save()
    p.setClipPath(eye)
    p.setBrush(QColor(IRIS))
    if s >= 48:
        p.setPen(QPen(QColor(IRIS_RING), s * 0.018))
    p.drawEllipse(QPointF(cx, cy), r_iris, r_iris)
    p.restore()

    p.setBrush(Qt.BrushStyle.NoBrush)
    if s >= 30:
        # Símbolo de liga/desliga: arco aberto em cima + traço vertical
        stroke = s * 0.034
        r_arc = s * 0.088
        pen = QPen(QColor(GLYPH), stroke)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        arc = QRectF(cx - r_arc, cy - r_arc + s * 0.012, 2 * r_arc, 2 * r_arc)
        # Qt mede em 1/16 de grau a partir das 3 h, sentido anti-horário; deixa ~64° abertos no topo
        p.drawArc(arc, int((90 + 32) * 16), int((360 - 64) * 16))
        p.drawLine(QPointF(cx, cy - s * 0.112), QPointF(cx, cy - s * 0.012))
    elif s >= 20:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(GLYPH))
        d = s * 0.075
        p.drawEllipse(QPointF(cx, cy), d, d)
    p.restore()


def paint_alert(p: QPainter, size: float) -> None:
    """Ponto vermelho no canto (bandeja), com aro escuro para separar do ícone."""
    s = float(size)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r = s * 0.2
    c = QPointF(s - r - s * 0.02, r + s * 0.02)
    p.setPen(QPen(QColor(TILE_BOTTOM), max(1.0, s * 0.06)))
    p.setBrush(QColor(ALERT))
    p.drawEllipse(c, r, r)
    p.restore()


def mark_image(size: int, alert: bool = False) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    paint_mark(p, size)
    if alert:
        paint_alert(p, size)
    p.end()
    return img


def mark_pixmap(size: int, dpr: float = 1.0) -> QPixmap:
    px = max(1, round(size * dpr))
    pm = QPixmap.fromImage(mark_image(px))
    pm.setDevicePixelRatio(dpr)
    return pm


def app_icon(alert: bool = False) -> QIcon:
    icon = QIcon()
    for size in ICO_SIZES:
        icon.addPixmap(QPixmap.fromImage(mark_image(size, alert)))
    return icon


# -- arquivo .ico -----------------------------------------------------------------

def _png_bytes(img: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")  # type: ignore[arg-type]  # o stub pede bytes, mas o PySide6 só aceita str
    buf.close()
    return bytes(data.data())


def _dib_bytes(img: QImage) -> bytes:
    """Imagem 32 bits BGRA de baixo para cima + máscara AND vazia (formato clássico do .ico)."""
    img = img.convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    stride = img.bytesPerLine()
    raw = bytes(img.constBits())[: stride * h]
    rows = [raw[y * stride: y * stride + w * 4] for y in range(h)]
    pixels = b"".join(reversed(rows))
    mask_stride = ((w + 31) // 32) * 4
    return header + pixels + bytes(mask_stride * h)


def ico_bytes(sizes: tuple[int, ...] = ICO_SIZES) -> bytes:
    entries = []
    for size in sizes:
        img = mark_image(size)
        # PNG nos tamanhos grandes (menor arquivo); DIB nos pequenos (máxima compatibilidade)
        entries.append((size, _png_bytes(img) if size >= 128 else _dib_bytes(img)))
    out = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    blobs = b""
    for size, blob in entries:
        dim = 0 if size >= 256 else size
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset)
        offset += len(blob)
        blobs += blob
    return out + blobs


def write_ico(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ico_bytes())
    return path
