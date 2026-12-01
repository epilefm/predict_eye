"""Modo demonstração: simuladores Modbus locais + banco de teste com histórico.

Permite ver e treinar o app inteiro sem tocar em nenhum equipamento real.
"""

from __future__ import annotations

import logging
import math
import random
import socket
from datetime import datetime, time, timedelta

from sqlalchemy import func, insert, select

from .config import DbConfig, LocalConfig
from .db import schema as s
from .db.repo import Repository
from .device.simulator import WyesSimulator
from .model import Equipment, Line, Master, Rule, Schedule, Target
from .paths import data_dir

log = logging.getLogger(__name__)

LINE1 = [("Impressora de pasta", 1800), ("Insersora 01", 3200), ("Insersora 02", 3100), ("Forno de refusão", 9500),
         ("AOI", 900), ("Esteira de entrada", 400), ("Esteira de saída", 400), ("Estufa de cura", 5200),
         ("Compressor de ar", 7500), ("Exaustor", 1500), ("Ar-condicionado sala SMT", 6000),
         ("Testador ICT", 1200)]
LINE2 = [("Parafusadeira 01", 600), ("Parafusadeira 02", 600), ("Testador funcional", 1500), ("Seladora", 2400),
         ("Embaladora", 3000), ("Etiquetadora", 300), ("Iluminação da linha", 1100), ("Bancada de retrabalho", 800)]

DEMO_PORTS = (15020, 15021)


def demo_config() -> LocalConfig:
    cfg = LocalConfig()
    path = data_dir() / "demo" / "demo.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    cfg.db = DbConfig(backend="sqlite", sqlite_path=str(path))
    cfg.configured = True
    cfg.close_to_tray = False
    return cfg


def _free(port: int) -> int:
    with socket.socket() as sk:
        try:
            sk.bind(("127.0.0.1", port))
            return port
        except OSError:
            sk.bind(("127.0.0.1", 0))
            return sk.getsockname()[1]


def start_simulators() -> list[WyesSimulator]:
    p1, p2 = _free(DEMO_PORTS[0]), _free(DEMO_PORTS[1])
    # Linha 01: slaves 1–11 existem (o 12 está cadastrado, mas "desligado da rede").
    sim1 = WyesSimulator({i + 1: w for i, (_, w) in enumerate(LINE1[:11])}, port=p1, framing="tcp", seed=11)
    sim1.slaves[4].overheat = True  # forno: demonstra alarme de temperatura
    sim1.slaves[4].temp_c = 79.0
    # Linha 02 fala RTU sobre TCP (como um ezTCP em modo transparente).
    sim2 = WyesSimulator({i + 1: w for i, (_, w) in enumerate(LINE2)}, port=p2, framing="rtu", seed=22)
    sim2.slaves[7].relay_on = False
    sim2._set_relay_memory(sim2.slaves[7])
    sim1.start()
    sim2.start()
    return [sim1, sim2]


def seed(repo: Repository, sims: list[WyesSimulator]) -> None:
    masters = repo.list_masters()
    if masters:
        # Atualiza as portas caso as padrão estejam ocupadas nesta execução.
        for m, sim in zip(sorted(masters, key=lambda x: x.id), sims):
            if m.port != sim.port:
                m.port = sim.port
                repo.save_master(m)
        return
    log.info("Criando dados de demonstração…")
    pid = repo.list_profiles()[0][0]
    l1 = repo.save_line(Line(name="Linha 01 — SMT", description="Montagem de placas", sort_order=1))
    l2 = repo.save_line(Line(name="Linha 02 — Montagem final", description="Montagem e embalagem", sort_order=2))
    m1 = repo.save_master(Master(name="Master Linha 01", host="127.0.0.1", port=sims[0].port, protocol="tcp",
                                 profile_id=pid, timeout_ms=500))
    m2 = repo.save_master(Master(name="Master Linha 02", host="127.0.0.1", port=sims[1].port, protocol="rtu",
                                 profile_id=pid, timeout_ms=500))
    eq_ids = []
    for i, (name, _) in enumerate(LINE1, 1):
        eq = Equipment(name=name, line_id=l1, master_id=m1, slave_no=i, sort_order=i,
                       controllable=name != "Ar-condicionado sala SMT",
                       alarm_temp_c=60.0 if name == "Forno de refusão" else None)
        eq_ids.append(repo.save_equipment(eq))
    for i, (name, _) in enumerate(LINE2, 1):
        eq_ids.append(repo.save_equipment(Equipment(name=name, line_id=l2, master_id=m2, slave_no=i, sort_order=i)))
    repo.save_schedule(Schedule(
        name="Fim de expediente — Linha 01", targets=[Target("line", l1)],
        rules=[Rule(action="off", kind="weekly", at_time=time(18, 0), weekdays=0b0011111),
               Rule(action="on", kind="weekly", at_time=time(6, 30), weekdays=0b0011111)]))
    repo.save_schedule(Schedule(
        name="Parada de fim de semana — Linha 02", targets=[Target("line", l2)],
        rules=[Rule(action="off", kind="weekly", at_time=time(22, 0), weekdays=1 << 5),
               Rule(action="on", kind="weekly", at_time=time(5, 0), weekdays=1 << 0)]))
    comp = eq_ids[8]
    repo.save_schedule(Schedule(
        name="Purga do compressor", targets=[Target("equipment", comp)], enabled=True,
        rules=[Rule(action="off", kind="weekly", at_time=time(5, 0), weekdays=1 << 0, revert_after_min=180)]))
    # Potência atual de cada simulador: o Testador ICT (slave 12) está sem comunicação e a
    # Iluminação da linha (Linha 02, slave 7) começa desligada.
    present: list[float | None] = [w for _, w in LINE1[:11]] + [None]
    present += [0.0 if i == 6 else w for i, (_, w) in enumerate(LINE2)]
    _seed_history(repo, eq_ids, [w for _, w in LINE1 + LINE2], present)


