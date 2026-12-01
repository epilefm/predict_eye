"""Iniciar com o Windows.

Duas formas, as duas configuradas por botões em Configurações:

1. **Abrir na bandeja ao entrar no Windows** (chave Run do usuário). Não precisa de senha nem de
   administrador. Serve para PCs que entram no Windows sozinhos (login automático).
2. **Coleta como serviço** (tarefa agendada "PredictEye Coleta"). Inicia 1 minuto depois que o PC
   liga, mesmo sem ninguém entrar no Windows. Roda com um usuário do Windows (o mesmo da
   autenticação do SQL Server), então precisa da senha dele e de permissão de administrador.

A tarefa é criada a partir de um XML, e não com as opções padrão do schtasks. As opções padrão
encerram a tarefa depois de 3 dias, não a iniciam na bateria e dão prioridade baixa ao processo.
Para uma coleta 24 h, isso seria uma falha silenciosa no 3º dia.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from .config import protect, unprotect
from .paths import app_root
from .winutil import ElevationCancelled, run_elevated, run_hidden, self_command

TASK_NAME = "PredictEye Coleta"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "PredictEye"
_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


# -- 1. abrir na bandeja ao entrar no Windows -----------------------------------------

def login_start_command() -> str:
    import subprocess

    return subprocess.list2cmdline(self_command("--bandeja"))


def get_login_start(key: str = RUN_KEY, value: str = RUN_VALUE) -> str | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            data, _ = winreg.QueryValueEx(k, value)
            return str(data)
    except OSError:
        return None


def set_login_start(enabled: bool, key: str = RUN_KEY, value: str = RUN_VALUE) -> None:
    import winreg

    if enabled:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
            winreg.SetValueEx(k, value, 0, winreg.REG_SZ, login_start_command())
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, value)
        except FileNotFoundError:
            pass


def login_start_is_current(key: str = RUN_KEY, value: str = RUN_VALUE) -> bool:
    """A entrada existe e aponta para ESTE app (e não para uma pasta antiga, por exemplo)."""
    cur = get_login_start(key, value)
    return cur is not None and os.path.normcase(cur) == os.path.normcase(login_start_command())


# -- 2. coleta como serviço (tarefa agendada) ------------------------------------------

@dataclass
class TaskStatus:
    exists: bool = False
    trigger: str = ""          # "boot" | "logon" | "other"
    user: str = ""
    command: str = ""
    points_here: bool = False  # a tarefa abre ESTE app (e não uma instalação antiga)
    error: str = ""

    def describe(self) -> str:
        if self.error:
            return f"Não foi possível consultar a tarefa do Windows: {self.error}"
        if not self.exists:
            return "Desativada. A coleta só roda enquanto o app estiver aberto (ou na bandeja)."
        when = {"boot": "1 minuto depois que o PC liga, mesmo sem ninguém entrar no Windows",
                "logon": "quando o usuário entra no Windows"}.get(self.trigger, "por um gatilho personalizado")
        text = f"Ativada: inicia {when}, com o usuário {self.user or '?'}."
        if not self.points_here:
            text += (" ATENÇÃO: a tarefa aponta para outro local do programa "
                     f"({self.command}). Desative e ative de novo para corrigir.")
        return text


def default_task_user() -> str:
    domain = os.environ.get("USERDOMAIN", "")
    user = os.environ.get("USERNAME", "")
    return f"{domain}\\{user}" if domain and user else user


def _strip_decl(xml_text: str) -> str:
    return re.sub(r"^\s*<\?xml[^>]*\?>", "", xml_text, count=1)


def parse_task_xml(xml_text: str) -> TaskStatus:
    root = ET.fromstring(_strip_decl(xml_text))
    st = TaskStatus(exists=True)
    triggers = root.find("t:Triggers", _NS)
    if triggers is not None and len(triggers):
        tag = triggers[0].tag.split("}")[-1]
        st.trigger = {"BootTrigger": "boot", "LogonTrigger": "logon"}.get(tag, "other")
    st.user = (root.findtext("t:Principals/t:Principal/t:UserId", "", _NS) or "").strip()
    command = (root.findtext("t:Actions/t:Exec/t:Command", "", _NS) or "").strip().strip('"')
    st.command = command
    expected = self_command()[0]
    st.points_here = bool(command) and os.path.normcase(os.path.abspath(command)) == \
        os.path.normcase(os.path.abspath(expected))
    return st


def query_task(name: str = TASK_NAME) -> TaskStatus:
    try:
        code, out = run_hidden(["schtasks", "/Query", "/TN", name, "/XML", "ONE"], timeout=20)
    except (OSError, TimeoutError) as exc:
        return TaskStatus(error=str(exc))
    if code != 0:
        low = out.lower()
        if "negado" in low or "denied" in low:
            return TaskStatus(error="acesso negado (abra o app como administrador para ver)")
        return TaskStatus(exists=False)  # "o sistema não pode encontrar o arquivo especificado"
    try:
        return parse_task_xml(out)
    except ET.ParseError as exc:
        return TaskStatus(exists=True, error=f"resposta inesperada do Windows ({exc})")


def build_task_xml(user: str) -> str:
    """XML da tarefa. Sem senha: ela vai separada para o schtasks (o Windows a guarda cifrada)."""
    cmd = self_command("--servico")
    exe, args = cmd[0], cmd[1:]
    import subprocess

    arguments = subprocess.list2cmdline(args)
    workdir = str(app_root())
    e = escape
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Predict Eye: lê os módulos WYES, grava no banco e executa os agendamentos (24 h).</Description>
    <SecurityDescriptor>D:(A;;FA;;;BA)(A;;FA;;;SY)(A;;FR;;;AU)</SecurityDescriptor>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
      <Delay>PT1M</Delay>
    </BootTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{e(user)}</UserId>
      <LogonType>Password</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>999</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{e(exe)}</Command>
      <Arguments>{e(arguments)}</Arguments>
      <WorkingDirectory>{e(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def explain_schtasks_error(out: str) -> str:
    low = out.lower()
    if "1327" in low or "restri" in low or "blank" in low or "em branco" in low:
        return ("O Windows não deixa uma conta SEM SENHA rodar tarefas sem ninguém logado. Defina uma senha para "
                "esse usuário, ou use a opção 'Abrir o Predict Eye ao entrar no Windows' com login automático.")
    if ("senha" in low and ("incorret" in low or "inválid" in low)) or "password is incorrect" in low or \
            "1326" in low or "user name or password" in low:
        return "Usuário ou senha do Windows incorretos. Confira e tente de novo."
    # pt-BR: "Não foi feito mapeamento entre os nomes de conta e as identificações de segurança."
    if "mapeamento" in low or "no mapping between account" in low or "1332" in low:
        return "Esse usuário não existe neste computador ou domínio. Use o formato DOMÍNIO\\usuário ou PC\\usuário."
    if "negado" in low or "denied" in low:
        return "Acesso negado. É preciso permissão de administrador neste computador."
    return out or "O Windows recusou o pedido sem explicar o motivo."


# Pedido ao processo elevado: vai num arquivo temporário cifrado (DPAPI) e é apagado na hora.
# O processo elevado monta o comando da tarefa sozinho; do pedido só usa usuário e senha.

def _request(action: str, user: str = "", password: str = "", timeout_s: float = 120) -> tuple[bool, str]:
    fd, req_name = tempfile.mkstemp(prefix="pe_tarefa_", suffix=".req")
    os.close(fd)
    req = Path(req_name)
    res = req.with_suffix(".res")
    try:
        req.write_text(protect(json.dumps({"action": action, "user": user, "password": password,
                                           "result": str(res), "created": time.time()})), encoding="utf-8")
        try:
            run_elevated(self_command("--tarefa", str(req)), timeout_s=timeout_s)
        except ElevationCancelled:
            return False, "A permissão de administrador foi recusada. Nada foi alterado."
        if not res.exists():
            return False, "O processo de administrador terminou sem resposta. Veja o log em Configurações."
        data = json.loads(res.read_text(encoding="utf-8"))
        return bool(data.get("ok")), str(data.get("message", ""))
    finally:
        for f in (req, res):
            try:
                f.unlink()
            except OSError:
                pass


def create_service_task(user: str, password: str) -> tuple[bool, str]:
    return _request("create", user, password)


def delete_service_task() -> tuple[bool, str]:
    return _request("delete")


def _helper_create(user: str, password: str) -> tuple[bool, str]:
    fd, xml_name = tempfile.mkstemp(prefix="pe_tarefa_", suffix=".xml")
    os.close(fd)
    xml_path = Path(xml_name)
    try:
        xml_path.write_text(build_task_xml(user), encoding="utf-16")
        code, out = run_hidden(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(xml_path),
                                "/RU", user, "/RP", password, "/F"], timeout=60)
        if code != 0:
            return False, explain_schtasks_error(out)
        code, out = run_hidden(["schtasks", "/Run", "/TN", TASK_NAME], timeout=30)
        if code != 0:
            return True, ("Tarefa criada, mas não foi possível iniciá-la agora (" + explain_schtasks_error(out) +
                          "). Ela inicia sozinha na próxima vez que o PC ligar.")
        return True, "Coleta como serviço ativada e iniciada."
    finally:
        try:
            xml_path.unlink()
        except OSError:
            pass


def _helper_delete() -> tuple[bool, str]:
    run_hidden(["schtasks", "/End", "/TN", TASK_NAME], timeout=30)
    code, out = run_hidden(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], timeout=30)
    if code != 0 and "não pode encontrar" not in out.lower() and "cannot find" not in out.lower():
        return False, explain_schtasks_error(out)
    return True, "Coleta como serviço desativada."


def run_task_helper(req_path: str) -> int:
    """Executado como administrador (`--tarefa <arquivo>`)."""
    import logging

    from .logsetup import setup_logging

    setup_logging("tarefa")
    log = logging.getLogger("predicteye.tarefa")
    req = Path(req_path)
    try:
        data = json.loads(unprotect(req.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        log.error("Pedido inválido: %s", exc)
        return 3
    finally:
        try:
            req.unlink()
        except OSError:
            pass
    result = Path(data.get("result", ""))
    if result.suffix != ".res" or result.parent != req.parent or time.time() - float(data.get("created", 0)) > 300:
        log.error("Pedido recusado (local ou validade).")
        return 3
    try:
        if data.get("action") == "create":
            ok, msg = _helper_create(str(data.get("user", "")), str(data.get("password", "")))
        elif data.get("action") == "delete":
            ok, msg = _helper_delete()
        else:
            ok, msg = False, "Ação desconhecida."
    except Exception as exc:  # noqa: BLE001 - qualquer falha precisa voltar como mensagem
        log.exception("Falha na tarefa")
        ok, msg = False, str(exc)
    log.info("Tarefa %s: %s %s", data.get("action"), "ok" if ok else "falhou", msg)
    result.write_text(json.dumps({"ok": ok, "message": msg}), encoding="utf-8")
    return 0 if ok else 1
