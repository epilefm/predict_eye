"""Funções do Windows usadas pelo executável: console, elevação (UAC), barra de tarefas."""

from __future__ import annotations

import ctypes
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

from .paths import app_root, is_frozen

APP_USER_MODEL_ID = "PredictEye.App"
CREATE_NO_WINDOW = 0x08000000
ERROR_CANCELLED = 1223


class ElevationCancelled(Exception):
    """O usuário recusou o pedido de permissão de administrador."""


def set_app_user_model_id() -> None:
    """Agrupa as janelas sob o ícone do Predict Eye na barra de tarefas (e não sob o do Python)."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass


def attach_parent_console() -> bool:
    """O .exe não tem console. Quando roda pelo Prompt de Comando, escreve a saída nele."""
    if sys.stdout is not None:
        return True
    try:
        if not ctypes.windll.kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
            return False
        out = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)  # noqa: SIM115
    except (AttributeError, OSError):
        return False
    sys.stdout = out
    sys.stderr = out
    return True


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def self_command(*args: str) -> list[str]:
    """Comando que abre este mesmo app (o .exe; ou pythonw + PredictEye.pyw no código-fonte)."""
    if is_frozen():
        return [sys.executable, *args]
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return [str(pythonw if pythonw.exists() else exe), str(app_root() / "PredictEye.pyw"), *args]


def run_hidden(args: list[str], timeout: float = 30) -> tuple[int, str]:
    """Roda um programa de console sem abrir janela e devolve (código de saída, texto)."""
    proc = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW)
    raw = (proc.stdout or b"") + (proc.stderr or b"")
    for enc in ("oem", "mbcs", "utf-8"):
        try:
            return proc.returncode, raw.decode(enc).strip()
        except (LookupError, UnicodeDecodeError):
            continue
    return proc.returncode, raw.decode("latin-1").strip()


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", ctypes.c_ulong),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def run_elevated(args: list[str], timeout_s: float = 120) -> int:
    """Roda `args` como administrador (mostra o aviso do UAC), espera terminar e devolve o código de saída."""
    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SEE_MASK_NOASYNC = 0x00000100
    SW_HIDE = 0
    WAIT_TIMEOUT = 0x102
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = args[0]
    info.lpParameters = subprocess.list2cmdline(args[1:])
    info.lpDirectory = str(Path(args[0]).parent)
    info.nShow = SW_HIDE
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.GetLastError()
        if err == ERROR_CANCELLED:
            raise ElevationCancelled("A permissão de administrador foi recusada.")
        raise OSError(err, f"Não foi possível pedir permissão de administrador (erro {err}).")
    if not info.hProcess:
        raise OSError("O Windows não devolveu o processo elevado.")
    try:
        if kernel32.WaitForSingleObject(info.hProcess, int(timeout_s * 1000)) == WAIT_TIMEOUT:
            raise TimeoutError("A operação como administrador demorou demais.")
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)
