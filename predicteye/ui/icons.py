"""Ícones de traço (estilo lucide), desenhados por código numa grade de 24 × 24.

Sem arquivos de imagem: cada ícone é um caminho do QPainter com traço arredondado, gerado na
cor e no tamanho pedidos (inclusive em telas de alta resolução).
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

from . import theme as T

_cache: dict[tuple, QIcon] = {}


def _poly(p: QPainter, *pts: tuple[float, float], close: bool = False) -> None:
    path = QPainterPath(QPointF(*pts[0]))
    for pt in pts[1:]:
        path.lineTo(QPointF(*pt))
    if close:
        path.closeSubpath()
    p.drawPath(path)


def _line(p: QPainter, x1, y1, x2, y2) -> None:
    p.drawLine(QPointF(x1, y1), QPointF(x2, y2))


def _draw(p: QPainter, name: str) -> None:  # noqa: C901 - um ramo por ícone
    if name == "gauge":  # monitoramento
        p.drawArc(QRectF(3, 5, 18, 18), 0, 180 * 16)
        _line(p, 12, 14, 16.5, 9.5)
        _line(p, 4.5, 14, 6, 14)
        _line(p, 18, 14, 19.5, 14)
        _line(p, 12, 6.5, 12, 8)
        p.drawEllipse(QPointF(12, 14), 1.2, 1.2)
        _line(p, 3, 19, 21, 19)
    elif name == "zap":
        _poly(p, (13, 2), (4, 14), (12, 14), (11, 22), (20, 10), (12, 10), close=True)
    elif name == "calendar":
        p.drawRoundedRect(QRectF(3, 4.5, 18, 17), 2.5, 2.5)
        _line(p, 3, 10, 21, 10)
        _line(p, 8, 2.5, 8, 6.5)
        _line(p, 16, 2.5, 16, 6.5)
        p.drawEllipse(QPointF(8, 14.5), 0.6, 0.6)
        p.drawEllipse(QPointF(12, 14.5), 0.6, 0.6)
        p.drawEllipse(QPointF(16, 14.5), 0.6, 0.6)
    elif name == "server":  # cadastro
        p.drawRoundedRect(QRectF(3, 3, 18, 7.5), 2, 2)
        p.drawRoundedRect(QRectF(3, 13.5, 18, 7.5), 2, 2)
        _line(p, 7, 6.75, 7.01, 6.75)
        _line(p, 7, 17.25, 7.01, 17.25)
    elif name == "activity":  # diagnóstico
        _poly(p, (22, 12), (18, 12), (15, 20), (9, 4), (6, 12), (2, 12))
    elif name == "bell":
        path = QPainterPath(QPointF(6, 9))
        path.cubicTo(6, 5.5, 8.7, 3, 12, 3)
        path.cubicTo(15.3, 3, 18, 5.5, 18, 9)
        path.cubicTo(18, 14, 19.5, 16, 20.5, 17)
        path.lineTo(3.5, 17)
        path.cubicTo(4.5, 16, 6, 14, 6, 9)
        p.drawPath(path)
        p.drawArc(QRectF(10, 18.5, 4, 3), 180 * 16, 180 * 16)
    elif name == "settings":
        path = QPainterPath()
        teeth = 8
        for i in range(teeth * 2):
            a0 = math.pi * 2 * i / (teeth * 2) - math.pi / 2
            a1 = math.pi * 2 * (i + 1) / (teeth * 2) - math.pi / 2
            r = 9.5 if i % 2 == 0 else 7.2
            pt0 = QPointF(12 + r * math.cos(a0 + 0.12), 12 + r * math.sin(a0 + 0.12))
            pt1 = QPointF(12 + r * math.cos(a1 - 0.12), 12 + r * math.sin(a1 - 0.12))
            if i == 0:
                path.moveTo(pt0)
            else:
                path.lineTo(pt0)
            path.lineTo(pt1)
        path.closeSubpath()
        p.drawPath(path)
        p.drawEllipse(QPointF(12, 12), 3, 3)
    elif name == "layout":  # resumo
        p.drawRoundedRect(QRectF(3, 3, 7.5, 9), 1.5, 1.5)
        p.drawRoundedRect(QRectF(13.5, 3, 7.5, 5), 1.5, 1.5)
        p.drawRoundedRect(QRectF(13.5, 11, 7.5, 10), 1.5, 1.5)
        p.drawRoundedRect(QRectF(3, 15, 7.5, 6), 1.5, 1.5)
    elif name == "search":
        p.drawEllipse(QPointF(11, 11), 7, 7)
        _line(p, 20.5, 20.5, 16.2, 16.2)
    elif name == "chevron-down":
        _poly(p, (6, 9), (12, 15), (18, 9))
    elif name == "grid":
        for x, y in ((3, 3), (13.5, 3), (3, 13.5), (13.5, 13.5)):
            p.drawRoundedRect(QRectF(x, y, 7.5, 7.5), 1.5, 1.5)
    elif name == "list":
        for y in (6, 12, 18):
            _line(p, 8.5, y, 21, y)
            _line(p, 3.5, y, 3.51, y)
    elif name == "power":
        _line(p, 12, 2.5, 12, 11.5)
        p.drawArc(QRectF(3.5, 4.5, 17, 17), 125 * 16, 290 * 16)
    elif name == "x":
        _line(p, 18, 6, 6, 18)
        _line(p, 6, 6, 18, 18)
    elif name == "download":
        _line(p, 12, 3, 12, 15)
        _poly(p, (7, 10), (12, 15), (17, 10))
        _poly(p, (3, 15), (3, 19), (4.5, 21), (19.5, 21), (21, 19), (21, 15))
    elif name == "refresh":
        p.drawArc(QRectF(3.5, 3.5, 17, 17), 30 * 16, 300 * 16)
        _poly(p, (20.5, 3.5), (20.5, 8.5), (15.5, 8.5))
    elif name == "thermometer":
        path = QPainterPath()
        path.addRoundedRect(QRectF(9.5, 2.5, 5, 13), 2.5, 2.5)
        bulb = QPainterPath()
        bulb.addEllipse(QPointF(12, 17), 4, 4)
        p.drawPath(path.united(bulb))
    elif name == "clock":
        p.drawEllipse(QPointF(12, 12), 9.5, 9.5)
        _poly(p, (12, 6.5), (12, 12), (15.5, 14))
    elif name == "banknote":
        p.drawRoundedRect(QRectF(2.5, 6, 19, 12), 2, 2)
        p.drawEllipse(QPointF(12, 12), 2.5, 2.5)
        _line(p, 6, 12, 6.01, 12)
        _line(p, 18, 12, 18.01, 12)
    elif name == "trending-up":
        _poly(p, (22, 7), (13.5, 15.5), (8.5, 10.5), (2, 17))
        _poly(p, (16, 7), (22, 7), (22, 13))
    elif name == "plus":
        _line(p, 12, 5, 12, 19)
        _line(p, 5, 12, 19, 12)
    elif name == "pencil":
        _poly(p, (17, 3), (21, 7), (8, 20), (3, 21), (4, 16), close=True)
        _line(p, 14.5, 5.5, 18.5, 9.5)
    elif name == "trash":
        _line(p, 3, 6, 21, 6)
        _poly(p, (5.5, 6), (6.5, 20), (8, 21), (16, 21), (17.5, 20), (18.5, 6))
        _poly(p, (9, 6), (9, 3.5), (15, 3.5), (15, 6))
    elif name == "filter":
        _poly(p, (21, 4), (3, 4), (10, 12.5), (10, 19), (14, 21), (14, 12.5), close=True)
    elif name == "alert":
        _poly(p, (12, 3), (2.5, 20), (21.5, 20), close=True)
        _line(p, 12, 9.5, 12, 13.5)
        _line(p, 12, 16.8, 12.01, 16.8)
    elif name == "check":
        _poly(p, (20, 6), (9, 17), (4, 12))
    elif name == "plug":  # master
        _line(p, 9, 2.5, 9, 7)
        _line(p, 15, 2.5, 15, 7)
        path = QPainterPath(QPointF(6, 7))
        path.lineTo(18, 7)
        path.lineTo(18, 11)
        path.cubicTo(18, 14.5, 15.5, 16.5, 12, 16.5)
        path.cubicTo(8.5, 16.5, 6, 14.5, 6, 11)
        path.closeSubpath()
        p.drawPath(path)
        _line(p, 12, 16.5, 12, 21.5)
    elif name == "layers":
        _poly(p, (12, 2.5), (22, 7.5), (12, 12.5), (2, 7.5), close=True)
        _poly(p, (2, 12), (12, 17), (22, 12))
        _poly(p, (2, 16.5), (12, 21.5), (22, 16.5))
    else:
        p.drawEllipse(QPointF(12, 12), 8, 8)


def pixmap(name: str, color: str = T.INK_2, size: int = 16, dpr: float = 2.0, stroke: float = 2.0) -> QPixmap:
    px = max(1, round(size * dpr))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(px / 24, px / 24)
    pen = QPen(QColor(color), stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    _draw(p, name)
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def icon(name: str, color: str = T.INK_2, size: int = 16, color_on: str | None = None,
         color_disabled: str = T.INK_4) -> QIcon:
    """QIcon nítido em 1x e 2x; `color_on` = cor quando o botão está marcado (ex.: menu lateral)."""
    key = (name, color, size, color_on, color_disabled)
    if key in _cache:
        return _cache[key]
    ic = QIcon()
    for dpr in (1.0, 1.5, 2.0):
        ic.addPixmap(pixmap(name, color, size, dpr), QIcon.Mode.Normal, QIcon.State.Off)
        ic.addPixmap(pixmap(name, color_disabled, size, dpr), QIcon.Mode.Disabled, QIcon.State.Off)
        if color_on:
            ic.addPixmap(pixmap(name, color_on, size, dpr), QIcon.Mode.Normal, QIcon.State.On)
            ic.addPixmap(pixmap(name, color_on, size, dpr), QIcon.Mode.Active, QIcon.State.On)
            ic.addPixmap(pixmap(name, color_on, size, dpr), QIcon.Mode.Selected, QIcon.State.On)
    _cache[key] = ic
    return ic


def dot_pixmap(color: str, size: int = 10, dpr: float = 2.0) -> QPixmap:
    px = round(size * dpr)
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    r = px * 0.32
    p.drawEllipse(QPointF(px / 2, px / 2), r, r)
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def dot_icon(color: str, size: int = 10) -> QIcon:
    key = ("dot", color, size)
    if key not in _cache:
        ic = QIcon()
        for dpr in (1.0, 2.0):
            ic.addPixmap(dot_pixmap(color, size, dpr))
        _cache[key] = ic
    return _cache[key]
