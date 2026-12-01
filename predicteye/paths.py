"""Locais de arquivos graváveis (configuração, logs, banco local)."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    """True quando roda como executável gerado pelo PyInstaller."""
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


_resolved: Path | None = None


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".teste_escrita"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


PORTABLE_MARKER = "portatil.txt"


def _system_data_dirs() -> list[Path]:
    dirs = []
    if os.environ.get("PROGRAMDATA"):
        dirs.append(Path(os.environ["PROGRAMDATA"]) / "PredictEye")
    if os.environ.get("LOCALAPPDATA"):
        dirs.append(Path(os.environ["LOCALAPPDATA"]) / "PredictEye")
    dirs.append(Path.home() / "PredictEye")
    return dirs


def _candidates() -> list[Path]:
    """Ordem de preferência da pasta de dados.

    - Código-fonte ou cópia portátil (tem a pasta 'dados' ou o arquivo portatil.txt ao lado do .exe):
      'dados' ao lado do app.
    - Instalado pelo instalador: sempre a pasta PredictEye dentro de ProgramData, mesmo que a pasta do
      programa seja gravável (ex.: aberto como administrador). Assim o app, o serviço e qualquer usuário
      leem a MESMA configuração.
    """
    local = app_root() / "dados"
    portable = local.is_dir() or (app_root() / PORTABLE_MARKER).exists()
    if not is_frozen() or portable:
        return [local, *_system_data_dirs()]
    return _system_data_dirs()


def data_dir() -> Path:
    global _resolved
    override = os.environ.get("PREDICTEYE_DATA")
    if override:
        path = Path(override)
        path.mkdir(parents=True, exist_ok=True)
        return path
    if _resolved is None:
        candidates = _candidates()
        _resolved = next((c for c in candidates if _writable(c)), candidates[-1])
        _resolved.mkdir(parents=True, exist_ok=True)
    return _resolved


def reset_cache() -> None:
    """Só para testes."""
    global _resolved
    _resolved = None


def logs_dir() -> Path:
    path = data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_file() -> Path:
    return data_dir() / "config.json"
