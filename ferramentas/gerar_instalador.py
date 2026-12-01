"""Gera o executável, a versão portátil e o instalador do Predict Eye.

    .venv\\Scripts\\python ferramentas\\gerar_instalador.py            (roda os testes antes)
    .venv\\Scripts\\python ferramentas\\gerar_instalador.py --rapido   (pula os testes)

Resultado em dist\\:
    PredictEye-Setup-<versão>.exe      instalador (um arquivo; leve no pendrive, não precisa de internet)
    PredictEye-<versão>-portatil.zip   cópia portátil (descompacte e rode; dados ficam na pasta 'dados')
    PredictEye\\                        pasta do programa (o que o instalador copia)

Precisa de: requirements-build.txt instalado e Inno Setup 6 (https://jrsoftware.org/isinfo.php).
Sem o Inno Setup, gera só o executável e o .zip.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
DIST = ROOT / "dist"
PACKAGING = ROOT / "packaging"
sys.path.insert(0, str(ROOT))

from predicteye import APP_NAME, __version__  # noqa: E402


def step(text: str) -> None:
    print(f"\n== {text}", flush=True)


def fail(text: str) -> None:
    print(f"\nERRO: {text}", flush=True)
    sys.exit(1)


# -- imagens (mesma marca do app, desenhada pelo Qt) ----------------------------------

FONT_DIR = str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts")


def make_images() -> None:
    # Desenha sem abrir janela. No modo "offscreen" o Qt só acha as fontes do Windows com QT_QPA_FONTDIR;
    # sem isso, o texto das imagens do instalador sai como quadradinhos.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault("QT_QPA_FONTDIR", FONT_DIR)
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QImage, QPainter

    from predicteye.ui import brand

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 - precisa existir para desenhar texto
    BUILD.mkdir(parents=True, exist_ok=True)
    brand.write_ico(BUILD / "predicteye.ico")

    def save_bmp(img: QImage, name: str) -> None:
        out = img.convertToFormat(QImage.Format.Format_RGB888)
        if not out.save(str(BUILD / name), "BMP"):  # type: ignore[call-overload]
            fail(f"não foi possível gravar {name}")

    for scale, tag in ((1.0, "100"), (1.5, "150"), (2.0, "200")):
        # Imagem pequena (canto superior direito das páginas do instalador)
        w, h = round(55 * scale), round(58 * scale)
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        img.fill(QColor("#FFFFFF"))
        p = QPainter(img)
        size = min(w, h) - round(6 * scale)
        brand.paint_mark(p, size, (w - size) / 2, (h - size) / 2)
        p.end()
        save_bmp(img, f"wizard_small_{tag}.bmp")

        # Imagem grande (boas-vindas e conclusão): faixa escura do menu lateral do app
        w, h = round(164 * scale), round(314 * scale)
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        img.fill(QColor("#1D2833"))
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        mark = round(96 * scale)
        brand.paint_mark(p, mark, (w - mark) / 2, round(64 * scale))
        if "Bahnschrift" not in QFontDatabase.families():
            fail("fonte Bahnschrift não encontrada para desenhar as imagens do instalador.")
        title = QFont("Bahnschrift")
        title.setPixelSize(round(21 * scale))
        title.setWeight(QFont.Weight.DemiBold)
        p.setFont(title)
        p.setPen(QColor("#FFFFFF"))
        y = round(64 * scale) + mark + round(18 * scale)
        p.drawText(QRectF(0, y, w, 30 * scale), Qt.AlignmentFlag.AlignHCenter, APP_NAME)
        sub = QFont("Segoe UI")
        sub.setPixelSize(round(11 * scale))
        p.setFont(sub)
        p.setPen(QColor("#C3CDD6"))
        p.drawText(QRectF(8 * scale, y + 30 * scale, w - 16 * scale, 40 * scale),
                   Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap,
                   "energia · temperatura\ncomando")
        p.setPen(QColor("#8996A3"))
        p.drawText(QRectF(0, h - 30 * scale, w, 20 * scale), Qt.AlignmentFlag.AlignHCenter, f"versão {__version__}")
        p.end()
        save_bmp(img, f"wizard_large_{tag}.bmp")


def make_version_file() -> None:
    parts = [int(x) for x in __version__.split(".")] + [0]
    while len(parts) < 4:
        parts.append(0)
    v = tuple(parts[:4])
    text = f"""# Gerado por ferramentas/gerar_instalador.py
