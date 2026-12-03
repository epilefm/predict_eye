"""Design v2: tema claro forçado, campos que mostram o valor, filtros do Monitoramento e do Consumo,
e coerência dos números do Consumo (gráfico = indicadores = tabela)."""

from __future__ import annotations

import sys
import time
from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QSpinBox

from predicteye.config import DbConfig, LocalConfig
from predicteye.db import schema as s
from predicteye.db.database import ensure_schema, make_engine
from predicteye.db.reports import Reports
from predicteye.db.repo import Repository
from predicteye.device.simulator import WyesSimulator
from predicteye.engine.engine import CollectorEngine
from predicteye.model import Equipment, Line, Master, Settings


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication(sys.argv)
    from predicteye.ui import theme

    theme.apply_light_theme(a)
    yield a


def pump(app, cond=None, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond is not None and cond():
            return True
        time.sleep(0.02)
    return cond is None


# -- tema e campos ------------------------------------------------------------------------

def test_light_theme_is_forced(app):
    """Com o Windows no modo escuro, o Qt pintava de preto as caixas de marcar. O tema claro é fixo."""
    pal = app.palette()
    assert pal.color(QPalette.ColorRole.Base).name().upper() == "#FFFFFF"
    assert pal.color(QPalette.ColorRole.Window).lightness() > 200
    if app.platformName() == "windows":  # a plataforma de teste sem tela não tem esquema de cores
        assert app.styleHints().colorScheme() == Qt.ColorScheme.Light
    css = app.styleSheet()
    assert "QCheckBox::indicator:checked" in css and "check.png" in css


def test_stylesheet_images_exist(app):
    from predicteye.ui import theme

    for name in ("check", "check@2x", "minus", "dot", "chevron-down", "chevron-up"):
        assert (theme.assets_dir() / f"{name}.png").stat().st_size > 50


def test_numeric_fields_show_their_value(app):
    """Qt 6.12: com borda estilizada, um campo sem setinhas deixava 1 px para o número (ele sumia)."""
    from predicteye.ui.components import CompactDoubleSpinBox, no_buttons

    for spin in (QSpinBox(), no_buttons(QSpinBox()), no_buttons(CompactDoubleSpinBox())):
        spin.setRange(0, 9999)
        spin.setValue(1234)
        spin.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        spin.resize(160, 36)
        spin.show()
        pump(app, timeout=0.2)
        edit = spin.lineEdit()
        assert edit.width() > 100, (type(spin).__name__, edit.geometry())
        assert edit.textMargins().left() >= 8  # o número não encosta na borda
        spin.close()


@pytest.mark.parametrize("value,decimals,expected", [
    (0.1, 6, "0,1"), (0.01, 6, "0,01"), (1.0, 6, "1"), (0.001, 6, "0,001"), (70.0, 2, "70"), (0.75, 4, "0,75"),
    (-2.5, 2, "-2,5"), (0.0, 6, "0"),
])
def test_compact_spin_has_no_trailing_zeros(app, value, decimals, expected):
    from PySide6.QtCore import QLocale

    from predicteye.ui.components import CompactDoubleSpinBox

    s_ = CompactDoubleSpinBox()
    s_.setLocale(QLocale(QLocale.Language.Portuguese, QLocale.Country.Brazil))
    s_.setDecimals(decimals)
    s_.setRange(-1e6, 1e6)
    s_.setValue(value)
    assert s_.text() == expected
    s_.lineEdit().setText(expected.replace(",", "."))
    s_.interpretText()
    assert s_.value() == pytest.approx(value)


def test_multiselect_empty_means_all(app):
    from predicteye.ui.components import MultiSelect

    ms = MultiSelect("Todas as linhas", "linhas", 200)
    ms.set_options([("Linha 01", 1), ("Linha 02", 2), ("Linha 03", 3)])
    assert ms.accepts(1) and ms.accepts(3) and ms.text().startswith("Todas")
    ms.set_selected([2])
    assert ms.accepts(2) and not ms.accepts(1) and ms.text() == "Linha 02"
    ms.set_selected([1, 3])
    assert ms.text() == "2 linhas"
    ms.set_selected([1, 2, 3])  # todas marcadas = "todas" (e a próxima linha cadastrada também aparece)
    assert ms.selected() == set() and ms.accepts(99)
    ms.set_selected([2])
    ms.set_options([("Linha 01", 1)])  # linha 2 excluída: some da seleção
    assert ms.selected() == set()


def test_tabview_has_a_single_switcher(app):
    """Antes, cada aba recriava o seletor e o antigo ficava sobreposto à tela."""
    from PySide6.QtWidgets import QLabel

    from predicteye.ui.components import Segmented, TabView

    tv = TabView()
    for t in ("A", "B", "C"):
        tv.addTab(QLabel(t), t)
    pump(app, timeout=0.2)
    assert len(tv.findChildren(Segmented)) == 1
    assert len(tv.seg.buttons) == 3
    tv.seg.buttons[2].click()
    assert tv.currentIndex() == 2


# -- Monitoramento: filtros e lista ----------------------------------------------------------

@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("PREDICTEYE_DATA", str(tmp_path / "dados"))
    cfg = LocalConfig(db=DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "ui.db")), configured=True,
                      close_to_tray=False)
    db = make_engine(cfg.db)
    ensure_schema(db)
    repo = Repository(db)
    repo.save_settings(Settings(poll_interval_s=1, store_interval_s=10, offline_after_failures=2, group_delay_ms=0))
    sim = WyesSimulator({1: 1500, 2: 700, 3: 200}, seed=3).start()
    pid = repo.list_profiles()[0][0]
    l1 = repo.save_line(Line(name="Linha A", sort_order=1))
    l2 = repo.save_line(Line(name="Linha B", sort_order=2))
    mid = repo.save_master(Master(name="M1", host="127.0.0.1", port=sim.port, profile_id=pid, timeout_ms=300))
    eqs = [repo.save_equipment(Equipment(name="Prensa", line_id=l1, master_id=mid, slave_no=1)),
           repo.save_equipment(Equipment(name="Forno", line_id=l1, master_id=mid, slave_no=2)),
           repo.save_equipment(Equipment(name="Esteira", line_id=l2, master_id=mid, slave_no=3)),
           repo.save_equipment(Equipment(name="Fantasma", line_id=l2, master_id=mid, slave_no=9))]
    engine = CollectorEngine(db, mode="app")
    assert engine.start()[0]
    yield {"cfg": cfg, "db": db, "repo": repo, "engine": engine, "eqs": eqs, "l1": l1, "l2": l2, "port": sim.port}
    engine.stop()
    sim.stop()
    db.dispose()


