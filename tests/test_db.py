"""Banco: cadastro, validações, lote de gravação, relatórios e SQL do SQL Server."""

from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import mssql
from sqlalchemy.schema import CreateTable

from predicteye.config import DbConfig, LocalConfig, protect, unprotect
from predicteye.db import schema
from predicteye.db.database import ensure_schema, make_engine, odbc_connection_string, schema_ready
from predicteye.db.reports import Reports, bucket_expr, period_presets, truncate
from predicteye.db.repo import Repository, ValidationError
from predicteye.model import Equipment, Line, Master, Rule, Schedule, Settings, Target


@pytest.fixture()
def repo(tmp_path):
    cfg = DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "t.db"))
    eng = make_engine(cfg)
    ensure_schema(eng)
    ensure_schema(eng)  # idempotente
    yield Repository(eng)
    eng.dispose()


def make_topology(repo: Repository):
    l1 = repo.save_line(Line(name="Linha 01"))
    l2 = repo.save_line(Line(name="Linha 02"))
    pid = repo.list_profiles()[0][0]
    m1 = repo.save_master(Master(name="Master L1", host="192.168.0.10", port=502, profile_id=pid))
    e1 = repo.save_equipment(Equipment(name="Prensa", line_id=l1, master_id=m1, slave_no=1))
    e2 = repo.save_equipment(Equipment(name="Forno", line_id=l1, master_id=m1, slave_no=2))
    e3 = repo.save_equipment(Equipment(name="Esteira", line_id=l2, master_id=m1, slave_no=3))
    return l1, l2, m1, [e1, e2, e3]


def test_schema_and_defaults(repo):
    assert schema_ready(repo.engine)
    assert len(repo.list_profiles()) == 1
    st = repo.get_settings()
    assert st == Settings()
    st.poll_interval_s = 7
    rev = repo.config_rev()
    repo.save_settings(st)
    assert repo.get_settings().poll_interval_s == 7
    assert repo.config_rev() == rev + 1


def test_validations(repo):
    l1, l2, m1, eqs = make_topology(repo)
    with pytest.raises(ValidationError) as e:
        repo.save_master(Master(name="Outro", host="192.168.0.10", port=502))
    assert "já está cadastrado" in str(e.value)
    with pytest.raises(ValidationError):
        repo.save_master(Master(name="X", host="192.168.0", port=502))
    with pytest.raises(ValidationError):
        repo.save_master(Master(name="X", host="10.0.0.1", port=70000))
    with pytest.raises(ValidationError) as e:
        repo.save_equipment(Equipment(name="Dup", master_id=m1, slave_no=2))
    assert "Forno" in str(e.value)
    with pytest.raises(ValidationError):
        repo.save_line(Line(name="Linha 01"))
    with pytest.raises(ValidationError):
        repo.delete_line(l1)  # tem equipamentos
    with pytest.raises(ValidationError):
        repo.delete_master(m1)  # tem equipamentos
    st = Settings(store_interval_s=5, poll_interval_s=10)
    with pytest.raises(ValidationError):
        repo.save_settings(st)


def test_bulk_create_skips_existing(repo):
    l1, l2, m1, eqs = make_topology(repo)
    created = repo.bulk_create_equipment(m1, l2, [1, 2, 3, 4, 5])
    assert len(created) == 2
    names = sorted(e.name for e in repo.list_equipment())
    assert "Equipamento 04" in names and "Equipamento 05" in names