VSVersionInfo(
  ffi=FixedFileInfo(filevers={v}, prodvers={v}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('041604B0', [
      StringStruct('CompanyName', '{APP_NAME}'),
      StringStruct('FileDescription', '{APP_NAME} — energia, temperatura e liga/desliga (WYES IoT SSR)'),
      StringStruct('FileVersion', '{__version__}'),
      StringStruct('InternalName', 'PredictEye'),
      StringStruct('OriginalFilename', 'PredictEye.exe'),
      StringStruct('ProductName', '{APP_NAME}'),
      StringStruct('ProductVersion', '{__version__}')])]),
    VarFileInfo([VarStruct('Translation', [0x0416, 1200])])
  ]
)
"""
    (BUILD / "version_info.txt").write_text(text, encoding="utf-8")


# -- etapas ---------------------------------------------------------------------------

def run_tests() -> None:
    step("Testes automáticos")
    if subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=ROOT).returncode != 0:
        fail("os testes falharam; o instalador não foi gerado.")


def run_pyinstaller() -> Path:
    step("Executável (PyInstaller)")
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        fail("PyInstaller não instalado. Rode: .venv\\Scripts\\python -m pip install -r requirements-build.txt")
    out = DIST / "PredictEye"
    if out.exists():
        shutil.rmtree(out)
    cmd = [sys.executable, "-m", "PyInstaller", str(PACKAGING / "PredictEye.spec"), "--noconfirm", "--clean",
           "--distpath", str(DIST), "--workpath", str(BUILD / "pyinstaller"), "--log-level", "WARN"]
    if subprocess.run(cmd, cwd=ROOT).returncode != 0:
        fail("o PyInstaller falhou.")
    exe = out / "PredictEye.exe"
    if not exe.exists():
        fail(f"{exe} não foi criado.")
    return exe


def verify_exe(exe: Path) -> None:
    step("Autoteste do executável (--verificar)")
    with tempfile.TemporaryDirectory(prefix="pe_verif_") as tmp:
        env = dict(os.environ, PREDICTEYE_DATA=tmp)
        env.pop("QT_QPA_PLATFORM", None)
        proc = subprocess.run([str(exe), "--verificar"], env=env, timeout=180)
        report = Path(tmp) / "logs" / "verificacao.txt"
        text = report.read_text(encoding="utf-8") if report.exists() else "(sem relatório)"
        print(text)
        if proc.returncode != 0:
            fail("o executável falhou no autoteste (veja acima).")


def smoke_test_gui(exe: Path) -> None:
    step("Teste de abertura do executável (demonstração, todas as telas)")
    shots = BUILD / "capturas"
    if shots.exists():
        shutil.rmtree(shots)
    with tempfile.TemporaryDirectory(prefix="pe_abrir_") as tmp:
        env = dict(os.environ, PREDICTEYE_DATA=tmp, PREDICTEYE_AUTOTESTE="8", PREDICTEYE_AUTOTESTE_CAPTURA=str(shots),
                   QT_QPA_PLATFORM="offscreen", QT_QPA_FONTDIR=FONT_DIR)
        try:
            proc = subprocess.run([str(exe), "--demo"], env=env, timeout=240)
        except subprocess.TimeoutExpired:
            fail("o executável não fechou no teste de abertura (travou?).")
        log = Path(tmp) / "logs" / "app.log"
        text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
        bad = [ln for ln in text.splitlines() if " CRITICAL " in ln or " ERROR " in ln]
        if proc.returncode != 0 or bad or "Teste de abertura concluído" not in text:
            print(text[-4000:])
            fail(f"o teste de abertura falhou (código {proc.returncode}).")
    print(f"Todas as telas abriram sem erro. Capturas em {shots}")


def make_portable(src: Path) -> Path:
    step("Versão portátil (.zip)")
    zpath = DIST / f"PredictEye-{__version__}-portatil.zip"
    if zpath.exists():
        zpath.unlink()
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(src.rglob("*")):
            if f.is_file():
                z.write(f, Path("PredictEye") / f.relative_to(src))
        # A pasta 'dados' ao lado do .exe liga o modo portátil: tudo fica dentro da pasta copiada
        z.writestr("PredictEye/dados/LEIA-ME.txt",
                   "Cópia portátil do Predict Eye: a configuração, os logs e o banco de teste ficam nesta pasta.\r\n"
                   "Para instalar de verdade (atalhos, iniciar com o Windows), use o PredictEye-Setup.\r\n")
    return zpath


def find_iscc() -> Path | None:
    candidates = [os.environ.get("INNO_SETUP", "")]
    found = shutil.which("ISCC.exe") or shutil.which("iscc")
    if found:
        candidates.append(found)
    for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles(x86)", ""),
                 os.environ.get("ProgramFiles", "")):
        if base:
            candidates.append(str(Path(base) / ("Programs" if "Local" in base else "") / "Inno Setup 6" / "ISCC.exe"))
    for c in candidates:
        if c and Path(c).is_file():
            return Path(c)
    return None


def make_installer() -> Path | None:
    step("Instalador (Inno Setup)")
    iscc = find_iscc()
    if iscc is None:
        print("Inno Setup 6 não encontrado: o instalador não foi gerado (o .zip portátil foi).\n"
              "Instale com:  winget install JRSoftware.InnoSetup  e rode de novo.")
        return None
    cmd = [str(iscc), "/Q", f"/DAppVersion={__version__}", f"/DSourceDir={DIST / 'PredictEye'}",
           f"/DBuildDir={BUILD}", f"/DOutputDir={DIST}", str(PACKAGING / "installer.iss")]
    if subprocess.run(cmd, cwd=PACKAGING).returncode != 0:
        fail("o Inno Setup falhou.")
    setup = DIST / f"PredictEye-Setup-{__version__}.exe"
    if not setup.exists():
        fail(f"{setup} não foi criado.")
    return setup


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rapido", action="store_true", help="não roda os testes automáticos antes")
    args = ap.parse_args()
    t0 = time.monotonic()
    print(f"{APP_NAME} {__version__}")
    if not args.rapido:
        run_tests()
    step("Ícone, imagens do instalador e versão")
    make_images()
    make_version_file()
    exe = run_pyinstaller()
    verify_exe(exe)
    smoke_test_gui(exe)
    folder_size = sum(f.stat().st_size for f in exe.parent.rglob("*") if f.is_file())
    zpath = make_portable(exe.parent)
    setup = make_installer()
    step(f"Pronto em {time.monotonic() - t0:.0f} s")
    print(f"  Pasta do programa : {exe.parent}  ({human(folder_size)})")
    print(f"  Portátil          : {zpath}  ({human(zpath.stat().st_size)})")
    if setup:
        print(f"  Instalador        : {setup}  ({human(setup.stat().st_size)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