def test_monitor_line_filter_status_filter_and_list_view(app, world):
    from predicteye.ui.context import AppContext
    from predicteye.ui.pages.monitor import MonitorPage

    ctx = AppContext(world["cfg"], world["db"], world["engine"])
    page = MonitorPage(ctx)
    page.resize(1300, 800)
    ctx.start()
    assert pump(app, lambda: len(page.tiles) == 4)
    # Seleção de linhas: só a B
    page.lines_sel.set_selected([world["l2"]])
    page.lines_sel.changed.emit()
    assert {e.id for e in page._filtered()} == {world["eqs"][2], world["eqs"][3]}
    assert [s.line_id for s in page.sections] == [world["l2"]]
    # Busca por IP também funciona
    page.lines_sel.set_selected([])
    page.search.setText("127.0.0.1")
    assert len(page._filtered()) == 4
    page.search.setText("")
    # Situação: o slave 9 não existe → fica sem comunicação depois de 2 falhas
    assert pump(app, lambda: ctx.eq_live(world["eqs"][3]).get("state") == "offline", 15)
    # contagens no seletor de situação (um clique, sem abrir lista)
    assert pump(app, lambda: page.status.buttons["problem"].text() == "Com problema  1", 5)
    assert page.status.buttons["all"].text() == "Todos  4"
    page.status.buttons["problem"].click()
    assert [e.id for e in page._filtered()] == [world["eqs"][3]]
    page.status.buttons["all"].click()
    # indicadores do topo
    k = page.kpis
    assert pump(app, lambda: k.onoff.value.text() == "3" and k.onoff.unit.text() == "de 4", 5)
    assert k.attention.value.text() == "1" and "sem comunicação" in k.attention.sub.text()
    assert k.power.unit.text() in ("W", "kW") and k.power.value.text() != "—"
    assert pump(app, lambda: k.today.unit.text() == "kWh", 10)
    assert k.next.value.text() == "—"                      # nenhum agendamento ainda
    # clicar em "Atenção" filtra os problemas
    k.attention.clicked.emit()
    assert page.status.value() == "problem" and [e.id for e in page._filtered()] == [world["eqs"][3]]
    page.status.buttons["all"].click()
    # Lista: uma linha por equipamento, com IP e valores ao vivo
    page.view.set_value("list")
    assert page.stack.currentIndex() == 1
    tbl = page.table
    assert tbl.rowCount() == 4
    assert pump(app, lambda: any((tbl.item(r, 5).text() or "—") != "—" for r in range(tbl.rowCount())))
    ips = {tbl.item(r, 4).text() for r in range(tbl.rowCount())}
    assert ips == {f"127.0.0.1:{world['port']}"}
    states = {tbl.item(r, 1).text(): tbl.item(r, 0).text() for r in range(tbl.rowCount())}
    assert states["Fantasma"] == "Sem comunicação"
    # Clicar numa linha abre o painel de detalhes do equipamento certo
    row = next(r for r in range(tbl.rowCount()) if tbl.item(r, 1).text() == "Forno")
    tbl.selectRow(row)
    assert page.selected == world["eqs"][1] and page.detail.eq_id == world["eqs"][1]
    ctx.snap_timer.stop()
    ctx.topo_timer.stop()


