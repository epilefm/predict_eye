from datetime import datetime, timedelta

import pytest

from predicteye.engine.energy import EnergyTracker

T0 = datetime(2026, 11, 30, 8, 0, 0)


def test_counter_delta():
    tr = EnergyTracker()
    assert tr.update(T0, 1000, 100.000) == 0
    assert tr.update(T0 + timedelta(seconds=60), 1000, 100.017) == pytest.approx(17, abs=0.01)


def test_counter_reset_falls_back_to_integration():
    tr = EnergyTracker()
    tr.update(T0, 3600, 500.0)
    wh = tr.update(T0 + timedelta(seconds=10), 3600, 0.0)  # módulo trocado/zerado
    assert wh == pytest.approx(10.0)  # 3600 W × 10 s = 10 Wh
    assert tr.resets == 1


def test_counter_glitch_is_rejected():
    tr = EnergyTracker()
    tr.update(T0, 1000, 10.0)
    wh = tr.update(T0 + timedelta(seconds=5), 1000, 9999.0)  # leitura corrompida
    assert wh < 5 and tr.glitches == 1


def test_integration_without_counter_and_gap():
    tr = EnergyTracker(max_gap_s=120)
    tr.update(T0, 2000, None)
    assert tr.update(T0 + timedelta(seconds=36), 2000, None) == pytest.approx(20.0)
    assert tr.update(T0 + timedelta(seconds=36 + 600), 2000, None) == 0.0  # buraco de 10 min: não inventa


def test_counter_survives_offline_gap():
    tr = EnergyTracker()
    tr.update(T0, 1000, 50.0)
    tr.mark_offline()
    # 30 min depois o contador andou 0,5 kWh (1 kW × 0,5 h): aceita
    assert tr.update(T0 + timedelta(minutes=30), 1000, 50.5) == pytest.approx(500.0)


def test_clock_going_back_is_ignored():
    tr = EnergyTracker()
    tr.update(T0, 1000, 10.0)
    assert tr.update(T0 - timedelta(seconds=30), 1000, 10.5) == 0.0
