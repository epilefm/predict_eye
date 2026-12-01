"""Modo serviço em processo separado: coleta sem janela e encerra limpo."""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from predicteye.config import DbConfig, LocalConfig
from predicteye.db.database import ensure_schema, make_engine
from predicteye.db.repo import Repository
from predicteye.device.simulator import WyesSimulator
from predicteye.model import Equipment, Line, Master, Settings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="sinais do Windows")
def test_service_collects_and_stops_cleanly(tmp_path):
    data = tmp_path / "dados"
    data.mkdir()
    cfg = LocalConfig(db=DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "svc.db")), configured=True)
    cfg.save(data / "config.json")
    db = make_engine(cfg.db)
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings(poll_interval_s=1, store_interval_s=10))
    sim = WyesSimulator({1: 1000, 2: 500}, seed=9).start()
    try:
        pid = repo.list_profiles()[0][0]
        mid = repo.save_master(Master(name="M", host="127.0.0.1", port=sim.port, profile_id=pid, timeout_ms=300))
        line = repo.save_line(Line(name="L"))
        e1 = repo.save_equipment(Equipment(name="E1", line_id=line, master_id=mid, slave_no=1))
        env = dict(os.environ, PREDICTEYE_DATA=str(data), PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen([sys.executable, "-m", "predicteye", "--servico"], cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        try:
            deadline = time.time() + 30
            state = None
            while time.time() < deadline:
                snap = repo.live_snapshot()
                state = (snap["equipment"].get(e1) or {}).get("state")
                if state == "on":
                    break
                time.sleep(0.5)
            assert state == "on", "o serviço não publicou o estado ao vivo"
            info = repo.lease_info()
            assert info and info["mode"] == "service" and info["age_s"] < 30
            proc.send_signal(signal.CTRL_BREAK_EVENT)
            out, _ = proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()
        text = out.decode("utf-8", errors="ignore")
        assert "encerrado" in text.lower(), text[-2000:]
        assert repo.lease_info()["age_s"] > 30  # trava liberada: outro coletor pode assumir na hora
        assert (data / "logs" / "servico.log").exists()
    finally:
        sim.stop()
        db.dispose()