def test_registry_shows_ip_and_live_state(app, world):
    from predicteye.ui.context import AppContext
    from predicteye.ui.pages.registry import EQ_COLS, RegistryPage

    ctx = AppContext(world["cfg"], world["db"], world["engine"])
    page = RegistryPage(ctx)
    ctx.start()
    assert pump(app, lambda: len(getattr(page, "_eq_items", {})) == 4)
    it = page._eq_items[world["eqs"][0]]
    assert it.text(EQ_COLS.index("IP do master")) == f"127.0.0.1:{world['port']}"
    assert pump(app, lambda: it.text(EQ_COLS.index("Situação agora")) == "Ligado")
    ctx.snap_timer.stop()
    ctx.topo_timer.stop()


# -- Consumo: os números conversam entre si ---------------------------------------------------

@pytest.fixture()
def history(tmp_path):
    db = make_engine(DbConfig(backend="sqlite", sqlite_path=str(tmp_path / "h.db")))
    ensure_schema(db)
    now = datetime(2026, 11, 30, 14, 30)
    hour = now.replace(minute=0)
    rows_h, rows_m = [], []
    for eq in (1, 2):
        for k in range(1, 49):  # 48 h de resumo horário até a hora atual (exclusiva)
            h = hour - timedelta(hours=k)
            rows_h.append({"equipment_id": eq, "hour_start": h, "energy_wh": 1000.0 * eq, "power_sum_w": 0,
                           "power_n": 0, "power_max_w": 1500.0 * eq + k, "temp_sum_c": 40.0, "temp_n": 1,
                           "temp_max_c": 40.0 + eq + (k == 5) * 30, "current_max_a": 1, "on_seconds": 3600})
        for k in range(1, 121):  # 2 h por minuto
            rows_m.append({"equipment_id": eq, "ts": now - timedelta(minutes=k), "power_w": 600.0 * eq,
                           "power_max_w": 650.0 * eq, "energy_wh": 10.0 * eq, "temp_c": 30.0, "temp_max_c": 31.0,
                           "relay_on": True, "samples": 6})
    with db.begin() as c:
        c.execute(s.energy_hour.insert(), rows_h)
        c.execute(s.reading.insert(), rows_m)
    yield Reports(db), now
    db.dispose()


