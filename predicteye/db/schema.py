"""Tabelas do Predict Eye. Todas com prefixo pe_ para nunca colidir com as
tabelas do sistema antigo que já existem no mesmo SQL Server."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Unicode,
    UnicodeText,
    UniqueConstraint,
)
from sqlalchemy.dialects import mssql

SCHEMA_VERSION = 1

metadata = MetaData()

# BIGINT com autoincremento no SQL Server; INTEGER no SQLite (exigência do rowid).
BigId = BigInteger().with_variant(Integer, "sqlite")
# NVARCHAR(max) no SQL Server (UnicodeText viraria NTEXT, tipo obsoleto).
LongText = UnicodeText().with_variant(mssql.NVARCHAR(None), "mssql")

line = Table(
    "pe_line", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Unicode(100), nullable=False, unique=True),
    Column("description", Unicode(400), nullable=False, default=""),
    Column("sort_order", Integer, nullable=False, default=0),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
)

profile = Table(
    "pe_profile", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Unicode(120), nullable=False, unique=True),
    Column("data", LongText, nullable=False),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
)

master = Table(
    "pe_master", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Unicode(100), nullable=False),
    Column("host", Unicode(255), nullable=False),
    Column("port", Integer, nullable=False),
    Column("protocol", Unicode(10), nullable=False, default="tcp"),
    Column("profile_id", Integer, ForeignKey("pe_profile.id"), nullable=True),
    Column("timeout_ms", Integer, nullable=False, default=1000),
    Column("enabled", Boolean, nullable=False, default=True),
    Column("notes", Unicode(400), nullable=False, default=""),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
    UniqueConstraint("host", "port", name="uq_pe_master_addr"),
)

equipment = Table(
    "pe_equipment", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Unicode(120), nullable=False),
    Column("code", Unicode(60), nullable=False, default=""),
    Column("line_id", Integer, ForeignKey("pe_line.id"), nullable=True),
    Column("master_id", Integer, ForeignKey("pe_master.id"), nullable=False),
    Column("slave_no", Integer, nullable=False),
    Column("enabled", Boolean, nullable=False, default=True),
    Column("controllable", Boolean, nullable=False, default=True),
    Column("alarm_current_a", Float, nullable=True),
    Column("alarm_temp_c", Float, nullable=True),
    Column("sort_order", Integer, nullable=False, default=0),
    Column("notes", Unicode(400), nullable=False, default=""),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
    UniqueConstraint("master_id", "slave_no", name="uq_pe_equipment_slave"),
)

schedule = Table(
    "pe_schedule", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Unicode(120), nullable=False),
    Column("enabled", Boolean, nullable=False, default=True),
    Column("valid_from", Date, nullable=True),
    Column("valid_to", Date, nullable=True),
    Column("notes", Unicode(400), nullable=False, default=""),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
)

schedule_rule = Table(
    "pe_schedule_rule", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("schedule_id", Integer, ForeignKey("pe_schedule.id"), nullable=False),
    Column("action", Unicode(5), nullable=False),
    Column("kind", Unicode(10), nullable=False),
    Column("at_time", Unicode(5), nullable=False),         # "HH:MM"
    Column("weekdays", Integer, nullable=False, default=0),
    Column("month_days", Unicode(120), nullable=False, default=""),
    Column("once_date", Date, nullable=True),
    Column("revert_after_min", Integer, nullable=True),
)

schedule_target = Table(
    "pe_schedule_target", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("schedule_id", Integer, ForeignKey("pe_schedule.id"), nullable=False),
    Column("target_type", Unicode(10), nullable=False),
    Column("target_id", Integer, nullable=True),
)

pending_action = Table(
    "pe_pending_action", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("equipment_id", Integer, nullable=False),
    Column("action", Unicode(5), nullable=False),
    Column("due_at", DateTime, nullable=False),
    Column("origin", Unicode(200), nullable=False, default=""),
    Column("schedule_id", Integer, nullable=True),
    Column("status", Unicode(12), nullable=False, default="pending"),
    Column("created_at", DateTime, nullable=False),
    Index("ix_pe_pending_status_due", "status", "due_at"),
)

command = Table(
    "pe_command", metadata,
    Column("id", BigId, primary_key=True, autoincrement=True),
    Column("equipment_id", Integer, nullable=False),
    Column("action", Unicode(5), nullable=False),
    Column("source", Unicode(20), nullable=False),         # manual | schedule | revert
    Column("origin", Unicode(200), nullable=False, default=""),
    Column("requested_by", Unicode(120), nullable=False, default=""),
    Column("requested_at", DateTime, nullable=False),
    Column("status", Unicode(12), nullable=False),         # pending | running | ok | failed
    Column("result", Unicode(400), nullable=False, default=""),
    Column("executed_at", DateTime, nullable=True),
    Index("ix_pe_command_status", "status", "id"),
    Index("ix_pe_command_requested", "requested_at"),
)

reading = Table(
    "pe_reading", metadata,
    Column("id", BigId, primary_key=True, autoincrement=True),
    Column("equipment_id", Integer, nullable=False),
    Column("ts", DateTime, nullable=False),                # início da janela
    Column("voltage_v", Float, nullable=True),
    Column("current_a", Float, nullable=True),
    Column("power_w", Float, nullable=True),               # média da janela
    Column("power_max_w", Float, nullable=True),
    Column("energy_wh", Float, nullable=False, default=0), # consumo dentro da janela
    Column("energy_kwh", Float, nullable=True),            # contador do módulo no fim da janela
    Column("temp_c", Float, nullable=True),
    Column("temp_max_c", Float, nullable=True),
    Column("pf", Float, nullable=True),
    Column("relay_on", Boolean, nullable=True),
    Column("samples", Integer, nullable=False, default=0),
    Index("ix_pe_reading_eq_ts", "equipment_id", "ts"),
    Index("ix_pe_reading_ts", "ts"),
)

energy_hour = Table(
    "pe_energy_hour", metadata,
    Column("equipment_id", Integer, primary_key=True, autoincrement=False),
    Column("hour_start", DateTime, primary_key=True),
    Column("energy_wh", Float, nullable=False, default=0),
    Column("power_sum_w", Float, nullable=False, default=0),
    Column("power_n", Integer, nullable=False, default=0),
    Column("power_max_w", Float, nullable=True),
    Column("temp_sum_c", Float, nullable=False, default=0),
    Column("temp_n", Integer, nullable=False, default=0),
    Column("temp_max_c", Float, nullable=True),
    Column("current_max_a", Float, nullable=True),
    Column("on_seconds", Integer, nullable=False, default=0),
    Index("ix_pe_energy_hour_hour", "hour_start"),
)

live_status = Table(
    "pe_live_status", metadata,
    Column("equipment_id", Integer, primary_key=True, autoincrement=False),
    Column("ts", DateTime, nullable=False),
    Column("state", Unicode(12), nullable=False),
    Column("relay_on", Boolean, nullable=True),
    Column("voltage_v", Float, nullable=True),
    Column("current_a", Float, nullable=True),
    Column("power_w", Float, nullable=True),
    Column("energy_kwh", Float, nullable=True),
    Column("temp_c", Float, nullable=True),
    Column("pf", Float, nullable=True),
    Column("alarms", Unicode(400), nullable=False, default=""),
    Column("error", Unicode(400), nullable=False, default=""),
    Column("last_ok_at", DateTime, nullable=True),
)

master_status = Table(
    "pe_master_status", metadata,
    Column("master_id", Integer, primary_key=True, autoincrement=False),
    Column("ts", DateTime, nullable=False),
    Column("state", Unicode(16), nullable=False),
    Column("latency_ms", Float, nullable=True),
    Column("slaves_online", Integer, nullable=False, default=0),
    Column("slaves_total", Integer, nullable=False, default=0),
    Column("error", Unicode(400), nullable=False, default=""),
    Column("last_ok_at", DateTime, nullable=True),
)

event = Table(
    "pe_event", metadata,
    Column("id", BigId, primary_key=True, autoincrement=True),
    Column("ts", DateTime, nullable=False),
    Column("level", Unicode(10), nullable=False),          # info | warning | alarm | error
    Column("kind", Unicode(20), nullable=False),           # offline | online | alarm | command | schedule | system
    Column("equipment_id", Integer, nullable=True),
    Column("master_id", Integer, nullable=True),
    Column("message", Unicode(500), nullable=False),
    Index("ix_pe_event_ts", "ts"),
)

setting = Table(
    "pe_setting", metadata,
    Column("key", Unicode(80), primary_key=True),
    Column("value", LongText, nullable=False),
)

engine_lease = Table(
    "pe_engine", metadata,
    Column("id", Integer, primary_key=True, autoincrement=False),
    Column("host", Unicode(120), nullable=False),
    Column("pid", Integer, nullable=False),
    Column("token", Unicode(40), nullable=False),
    Column("started_at", DateTime, nullable=False),
    Column("heartbeat_at", DateTime, nullable=False),
    Column("version", Unicode(20), nullable=False),
    Column("mode", Unicode(20), nullable=False),
)
