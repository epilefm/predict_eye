"""Executável e instalação: pasta de dados, ícone, iniciar com o Windows, verificação."""

from __future__ import annotations

import struct
import sys
import xml.etree.ElementTree as ET

import pytest

from predicteye import autostart, paths, winutil


@pytest.fixture
def fresh_paths(monkeypatch, tmp_path):
    monkeypatch.delenv("PREDICTEYE_DATA", raising=False)
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "ProgramData"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    paths.reset_cache()
    yield tmp_path
    paths.reset_cache()


def _fake_exe(monkeypatch, folder):
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / "PredictEye.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    return exe


def test_installed_exe_always_uses_programdata(monkeypatch, fresh_paths):
    """Mesmo com a pasta do programa gravável (aberto como administrador), não cria 'dados' ao lado."""
    app = fresh_paths / "Program Files" / "Predict Eye"
    _fake_exe(monkeypatch, app)
    assert paths.data_dir() == fresh_paths / "ProgramData" / "PredictEye"
    assert not (app / "dados").exists()


def test_portable_copy_keeps_data_next_to_exe(monkeypatch, fresh_paths):
    app = fresh_paths / "pendrive" / "PredictEye"
    _fake_exe(monkeypatch, app)
    (app / "dados").mkdir()
    assert paths.data_dir() == app / "dados"


def test_portable_marker_file(monkeypatch, fresh_paths):
    app = fresh_paths / "copia"
    _fake_exe(monkeypatch, app)
    (app / paths.PORTABLE_MARKER).write_text("", encoding="utf-8")
    assert paths.data_dir() == app / "dados"


def test_programdata_not_writable_falls_back_to_localappdata(monkeypatch, fresh_paths):
    _fake_exe(monkeypatch, fresh_paths / "pf")
    blocked = fresh_paths / "ProgramData" / "PredictEye"
    real = paths._writable
    monkeypatch.setattr(paths, "_writable", lambda p: False if p == blocked else real(p))
    assert paths.data_dir() == fresh_paths / "Local" / "PredictEye"


def test_env_override_wins(monkeypatch, fresh_paths):
    monkeypatch.setenv("PREDICTEYE_DATA", str(fresh_paths / "x"))
    assert paths.data_dir() == fresh_paths / "x"


def test_self_command_frozen_and_source(monkeypatch, tmp_path):
    cmd = winutil.self_command("--servico")
    assert cmd[-1] == "--servico" and cmd[-2].endswith("PredictEye.pyw")
    assert cmd[0].lower().endswith(("pythonw.exe", "python.exe"))
    exe = _fake_exe(monkeypatch, tmp_path / "app")
    assert winutil.self_command("--bandeja") == [str(exe), "--bandeja"]


# -- ícone ----------------------------------------------------------------------------

