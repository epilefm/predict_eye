# -*- mode: python ; coding: utf-8 -*-
# Gera dist\PredictEye\PredictEye.exe (pasta única, sem console).
# Use ferramentas\gerar_instalador.py, que cria antes o ícone e as informações de versão em build\.
#
# Por que "pasta" e não um único .exe: abre mais rápido, não extrai nada para a pasta temporária a cada
# abertura e é bem menos confundido com vírus pelos antivírus. O instalador junta tudo num arquivo só.

from pathlib import Path

ROOT = Path(SPECPATH).parent
BUILD = ROOT / "build"

a = Analysis(
    [str(ROOT / "PredictEye.pyw")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=[
        # SQLAlchemy carrega o dialeto pelo nome da URL; o PyInstaller não enxerga isso sozinho
        "sqlalchemy.dialects.mssql.pyodbc",
        "sqlalchemy.dialects.sqlite.pysqlite",
        "pyodbc",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "tkinter", "pytest", "_pytest", "pymodbus", "IPython", "numpy", "matplotlib",
        "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets",
        "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel",
        "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtMultimedia", "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets", "PySide6.QtSql", "PySide6.QtSvg", "PySide6.QtCharts",
        "PySide6.Qt3DCore", "PySide6.QtBluetooth", "PySide6.QtPositioning", "PySide6.QtDesigner",
    ],
    noarchive=False,
    optimize=0,
)

# Traduções do Qt: só a do português (as outras somam dezenas de MB)
a.datas = [d for d in a.datas
           if "translations" not in d[0].replace("\\", "/") or d[0].endswith("qtbase_pt_BR.qm")]

# Bibliotecas que entram por plugins do Qt, mas que um app de widgets não usa: teclado virtual
# (puxa Qt Quick/QML), imagens PDF, TUIO (rede), Direct2D e OpenGL por software (~40 MB no total).
# O autoteste (--verificar) e o teste de abertura do gerar_instalador.py conferem que nada fez falta.
DROP = ("opengl32sw.dll", "qt6quick", "qt6qml", "qt6pdf", "qt6virtualkeyboard", "qtvirtualkeyboardplugin",
        "qpdf.dll", "qdirect2d.dll", "qt6opengl", "qt6network", "qtuiotouchplugin")
a.binaries = [b for b in a.binaries if not any(x in b[0].lower().replace("\\", "/") for x in DROP)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PredictEye",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,          # UPX aumenta alarmes falsos de antivírus e pode corromper DLLs do Qt
    console=False,      # app de janela; o modo --servico também roda sem janela
    disable_windowed_traceback=False,
    icon=str(BUILD / "predicteye.ico"),
    version=str(BUILD / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PredictEye",
)
