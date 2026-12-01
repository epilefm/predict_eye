"""Configuração local (só o que precisa existir antes de abrir o banco).

Todo o resto (intervalos, alarmes, tarifa...) fica no banco, para que o app
e o serviço de coleta usem exatamente os mesmos valores.

A senha do SQL Server é cifrada com a DPAPI do Windows (escopo da máquina),
assim não fica em texto puro no disco e o serviço consegue ler mesmo rodando
com outro usuário do Windows.
"""

from __future__ import annotations

import base64
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .paths import config_file, data_dir


@dataclass
class DbConfig:
    backend: str = "sqlite"            # "sqlite" ou "mssql"
    sqlite_path: str = ""              # vazio = dados/predicteye.db
    server: str = "localhost\\SQLEXPRESS"
    database: str = "PredictEye"
    auth: str = "windows"              # "windows" ou "sql"
    username: str = ""
    password_enc: str = ""             # cifrada (DPAPI) — use get_password()/set_password()
    driver: str = ""                   # vazio = escolher o melhor instalado
    encrypt: bool = False
    trust_server_certificate: bool = True
    login_timeout_s: int = 5

    def get_password(self) -> str:
        return unprotect(self.password_enc)

    def set_password(self, value: str) -> None:
        self.password_enc = protect(value) if value else ""

    def resolved_sqlite_path(self) -> Path:
        return Path(self.sqlite_path) if self.sqlite_path else data_dir() / "predicteye.db"

    def describe(self) -> str:
        if self.backend == "sqlite":
            return f"Arquivo local {self.resolved_sqlite_path()}"
        return f"SQL Server {self.server} · banco {self.database}"


@dataclass
class LocalConfig:
    db: DbConfig = field(default_factory=DbConfig)
    configured: bool = False
    close_to_tray: bool = True
    window_geometry: str = ""

    @classmethod
    def load(cls, path: Path | None = None) -> "LocalConfig":
        path = path or config_file()
        if not path.exists():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Arquivo corrompido: guarda uma cópia e começa do padrão.
            try:
                path.rename(path.with_suffix(".corrompido.json"))
            except OSError:
                pass
            return cls()
        db_fields = DbConfig.__dataclass_fields__.keys()
        db = DbConfig(**{k: v for k, v in (raw.get("db") or {}).items() if k in db_fields})
        top = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__ and k != "db"}
        return cls(db=db, **top)

    def save(self, path: Path | None = None) -> None:
        path = path or config_file()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)  # gravação atômica: nunca deixa o arquivo pela metade


# ---------------------------------------------------------------------------
# DPAPI (Windows). Em outros sistemas, apenas base64 (não é segurança real).
# ---------------------------------------------------------------------------

_PREFIX_DPAPI = "dpapi:"
_PREFIX_B64 = "b64:"


def protect(text: str) -> str:
    data = text.encode("utf-8")
    if sys.platform.startswith("win"):
        try:
            return _PREFIX_DPAPI + base64.b64encode(_dpapi(data, encrypt=True)).decode("ascii")
        except OSError:
            pass
    return _PREFIX_B64 + base64.b64encode(data).decode("ascii")


def unprotect(token: str) -> str:
    if not token:
        return ""
    try:
        if token.startswith(_PREFIX_DPAPI):
            return _dpapi(base64.b64decode(token[len(_PREFIX_DPAPI):]), encrypt=False).decode("utf-8")
        if token.startswith(_PREFIX_B64):
            return base64.b64decode(token[len(_PREFIX_B64):]).decode("utf-8")
    except (OSError, ValueError):
        return ""
    return ""


def _dpapi(data: bytes, encrypt: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = BLOB()
    CRYPTPROTECT_UI_FORBIDDEN = 0x01
    CRYPTPROTECT_LOCAL_MACHINE = 0x04
    flags = CRYPTPROTECT_UI_FORBIDDEN | CRYPTPROTECT_LOCAL_MACHINE
    if encrypt:
        ok = crypt32.CryptProtectData(ctypes.byref(blob_in), None, None, None, None, flags, ctypes.byref(blob_out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, flags, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI falhou")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)