def test_last_hour_chart_and_table_agree(history):
    """Antes: gráfico 40,5 kWh e tabela 1,1 kWh na 'Última hora' (fontes e intervalos diferentes)."""
    rep, now = history
    a, b = now - timedelta(hours=1), now
    series = sum(x.energy_kwh for x in rep.timeseries("minute", a, b, None))
    table = sum(t.energy_kwh for t in rep.by_equipment(a, b, None, "minute"))
    summary = rep.summary(a, b, None, "minute", now=now).energy_kwh
    assert series == pytest.approx(table) == pytest.approx(summary) == pytest.approx(60 * 30 / 1000)


def test_hourly_chart_table_and_summary_agree(history):
    rep, now = history
    a = (now - timedelta(days=1)).replace(hour=0, minute=0)
    b = a + timedelta(days=1)
    series = sum(x.energy_kwh for x in rep.timeseries("hour", a, b, None))
    table = sum(t.energy_kwh for t in rep.by_equipment(a, b, None, "hour"))
    sm = rep.summary(a, b, None, "hour", now=now)
    assert series == pytest.approx(table) == pytest.approx(sm.energy_kwh) == pytest.approx(24 * 3.0)
    # filtro por equipamento
    only2 = rep.summary(a, b, [2], "hour", now=now)
    assert only2.energy_kwh == pytest.approx(24 * 2.0)


def test_summary_compares_same_elapsed_span(history):
    """'Hoje' às 14:30 é comparado com ontem até 14:30, e não com o dia inteiro de ontem."""
    rep, now = history
    today = now.replace(hour=0, minute=0)
    sm = rep.summary(today, today + timedelta(days=1), None, "hour", now=now)
    assert sm.prev_start == today - timedelta(days=1)
    assert sm.prev_end == sm.prev_start + (now - today)
    assert sm.prev_energy_kwh == pytest.approx(15 * 3.0)  # 00h..14h de ontem (15 horas)
    assert sm.elapsed_h == pytest.approx(14.5)


def test_summary_peak_and_hottest_name_equipment_and_time(history):
    rep, now = history
    a, b = now - timedelta(days=2), now
    sm = rep.summary(a, b, None, "hour", now=now)
    eq, when, w = sm.peak
    assert eq == 2 and w == pytest.approx(3000.0 + 48 - (now - when).total_seconds() // 3600 + 1, abs=48)
    eq, when, t = sm.temp
    assert (eq, t) in ((1, 71.0), (2, 72.0)) and when == now.replace(minute=0) - timedelta(hours=5)
    assert rep.summary(a, b, [], "hour", now=now).peak is None


def test_monitor_next_automatic_action_card(app, world):
    """O objetivo é desligar nos intervalos: o próximo desligamento programado fica à vista."""
    from datetime import datetime, timedelta

    from predicteye.model import Rule, Schedule, Target
    from predicteye.ui.context import AppContext
    from predicteye.ui.pages.monitor import MonitorPage

    when = (datetime.now() + timedelta(minutes=30)).replace(second=0, microsecond=0)
    world["repo"].save_schedule(Schedule(name="Almoço Linha A", rules=[Rule(action="off", kind="daily",
                                                                           at_time=when.time())],
                                         targets=[Target(type="line", id=world["l1"])]))
    ctx = AppContext(world["cfg"], world["db"], world["engine"])
    page = MonitorPage(ctx)
    ctx.start()
    assert pump(app, lambda: len(page.tiles) == 4)
    page._refresh_slow_kpis(force=True)
    assert pump(app, lambda: page.kpis.next.value.text() == when.strftime("%H:%M"), 10)
    assert "Desligar" in page.kpis.next.sub.text() and "Almoço" in page.kpis.next.sub.text()
    ctx.snap_timer.stop()


def test_consumption_quick_periods_sync_with_list(app, world):
    from predicteye.ui.context import AppContext
    from predicteye.ui.pages.consumption import ConsumptionPage

    ctx = AppContext(world["cfg"], world["db"], world["engine"])
    page = ConsumptionPage(ctx)
    page.quick.buttons["Últimos 7 dias"].click()
    assert page.period.currentText() == "Últimos 7 dias"
    page.period.setCurrentText("Mês passado")              # período fora dos atalhos: nenhum marcado
    assert page.quick.value() is None
    page.period.setCurrentText("Hoje")
    assert page.quick.value() == "Hoje"