def test_schedule_roundtrip_and_delete_cascade(repo):
    l1, l2, m1, eqs = make_topology(repo)
    sc = Schedule(name="Fim de expediente", targets=[Target("line", l1), Target("equipment", eqs[2])],
                  rules=[Rule(action="off", kind="weekly", at_time=time(18, 0), weekdays=0b11111, revert_after_min=90),
                         Rule(action="on", kind="monthly", at_time=time(6, 30), month_days=[1, 32])],
                  valid_from=date(2026, 12, 1))
    sid = repo.save_schedule(sc)
    got = repo.list_schedules()[0]
    assert got.id == sid and got.rules[0].revert_after_min == 90 and got.rules[1].month_days == [1, 32]
    assert got.targets[1].id == eqs[2] and got.valid_from == date(2026, 12, 1)
    with pytest.raises(ValidationError):
        repo.save_schedule(Schedule(name="", rules=[], targets=[]))
    repo.add_pending_actions([{"equipment_id": eqs[2], "action": "on", "due_at": datetime.now(), "schedule_id": sid}])
    repo.delete_equipment(eqs[2])
    assert repo.list_pending_actions() == []
    assert all(t.id != eqs[2] for t in repo.list_schedules()[0].targets)


def test_command_queue_claim_once(repo):
    l1, l2, m1, eqs = make_topology(repo)
    cid = repo.insert_command(eqs[0], "off", "remote", "felipe")
    first = repo.claim_pending_commands()
    second = repo.claim_pending_commands()
    assert [c["id"] for c in first] == [cid] and second == []
    repo.finish_command(cid, True, "ok")
    assert repo.get_command(cid)["status"] == "ok"


def test_lease_exclusive(repo):
    ok1, _ = repo.acquire_lease("PC-A", 1, "tokA", "service", "1")
    ok2, holder = repo.acquire_lease("PC-B", 2, "tokB", "app", "1")
    assert ok1 and not ok2 and holder["host"] == "PC-A"
    assert repo.heartbeat("tokA") and not repo.heartbeat("tokB")
    repo.release_lease("tokA")
    ok3, _ = repo.acquire_lease("PC-B", 2, "tokB", "app", "1")
    assert ok3 and not repo.heartbeat("tokA")


def test_write_batch_energy_hour_is_additive_and_reports(repo):
    l1, l2, m1, eqs = make_topology(repo)
    h = datetime(2026, 11, 30, 10, 0)
    row = {"equipment_id": eqs[0], "hour_start": h, "energy_wh": 500.0, "power_sum_w": 3000.0, "power_n": 3,
           "power_max_w": 1200.0, "temp_sum_c": 120.0, "temp_n": 3, "temp_max_c": 41.0, "current_max_a": 5.0,
           "on_seconds": 1800}
    repo.write_batch([], [row], [], [], [], [])
    repo.write_batch([], [dict(row, energy_wh=250.0, power_max_w=900.0, temp_max_c=45.0)], [], [], [], [])
    repo.write_batch([], [dict(row, equipment_id=eqs[1], hour_start=h + timedelta(days=1), energy_wh=1000.0)],
                     [], [], [], [])
    rep = Reports(repo.engine)
    day = rep.timeseries("day", datetime(2026, 11, 30), datetime(2026, 12, 2), None)
    assert [round(b.energy_kwh, 3) for b in day] == [0.75, 1.0]
    assert day[0].power_max_w == 1200.0 and day[0].temp_max_c == 45.0
    only_e1 = rep.timeseries("hour", datetime(2026, 11, 30, 9), datetime(2026, 11, 30, 12), [eqs[0]])
    assert [round(b.energy_kwh, 2) for b in only_e1] == [0, 0.75, 0]
    week = rep.timeseries("week", datetime(2026, 11, 23), datetime(2026, 12, 14), None)
    assert [b.start.date() for b in week] == [date(2026, 11, 23), date(2026, 11, 30), date(2026, 12, 7)]
    assert round(week[1].energy_kwh, 2) == 1.75
    month = rep.timeseries("month", datetime(2026, 11, 1), datetime(2027, 1, 1), None)
    assert [round(b.energy_kwh, 2) for b in month] == [0.75, 1.0]
    totals = rep.by_equipment(datetime(2026, 11, 1), datetime(2027, 1, 1), None)
    assert [t.equipment_id for t in totals] == [eqs[1], eqs[0]]
    assert totals[1].on_hours == pytest.approx(1.0)
    assert rep.timeseries("day", datetime(2026, 11, 30), datetime(2026, 12, 1), []) [0].energy_kwh == 0