def test_ico_file_is_valid(qapp_offscreen, tmp_path):
    from predicteye.ui import brand

    data = brand.write_ico(tmp_path / "x.ico").read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind, count) == (0, 1, len(brand.ICO_SIZES))
    seen = []
    for i in range(count):
        w, h, _c, _r, planes, bpp, size, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
        assert planes == 1 and bpp == 32
        assert offset + size <= len(data)
        blob = data[offset:offset + size]
        dim = w or 256
        if blob.startswith(b"\x89PNG"):
            assert dim >= 128
        else:
            hdr_size, bw, bh = struct.unpack_from("<Iii", blob, 0)
            assert hdr_size == 40 and bw == dim and bh == dim * 2
            assert size == 40 + dim * dim * 4 + ((dim + 31) // 32) * 4 * dim
        seen.append(dim)
    assert seen == list(brand.ICO_SIZES)
    # Qt consegue ler o arquivo de volta
    from PySide6.QtGui import QIcon

    assert not QIcon(str(tmp_path / "x.ico")).isNull()


def test_mark_has_content_at_every_size(qapp_offscreen):
    from predicteye.ui import brand

    for size in brand.ICO_SIZES:
        img = brand.mark_image(size)
        center = img.pixelColor(size // 2, size // 2)
        corner = img.pixelColor(0, 0)
        assert center.alpha() == 255, size
        assert corner.alpha() < 255, size  # cantos arredondados transparentes
    alert = brand.mark_image(32, alert=True).pixelColor(26, 6)
    assert alert.red() > 150 and alert.green() < 100


# -- iniciar com o Windows -------------------------------------------------------------

def test_task_xml_has_no_time_limit_and_runs_on_battery(monkeypatch, tmp_path):
    exe = _fake_exe(monkeypatch, tmp_path / "Program Files" / "Predict Eye")
    xml = autostart.build_task_xml("FABRICA\\operador & cia")
    root = ET.fromstring(autostart._strip_decl(xml))
    ns = autostart._NS
    assert root.findtext("t:Settings/t:ExecutionTimeLimit", None, ns) == "PT0S"
    assert root.findtext("t:Settings/t:DisallowStartIfOnBatteries", None, ns) == "false"
    assert root.findtext("t:Settings/t:StopIfGoingOnBatteries", None, ns) == "false"
    assert root.findtext("t:Settings/t:MultipleInstancesPolicy", None, ns) == "IgnoreNew"
    assert root.findtext("t:Triggers/t:BootTrigger/t:Delay", None, ns) == "PT1M"
    assert root.findtext("t:Principals/t:Principal/t:UserId", None, ns) == "FABRICA\\operador & cia"
    assert root.findtext("t:Principals/t:Principal/t:LogonType", None, ns) == "Password"
    assert root.findtext("t:Actions/t:Exec/t:Command", None, ns) == str(exe)
    assert root.findtext("t:Actions/t:Exec/t:Arguments", None, ns) == "--servico"
    assert "senha" not in xml.lower() and "password>" not in xml.lower()
    st = autostart.parse_task_xml(xml)
    assert st.exists and st.trigger == "boot" and st.points_here
    assert "1 minuto depois que o PC liga" in st.describe()


def test_task_pointing_to_old_folder_is_flagged(monkeypatch, tmp_path):
    _fake_exe(monkeypatch, tmp_path / "antigo")
    xml = autostart.build_task_xml("PC\\u")
    _fake_exe(monkeypatch, tmp_path / "novo")
    st = autostart.parse_task_xml(xml)
    assert not st.points_here
    assert "outro local" in st.describe()


def test_task_xml_is_accepted_by_windows_parser(tmp_path):
    """schtasks valida o XML sem criar nada: um XML inválido falharia aqui e não na fábrica."""
    if sys.platform != "win32":
        pytest.skip("Windows")
    xml_path = tmp_path / "t.xml"
    xml_path.write_text(autostart.build_task_xml(autostart.default_task_user()), encoding="utf-16")
    ET.fromstring(autostart._strip_decl(xml_path.read_text(encoding="utf-16")))
    assert xml_path.read_bytes()[:2] == b"\xff\xfe"  # UTF-16 com BOM, como o schtasks exige


@pytest.mark.parametrize("out,expected", [
    ("ERRO: Falha de logon: restrição da conta de usuário. (1327)", "SEM SENHA"),
    ("ERROR: The user name or password is incorrect.", "incorretos"),
    ("ERRO: Nome de usuário ou senha incorretos.", "incorretos"),
    ("ERRO: Acesso negado.", "administrador"),
    ("ERROR: No mapping between account names and security IDs was done.", "não existe"),
    # texto real do Windows 11 pt-BR (capturado do schtasks)
    ("ERRO: Não foi feito mapeamento entre os nomes de conta e as identificações de segurança.\r\r\n"
     "(18,8):UserId:", "não existe"),
    ("ERRO: Falha de logon: restrição de conta de usuário. Os possíveis motivos são senhas em branco não "
     "permitidas, restrições de horário de entrada ou imposição de diretiva.", "SEM SENHA"),
    ("ERRO: O nome de usuário ou a senha está incorreto.", "incorretos"),
    ("algo novo", "algo novo"),
])
def test_schtasks_errors_are_translated(out, expected):
    assert expected in autostart.explain_schtasks_error(out)


def test_query_missing_task_reports_disabled():
    if sys.platform != "win32":
        pytest.skip("Windows")
    st = autostart.query_task("PredictEye Teste Que Nao Existe 7f3a")
    assert not st.exists and not st.error
    assert st.describe().startswith("Desativada")


def test_login_start_roundtrip_on_test_key():
    if sys.platform != "win32":
        pytest.skip("Windows")
    import winreg

    key = r"Software\PredictEyeTeste\Run"
    try:
        assert autostart.get_login_start(key) is None
        autostart.set_login_start(True, key)
        value = autostart.get_login_start(key)
        assert value is not None and value.endswith("--bandeja")
        assert autostart.login_start_is_current(key)
        autostart.set_login_start(False, key)
        autostart.set_login_start(False, key)  # desligar de novo não dá erro
        assert autostart.get_login_start(key) is None
    finally:
        for sub in (r"Software\PredictEyeTeste\Run", r"Software\PredictEyeTeste"):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
            except OSError:
                pass


def test_task_helper_rejects_tampered_request(tmp_path, monkeypatch):
    """O processo de administrador só aceita pedidos cifrados, recentes e com resposta na mesma pasta."""
    import json
    import time

    from predicteye.config import protect

    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados"))
    calls = []
    monkeypatch.setattr(autostart, "_helper_create", lambda u, p: calls.append((u, p)) or (True, "ok"))

    def make(**over):
        req = tmp_path / f"r{len(list(tmp_path.iterdir()))}.req"
        data = {"action": "create", "user": "PC\\u", "password": "x", "result": str(req.with_suffix(".res")),
                "created": time.time()}
        data.update(over)
        req.write_text(protect(json.dumps(data)), encoding="utf-8")
        return req

    plain = tmp_path / "p.req"
    plain.write_text('{"action": "create"}', encoding="utf-8")
    assert autostart.run_task_helper(str(plain)) == 3 and not plain.exists()
    assert autostart.run_task_helper(str(make(result=str(tmp_path.parent / "fora.res")))) == 3
    assert autostart.run_task_helper(str(make(created=time.time() - 3600))) == 3
    assert calls == []
    req = make()
    assert autostart.run_task_helper(str(req)) == 0
    assert calls == [("PC\\u", "x")] and not req.exists()
    assert json.loads(req.with_suffix(".res").read_text(encoding="utf-8"))["ok"] is True


def test_elevation_cancel_is_reported(monkeypatch):
    def cancelled(*_a, **_k):
        raise winutil.ElevationCancelled("x")

    monkeypatch.setattr(autostart, "run_elevated", cancelled)
    ok, msg = autostart.create_service_task("PC\\u", "senha")
    assert not ok and "recusada" in msg


# -- verificação da instalação ---------------------------------------------------------

def test_selfcheck_passes_here(monkeypatch, tmp_path, qapp_offscreen):
    from predicteye.selfcheck import run_checks

    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path))
    rep = run_checks()
    assert rep.failed == 0, rep.text()
    text = rep.text()
    assert "[ OK ] Módulos do programa" in text
    assert "[ OK ] Rede / Modbus local" in text


