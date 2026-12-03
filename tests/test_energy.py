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


def test_stuck_counter_switches_to_power_and_credits_the_backlog():
    """Contador "parado" (endereço errado no mapa) com potência mostrando consumo:
    antes o consumo ficava zerado para sempre."""
    tr = EnergyTracker(stuck_wh=250)
    total = 0.0
    t = T0
    tr.update(t, 1000, 489.66)
    for _ in range(12 * 60):            # 1 hora, leitura a cada 5 s, 1 kW, contador sem sair do lugar
        t += timedelta(seconds=5)
        total += tr.update(t, 1000, 489.66)
    assert tr.counter_stuck and tr.stuck_events == 1
    assert total == pytest.approx(1000.0, rel=0.01)   # 1 kW × 1 h, nada perdido


def test_low_resolution_counter_is_not_called_stuck_and_never_double_counts():
    """Contador de 0,1 kWh (anda a cada 100 Wh) é normal; e um contador de 1 kWh, que parece
    parado, não pode ser somado duas vezes quando finalmente anda."""
    for step_kwh in (0.1, 1.0):
        tr = EnergyTracker(stuck_wh=250)
        total = 0.0
        t = T0
        energy = 100.0
        tr.update(t, 1200, energy)
        exact = 0.0
        for _ in range(12 * 120):       # 2 horas a 1,2 kW = 2,4 kWh
            t += timedelta(seconds=5)
            exact += 1200 * 5 / 3600
            counter = 100.0 + (exact // (step_kwh * 1000)) * step_kwh
            total += tr.update(t, 1200, counter)
        assert total == pytest.approx(2400.0, rel=0.05), step_kwh
        if step_kwh == 0.1:
            assert not tr.counter_stuck and tr.stuck_events == 0
