from datetime import date, datetime, time, timedelta

from predicteye.engine.schedule import (
    describe_rule,
    find_conflicts,
    next_runs,
    resolve_targets,
    rule_occurrences,
    runs_between,
    week_bands,
)
from predicteye.model import LAST_DAY, Equipment, Rule, Schedule, Target

MON = date(2026, 11, 30)  # segunda-feira


def sc(*rules, targets=None, **kw) -> Schedule:
    return Schedule(id=kw.pop("id", 1), name=kw.pop("name", "Teste"), rules=list(rules),
                    targets=targets or [Target("all")], **kw)


def test_weekdays_mon_to_fri():
    r = Rule(action="off", kind="weekly", at_time=time(18, 0), weekdays=0b0011111)
    occ = rule_occurrences(r, sc(r), datetime(2026, 11, 29), datetime(2026, 12, 7))
    assert [d.weekday() for d in occ] == [0, 1, 2, 3, 4]
    assert all(d.time() == time(18, 0) for d in occ)


def test_window_is_open_closed():
    r = Rule(action="off", kind="daily", at_time=time(8, 0))
    s = sc(r)
    at = datetime(2026, 11, 30, 8, 0)
    assert rule_occurrences(r, s, at - timedelta(seconds=1), at) == [at]       # inclui o fim
    assert rule_occurrences(r, s, at, at + timedelta(minutes=5)) == []           # exclui o início


def test_revert_after_3h_and_crossing_midnight():
    r = Rule(action="off", kind="weekly", at_time=time(22, 0), weekdays=1 << 0, revert_after_min=180)
    runs = runs_between([sc(r)], datetime(2026, 11, 30), datetime(2026, 12, 2))
    assert [(x.when, x.action, x.is_revert) for x in runs] == [
        (datetime(2026, 11, 30, 22, 0), "off", False),
        (datetime(2026, 12, 1, 1, 0), "on", True),
    ]


def test_off_saturday_on_monday_bands():
    """Desligar sábado 22:00 e ligar segunda 05:00 (exemplo do pedido)."""
    off = Rule(action="off", kind="weekly", at_time=time(22, 0), weekdays=1 << 5)
    on = Rule(action="on", kind="weekly", at_time=time(5, 0), weekdays=1 << 0)
    bands, markers = week_bands(sc(off, on), MON)
    # Semana começa desligada (vem do sábado anterior) até segunda 05:00
    assert (0, 0, 300) in bands
    assert (5, 22 * 60, 1440) in bands and (6, 0, 1440) in bands
    assert (0, 300, "on") in markers and (5, 1320, "off") in markers


def test_monthly_last_day_and_31():
    r = Rule(action="off", kind="monthly", at_time=time(6, 0), month_days=[31, LAST_DAY])
    occ = rule_occurrences(r, sc(r), datetime(2027, 1, 1), datetime(2027, 4, 30, 23, 59))
    assert [d.date() for d in occ] == [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30)]


def test_once_and_validity():
    r = Rule(action="on", kind="once", at_time=time(7, 30), once_date=date(2026, 12, 24))
    assert len(rule_occurrences(r, sc(r), datetime(2026, 12, 1), datetime(2026, 12, 31))) == 1
    d = Rule(action="on", kind="daily", at_time=time(7, 0))
    s = sc(d, valid_from=date(2026, 12, 3), valid_to=date(2026, 12, 5))
    occ = rule_occurrences(d, s, datetime(2026, 12, 1), datetime(2026, 12, 10))
    assert [o.day for o in occ] == [3, 4, 5]


def test_next_runs_skips_disabled():
    r = Rule(action="off", kind="daily", at_time=time(12, 0))
    a = sc(r, id=1)
    b = sc(r, id=2, enabled=False)
    runs = next_runs([a, b], datetime(2026, 11, 30, 11, 0), count=3)
    assert len(runs) == 3 and all(x.schedule.id == 1 for x in runs)


def test_resolve_targets_line_and_equipment_no_duplicates():
    eqs = [Equipment(id=1, line_id=10), Equipment(id=2, line_id=10), Equipment(id=3, line_id=20)]
    t = [Target("line", 10), Target("equipment", 2), Target("equipment", 3)]
    assert resolve_targets(t, eqs) == [1, 2, 3]
    assert resolve_targets([Target("all")], eqs) == [1, 2, 3]


def test_conflicts_detected():
    eqs = [Equipment(id=1, name="Prensa")]
    a = sc(Rule(action="off", kind="daily", at_time=time(18, 0)), id=1, name="A", targets=[Target("equipment", 1)])
    b = sc(Rule(action="on", kind="weekly", at_time=time(18, 0), weekdays=1), id=2, name="B",
           targets=[Target("equipment", 1)])
    msgs = find_conflicts([a, b], eqs, datetime(2026, 11, 29))
    assert msgs and "Prensa" in msgs[0]


def test_describe_rule_portuguese():
    r = Rule(action="off", kind="weekly", at_time=time(5, 0), weekdays=1, revert_after_min=180)
    assert describe_rule(r) == "Desligar toda segunda às 05:00 · ligar de novo após 3 h"
    r2 = Rule(action="on", kind="weekly", at_time=time(6, 0), weekdays=0b0011111)
    assert describe_rule(r2) == "Ligar de segunda a sexta às 06:00"