def test_selfcheck_from_gui_skips_pixmaps(monkeypatch, tmp_path):
    from predicteye.selfcheck import run_checks

    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path))
    rep = run_checks(gui_running=True)
    assert "em uso" in rep.text() and rep.failed == 0


def test_cli_version_and_selfcheck_exit_codes(tmp_path):
    import os
    import subprocess

    env = dict(os.environ, PREDICTEYE_DATA=str(tmp_path), QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-m", "predicteye", "--versao"], capture_output=True, text=True,
                         env=env, timeout=60)
    assert out.returncode == 0 and "Predict Eye" in out.stdout
    out = subprocess.run([sys.executable, "-m", "predicteye", "--verificar"], capture_output=True, text=True,
                         env=env, timeout=120, encoding="utf-8", errors="replace")
    assert out.returncode == 0, out.stdout
    assert (tmp_path / "logs" / "verificacao.txt").exists()


def test_task_xml_registers_on_this_windows(monkeypatch):
    """Registra no Agendador de verdade uma variante do nosso XML (sem senha e com data no futuro, para não
    precisar de administrador nem rodar), lê de volta pelo query_task e apaga. Valida as configurações
    (sem limite de 3 dias, bateria, reinício em falha) contra o próprio Windows."""
    if sys.platform != "win32":
        pytest.skip("Windows")
    import tempfile
    from pathlib import Path

    name = "PredictEye Teste XML 7f3a"
    xml = autostart.build_task_xml(autostart.default_task_user())
    xml = xml.replace("<LogonType>Password</LogonType>", "<LogonType>InteractiveToken</LogonType>")
    xml = xml.replace("""<BootTrigger>
      <Enabled>true</Enabled>
      <Delay>PT1M</Delay>
    </BootTrigger>""", "<TimeTrigger><StartBoundary>2099-01-01T03:00:00</StartBoundary><Enabled>false</Enabled></TimeTrigger>")
    xml = xml.replace("<SecurityDescriptor>D:(A;;FA;;;BA)(A;;FA;;;SY)(A;;FR;;;AU)</SecurityDescriptor>", "")
    fd, path = tempfile.mkstemp(suffix=".xml")
    import os

    os.close(fd)
    Path(path).write_text(xml, encoding="utf-16")
    try:
        code, out = winutil.run_hidden(["schtasks", "/Create", "/TN", name, "/XML", path, "/F"])
        if code != 0 and ("negado" in out.lower() or "denied" in out.lower()):
            pytest.skip("sem permissão para criar tarefas neste usuário")
        assert code == 0, out
        st = autostart.query_task(name)
        assert st.exists and st.points_here and st.trigger == "other", st
        code, raw = winutil.run_hidden(["schtasks", "/Query", "/TN", name, "/XML", "ONE"])
        root = ET.fromstring(autostart._strip_decl(raw))
        ns = autostart._NS
        assert root.findtext("t:Settings/t:ExecutionTimeLimit", None, ns) == "PT0S"
        assert root.findtext("t:Settings/t:DisallowStartIfOnBatteries", None, ns) == "false"
        assert root.findtext("t:Settings/t:RestartOnFailure/t:Count", None, ns) == "999"
    finally:
        winutil.run_hidden(["schtasks", "/Delete", "/TN", name, "/F"])
        Path(path).unlink(missing_ok=True)
    assert not autostart.query_task(name).exists


def test_service_task_request_end_to_end_without_uac(monkeypatch, tmp_path):
    """Caminho completo do botão 'Ativar' (pedido cifrado → processo `--tarefa` → schtasks → resposta),
    trocando só o aviso do UAC por um processo comum. Usa um usuário que não existe: nada é criado e
    nenhuma conta real recebe tentativa de senha (sem risco de bloqueio)."""
    if sys.platform != "win32":
        pytest.skip("Windows")
    import os
    import subprocess

    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path))
    before = autostart.query_task()

    def plain_run(args, timeout_s=120):
        env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return subprocess.run(args, env=env, timeout=timeout_s).returncode

    monkeypatch.setattr(autostart, "run_elevated", plain_run)
    ok, msg = autostart.create_service_task("PredictEyeUsuarioInexistente7f3a", "senha-qualquer")
    assert not ok
    assert ("não existe" in msg) or ("administrador" in msg), msg
    assert autostart.query_task().exists == before.exists
    assert not list(tmp_path.parent.glob("pe_tarefa_*.req"))