def test_minute_series_power(repo):
    l1, l2, m1, eqs = make_topology(repo)
    t = datetime(2026, 11, 30, 10, 0)
    readings = [{"equipment_id": e, "ts": t, "voltage_v": 220, "current_a": 4, "power_w": 1000.0,
                 "power_max_w": 1100, "energy_wh": 16.7, "energy_kwh": 5, "temp_c": 40, "temp_max_c": 41,
                 "pf": 0.9, "relay_on": True, "samples": 12} for e in eqs[:2]]
    repo.write_batch(readings, [], [], [], [], [])
    b = Reports(repo.engine).timeseries("minute", t, t + timedelta(minutes=2), None)
    assert b[0].power_avg_w == pytest.approx(2000.0) and b[0].energy_kwh == pytest.approx(0.0334)
    assert not b[1].has_data


def test_live_status_upsert(repo):
    l1, l2, m1, eqs = make_topology(repo)
    now = datetime.now().replace(microsecond=0)
    live = [{"equipment_id": eqs[0], "ts": now, "state": "on", "relay_on": True, "voltage_v": 220, "current_a": 1,
             "power_w": 200, "energy_kwh": 3, "temp_c": 30, "pf": 0.9, "alarms": "", "error": "", "last_ok_at": now}]
    ms = [{"master_id": m1, "ts": now, "state": "online", "latency_ms": 4, "slaves_online": 1, "slaves_total": 3,
           "error": "", "last_ok_at": now}]
    repo.write_batch([], [], live, ms, [], [])
    repo.write_batch([], [], [dict(live[0], state="off")], ms, [], [])
    snap = repo.live_snapshot()
    assert snap["equipment"][eqs[0]]["state"] == "off" and snap["masters"][m1]["slaves_online"] == 1


def test_mssql_ddl_and_report_sql_compile():
    """Sem SQL Server nesta máquina: valida que o SQL gerado para o dialeto é coerente."""
    d = mssql.dialect()
    ddl = "\n".join(str(CreateTable(t).compile(dialect=d)) for t in schema.metadata.sorted_tables)
    assert "NVARCHAR(max)" in ddl and "BIT" in ddl and "IDENTITY" in ddl and "BIGINT" in ddl
    assert "pe_energy_hour" in ddl
    for g in ("minute", "hour", "day", "week", "month", "year"):
        sql = str(bucket_expr("mssql", "pe_energy_hour.hour_start", g))
        assert "DATEADD" in sql and "?" not in sql  # sem parâmetros: GROUP BY idêntico ao SELECT


def test_mssql_week_bucket_formula_matches_python():
    # A fórmula do SQL Server usa o dia 0 = 1900-01-01 (segunda). Reproduz em Python.
    base = datetime(1900, 1, 1)
    for i in range(20):
        dt = datetime(2026, 11, 20) + timedelta(days=i, hours=13)
        days = (dt - base).days
        start = base + timedelta(days=days - days % 7)
        assert start == truncate(dt, "week")


def test_odbc_string_and_password_protection(monkeypatch):
    cfg = DbConfig(backend="mssql", server="PC\\SQLEXPRESS", database="PredictEye", auth="sql", username="u",
                   driver="ODBC Driver 18 for SQL Server")
    cfg.set_password("s;e}cr=et")
    assert cfg.password_enc and "s;e}cr=et" not in cfg.password_enc
    assert cfg.get_password() == "s;e}cr=et"
    odbc = odbc_connection_string(cfg)
    assert "PWD={s;e}}cr=et}" in odbc and "TrustServerCertificate=yes" in odbc and "Encrypt=no" in odbc
    assert unprotect(protect("abc")) == "abc"


def test_local_config_corrupted_file(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{nao é json", encoding="utf-8")
    cfg = LocalConfig.load(p)
    assert cfg.configured is False
    cfg.configured = True
    cfg.save(p)
    assert LocalConfig.load(p).configured is True


def test_period_presets_are_consistent():
    for name, (a, b, g) in period_presets(datetime(2026, 3, 15, 14, 30)).items():
        assert a < b, name