def _seed_history(repo: Repository, eq_ids: list[int], nominal: list[float], present: list[float | None],
                  days: int = 60) -> None:
    """Histórico coerente com o que os simuladores mostram agora.

    Até 2 h atrás: perfil de turno (dias úteis 06–18 h, sábado de manhã). Das últimas horas até
    agora: leituras por minuto com a potência ATUAL de cada simulador, e o resumo horário dessas
    horas é a soma exata dessas leituras. Assim "Hoje", "Última hora", a tabela por equipamento e
    a tela ao vivo contam a mesma história.
    """
    rnd = random.Random(5)
    now = datetime.now().replace(second=0, microsecond=0)
    recent_from = now.replace(minute=0) - timedelta(hours=2)
    start = recent_from - timedelta(days=days)
    rows = []
    for eq_id, w in zip(eq_ids, nominal):
        h = start
        temp_base = rnd.uniform(30, 45)
        while h < recent_from:
            weekday = h.weekday()
            working = 6 <= h.hour < 18 and weekday < 5
            sat = weekday == 5 and 6 <= h.hour < 14
            factor = 0.85 + 0.15 * math.sin(h.hour / 3.0) if (working or sat) else rnd.uniform(0.0, 0.05)
            p = w * factor * rnd.uniform(0.9, 1.1)
            t = temp_base + (12 if factor > 0.5 else 0) + rnd.uniform(-2, 2)
            rows.append({"equipment_id": eq_id, "hour_start": h, "energy_wh": p, "power_sum_w": p * 720,
                         "power_n": 720, "power_max_w": p * 1.15, "temp_sum_c": t * 720, "temp_n": 720,
                         "temp_max_c": t + 3, "current_max_a": p / 200, "on_seconds": 3600 if factor > 0.5 else 0})
            h += timedelta(hours=1)
    # Horas recentes: por minuto, com a potência de agora (sem dados para quem está sem comunicação)
    minute_rows = []
    hourly: dict[tuple[int, datetime], dict] = {}
    for eq_id, w in zip(eq_ids, present):
        if w is None:
            continue
        # O forno do simulador está superaquecido (demonstra o alarme): o histórico recente acompanha
        temp = 78.0 if eq_id == eq_ids[3] else rnd.uniform(38, 48)
        ts = recent_from
        k = 0
        while ts < now:
            p = w * (0.8 + 0.2 * math.sin(k / 9.0 + eq_id)) * rnd.uniform(0.95, 1.05) if w else 0.0
            temp += rnd.uniform(-0.4, 0.4)
            minute_rows.append({"equipment_id": eq_id, "ts": ts, "voltage_v": 220 + rnd.uniform(-2, 2),
                                "current_a": p / 200, "power_w": p, "power_max_w": p * 1.05, "energy_wh": p / 60,
                                "energy_kwh": None, "temp_c": temp, "temp_max_c": temp + 0.5, "pf": 0.92,
                                "relay_on": bool(w), "samples": 12})
            hk = (eq_id, ts.replace(minute=0))
            agg = hourly.setdefault(hk, {"equipment_id": eq_id, "hour_start": hk[1], "energy_wh": 0.0,
                                         "power_sum_w": 0.0, "power_n": 0, "power_max_w": 0.0, "temp_sum_c": 0.0,
                                         "temp_n": 0, "temp_max_c": None, "current_max_a": 0.0, "on_seconds": 0})
            agg["energy_wh"] += p / 60
            agg["power_sum_w"] += p * 12
            agg["power_n"] += 12
            agg["power_max_w"] = max(agg["power_max_w"], p * 1.05)
            agg["temp_sum_c"] += temp * 12
            agg["temp_n"] += 12
            agg["temp_max_c"] = max(agg["temp_max_c"] or temp, temp + 0.5)
            agg["current_max_a"] = max(agg["current_max_a"], p / 200)
            agg["on_seconds"] += 60 if w else 0
            ts += timedelta(minutes=1)
            k += 1
    rows.extend(hourly.values())
    with repo.engine.begin() as conn:
        for i in range(0, len(rows), 2000):
            conn.execute(insert(s.energy_hour), rows[i : i + 2000])
        for i in range(0, len(minute_rows), 2000):
            conn.execute(insert(s.reading), minute_rows[i : i + 2000])
    ev = [
        ("info", "system", "Dados de demonstração criados."),
        ("warning", "offline", "Testador ICT (Linha 01 — SMT) parou de responder: Slave 12 não respondeu"),
        ("info", "command", "Seladora (Linha 02 — Montagem final): desligar — Desligado e confirmado (manual, demo)."),
    ]
    with repo.engine.begin() as conn:
        for lvl, kind, msg in ev:
            conn.execute(insert(s.event).values(ts=datetime.now() - timedelta(hours=1), level=lvl, kind=kind,
                                                message=msg, equipment_id=None, master_id=None))
