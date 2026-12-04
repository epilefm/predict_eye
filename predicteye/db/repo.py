"""Acesso a dados. Toda leitura/escrita de banco do app passa por aqui."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, fields
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable

from sqlalchemy import and_, case, delete, func, insert, or_, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from ..device.diagnostics import validate_host
from ..device.profile import Profile, default_wyes_profile
from ..model import (
    LAST_DAY,
    Equipment,
    Line,
    Master,
    Rule,
    Schedule,
    Settings,
    Target,
)
from . import schema as s
from .database import db_now

log = logging.getLogger(__name__)


class ValidationError(Exception):
    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("\n".join(errors))


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _parse_dt(value) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _parse_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


class Repository:
    def __init__(self, engine: Engine):
        self.engine = engine

    @property
    def dialect(self) -> str:
        return self.engine.dialect.name

    # =====================================================================
    # Padrões
    # =====================================================================

    def seed_defaults(self) -> None:
        with self.engine.begin() as conn:
            if conn.execute(select(func.count()).select_from(s.profile)).scalar() == 0:
                p = default_wyes_profile()
                now = _now()
                conn.execute(insert(s.profile).values(name=p.name, data=p.to_json(), created_at=now, updated_at=now))
            existing = {r.key for r in conn.execute(select(s.setting.c.key))}
            defaults = {f"settings.{f.name}": json.dumps(getattr(Settings(), f.name)) for f in fields(Settings)}
            defaults["schema.version"] = json.dumps(s.SCHEMA_VERSION)
            defaults["config.rev"] = json.dumps(1)
            for key, value in defaults.items():
                if key not in existing:
                    conn.execute(insert(s.setting).values(key=key, value=value))

    # =====================================================================
    # Configurações
    # =====================================================================

    def get_value(self, key: str, default: Any = None) -> Any:
        with self.engine.connect() as conn:
            raw = conn.execute(select(s.setting.c.value).where(s.setting.c.key == key)).scalar()
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except ValueError:
            return default

    def set_value(self, key: str, value: Any, conn=None) -> None:
        payload = json.dumps(value, default=str)

        def run(c):
            r = c.execute(update(s.setting).where(s.setting.c.key == key).values(value=payload))
            if r.rowcount == 0:
                c.execute(insert(s.setting).values(key=key, value=payload))

        if conn is not None:
            run(conn)
        else:
            with self.engine.begin() as c:
                run(c)

    def get_settings(self) -> Settings:
        with self.engine.connect() as conn:
            rows = conn.execute(select(s.setting).where(s.setting.c.key.like("settings.%"))).all()
        st = Settings()
        names = {f.name: f.type for f in fields(Settings)}
        for row in rows:
            name = row.key.split(".", 1)[1]
            if name in names:
                try:
                    value = json.loads(row.value)
                except ValueError:
                    continue
                default = getattr(st, name)
                if isinstance(default, bool):
                    value = bool(value)
                elif isinstance(default, int):
                    value = int(value)
                elif isinstance(default, float):
                    value = float(value)
                setattr(st, name, value)
        return st

    def save_settings(self, st: Settings) -> None:
        errors = st.validate()
        if errors:
            raise ValidationError(errors)
        with self.engine.begin() as conn:
            for f in fields(Settings):
                self.set_value(f"settings.{f.name}", getattr(st, f.name), conn)
            self._bump_rev(conn)

    def config_rev(self) -> int:
        return int(self.get_value("config.rev", 0) or 0)

    def _bump_rev(self, conn) -> None:
        raw = conn.execute(select(s.setting.c.value).where(s.setting.c.key == "config.rev")).scalar()
        rev = (int(json.loads(raw)) if raw else 0) + 1
        self.set_value("config.rev", rev, conn)

    def bump_config_rev(self) -> None:
        with self.engine.begin() as conn:
            self._bump_rev(conn)

    # =====================================================================
    # Linhas
    # =====================================================================

    def list_lines(self) -> list[Line]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(s.line).order_by(s.line.c.sort_order, s.line.c.name)).all()
        return [Line(r.id, r.name, r.description or "", r.sort_order) for r in rows]

    def save_line(self, ln: Line) -> int:
        errors = []
        if not ln.name.strip():
            errors.append("Dê um nome à linha (ex.: Linha 01).")
        if len(ln.name) > 100:
            errors.append("O nome da linha pode ter no máximo 100 caracteres.")
        if errors:
            raise ValidationError(errors)
        now = _now()
        values = dict(name=ln.name.strip(), description=ln.description.strip(), sort_order=ln.sort_order, updated_at=now)
        try:
            with self.engine.begin() as conn:
                if ln.id:
                    conn.execute(update(s.line).where(s.line.c.id == ln.id).values(**values))
                    new_id = ln.id
                else:
                    new_id = conn.execute(insert(s.line).values(created_at=now, **values)).inserted_primary_key[0]
                self._bump_rev(conn)
            return int(new_id)
        except IntegrityError:
            raise ValidationError([f"Já existe uma linha chamada '{ln.name.strip()}'."])

    def delete_line(self, line_id: int) -> None:
        with self.engine.begin() as conn:
            n = conn.execute(select(func.count()).select_from(s.equipment).where(s.equipment.c.line_id == line_id)).scalar()
            if n:
                raise ValidationError([f"A linha tem {n} equipamento(s). Mova ou exclua os equipamentos antes."])
            conn.execute(delete(s.schedule_target).where(and_(s.schedule_target.c.target_type == "line",
                                                               s.schedule_target.c.target_id == line_id)))
            conn.execute(delete(s.line).where(s.line.c.id == line_id))
            self._bump_rev(conn)

    # =====================================================================
    # Perfis
    # =====================================================================

    def list_profiles(self) -> list[tuple[int, Profile]]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(s.profile).order_by(s.profile.c.id)).all()
        out = []
        for r in rows:
            try:
                p = Profile.from_json(r.data)
            except (ValueError, TypeError) as exc:
                log.error("Perfil %s inválido no banco: %s", r.id, exc)
                p = default_wyes_profile()
            p.name = r.name
            out.append((r.id, p))
        return out

    def get_profile(self, profile_id: int | None) -> Profile:
        for pid, p in self.list_profiles():
            if profile_id is None or pid == profile_id:
                return p
        return default_wyes_profile()

    def save_profile(self, profile_id: int | None, p: Profile) -> int:
        errors = p.validate()
        if errors:
            raise ValidationError(errors)
        now = _now()
        try:
            with self.engine.begin() as conn:
                if profile_id:
                    conn.execute(update(s.profile).where(s.profile.c.id == profile_id)
                                 .values(name=p.name.strip(), data=p.to_json(), updated_at=now))
                    new_id = profile_id
                else:
                    new_id = conn.execute(insert(s.profile).values(
                        name=p.name.strip(), data=p.to_json(), created_at=now, updated_at=now)).inserted_primary_key[0]
                self._bump_rev(conn)
            return int(new_id)
        except IntegrityError:
            raise ValidationError([f"Já existe um perfil chamado '{p.name.strip()}'."])

    def delete_profile(self, profile_id: int) -> None:
        with self.engine.begin() as conn:
            n = conn.execute(select(func.count()).select_from(s.master).where(s.master.c.profile_id == profile_id)).scalar()
            if n:
                raise ValidationError([f"O perfil está em uso por {n} master(s)."])
            total = conn.execute(select(func.count()).select_from(s.profile)).scalar()
            if total <= 1:
                raise ValidationError(["É preciso manter ao menos um perfil."])
            conn.execute(delete(s.profile).where(s.profile.c.id == profile_id))
            self._bump_rev(conn)

    # =====================================================================
    # Masters
    # =====================================================================

    def list_masters(self) -> list[Master]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(s.master).order_by(s.master.c.name)).all()
        return [Master(r.id, r.name, r.host, r.port, r.protocol, r.profile_id, r.timeout_ms,
                       bool(r.enabled), r.notes or "") for r in rows]

    def validate_master(self, m: Master) -> list[str]:
        errors = []
        if not m.name.strip():
            errors.append("Dê um nome ao master (ex.: Master Linha 01).")
        host_err = validate_host(m.host)
        if host_err:
            errors.append(host_err)
        if not 1 <= int(m.port) <= 65535:
            errors.append("A porta deve estar entre 1 e 65535 (a mais comum é 502).")
        if m.protocol not in ("tcp", "rtu"):
            errors.append("Escolha o protocolo: Modbus TCP ou RTU sobre TCP.")
        if not 100 <= int(m.timeout_ms) <= 30000:
            errors.append("O tempo de resposta deve estar entre 100 e 30000 ms.")
        if not errors:
            with self.engine.connect() as conn:
                q = select(s.master.c.name).where(and_(s.master.c.host == m.host.strip(), s.master.c.port == int(m.port)))
                if m.id:
                    q = q.where(s.master.c.id != m.id)
                other = conn.execute(q).scalar()
            if other:
                errors.append(f"O endereço {m.host.strip()}:{m.port} já está cadastrado no master '{other}'.")
        return errors

    def save_master(self, m: Master) -> int:
        errors = self.validate_master(m)
        if errors:
            raise ValidationError(errors)
        now = _now()
        values = dict(name=m.name.strip(), host=m.host.strip(), port=int(m.port), protocol=m.protocol,
                      profile_id=m.profile_id, timeout_ms=int(m.timeout_ms), enabled=bool(m.enabled),
                      notes=m.notes.strip(), updated_at=now)
        try:
            with self.engine.begin() as conn:
                if m.id:
                    conn.execute(update(s.master).where(s.master.c.id == m.id).values(**values))
                    new_id = m.id
                else:
                    new_id = conn.execute(insert(s.master).values(created_at=now, **values)).inserted_primary_key[0]
                self._bump_rev(conn)
            return int(new_id)
        except IntegrityError:
            raise ValidationError([f"O endereço {m.host}:{m.port} já está cadastrado."])

    def delete_master(self, master_id: int, cascade: bool = False) -> None:
        with self.engine.begin() as conn:
            eq_ids = [r.id for r in conn.execute(select(s.equipment.c.id).where(s.equipment.c.master_id == master_id))]
            if eq_ids and not cascade:
                raise ValidationError([f"O master tem {len(eq_ids)} equipamento(s) cadastrado(s)."])
            for eq_id in eq_ids:
                self._delete_equipment(conn, eq_id)
            conn.execute(delete(s.master_status).where(s.master_status.c.master_id == master_id))
            conn.execute(delete(s.master).where(s.master.c.id == master_id))
            self._bump_rev(conn)

    # =====================================================================
    # Equipamentos
    # =====================================================================

    def list_equipment(self) -> list[Equipment]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(s.equipment).order_by(s.equipment.c.sort_order, s.equipment.c.name)).all()
        return [self._eq_from_row(r) for r in rows]

    @staticmethod
    def _eq_from_row(r) -> Equipment:
        return Equipment(r.id, r.name, r.code or "", r.line_id, r.master_id, r.slave_no, bool(r.enabled),
                         bool(r.controllable), r.alarm_current_a, r.alarm_temp_c, r.sort_order, r.notes or "")

    def validate_equipment(self, e: Equipment) -> list[str]:
        errors = []
        if not e.name.strip():
            errors.append("Dê um nome ao equipamento (ex.: Prensa 02).")
        if not e.master_id:
            errors.append("Escolha o módulo master ao qual o equipamento está ligado.")
        if not 0 <= int(e.slave_no) <= 247:
            errors.append("O número do slave deve estar entre 1 e 247 (o WYES aceita até 40).")
        if e.alarm_temp_c is not None and not -40 <= e.alarm_temp_c <= 500:
            errors.append("Limite de temperatura fora da faixa (-40 a 500 °C).")
        if e.alarm_current_a is not None and not 0 <= e.alarm_current_a <= 10000:
            errors.append("Limite de corrente fora da faixa (0 a 10000 A).")
        if not errors:
            with self.engine.connect() as conn:
                q = select(s.equipment.c.name).where(and_(s.equipment.c.master_id == e.master_id,
                                                          s.equipment.c.slave_no == int(e.slave_no)))
                if e.id:
                    q = q.where(s.equipment.c.id != e.id)
                other = conn.execute(q).scalar()
            if other:
                errors.append(f"O slave {e.slave_no} deste master já é o equipamento '{other}'.")
        return errors

    def save_equipment(self, e: Equipment) -> int:
        errors = self.validate_equipment(e)
        if errors:
            raise ValidationError(errors)
        now = _now()
        values = dict(name=e.name.strip(), code=e.code.strip(), line_id=e.line_id, master_id=e.master_id,
                      slave_no=int(e.slave_no), enabled=bool(e.enabled), controllable=bool(e.controllable),
                      alarm_current_a=e.alarm_current_a, alarm_temp_c=e.alarm_temp_c, sort_order=e.sort_order,
                      notes=e.notes.strip(), updated_at=now)
        try:
            with self.engine.begin() as conn:
                if e.id:
                    conn.execute(update(s.equipment).where(s.equipment.c.id == e.id).values(**values))
                    new_id = e.id
                else:
                    new_id = conn.execute(insert(s.equipment).values(created_at=now, **values)).inserted_primary_key[0]
                self._bump_rev(conn)
            return int(new_id)
        except IntegrityError:
            raise ValidationError([f"O slave {e.slave_no} deste master já está cadastrado."])

    def bulk_create_equipment(self, master_id: int, line_id: int | None, slave_nos: Iterable[int],
                              name_pattern: str = "Equipamento {n:02d}") -> list[int]:
        existing = {e.slave_no for e in self.list_equipment() if e.master_id == master_id}
        created = []
        now = _now()
        with self.engine.begin() as conn:
            for n in sorted(set(slave_nos)):
                if n in existing:
                    continue
                name = name_pattern.format(n=n)
                new_id = conn.execute(insert(s.equipment).values(
                    name=name, code="", line_id=line_id, master_id=master_id, slave_no=n, enabled=True,
                    controllable=True, alarm_current_a=None, alarm_temp_c=None, sort_order=n, notes="",
                    created_at=now, updated_at=now)).inserted_primary_key[0]
                created.append(int(new_id))
            if created:
                self._bump_rev(conn)
        return created

    def delete_equipment(self, equipment_id: int) -> None:
        with self.engine.begin() as conn:
            self._delete_equipment(conn, equipment_id)
            self._bump_rev(conn)

    def _delete_equipment(self, conn, equipment_id: int) -> None:
        # O histórico de consumo é mantido; somente o cadastro e o estado ao vivo saem.
        conn.execute(delete(s.schedule_target).where(and_(s.schedule_target.c.target_type == "equipment",
                                                           s.schedule_target.c.target_id == equipment_id)))
        conn.execute(update(s.pending_action).where(and_(s.pending_action.c.equipment_id == equipment_id,
                                                          s.pending_action.c.status == "pending"))
                     .values(status="cancelled"))
        conn.execute(delete(s.live_status).where(s.live_status.c.equipment_id == equipment_id))
        conn.execute(delete(s.equipment).where(s.equipment.c.id == equipment_id))

    # =====================================================================
    # Agendamentos
    # =====================================================================

    def list_schedules(self) -> list[Schedule]:
        with self.engine.connect() as conn:
            scheds = conn.execute(select(s.schedule).order_by(s.schedule.c.name)).all()
            rules = conn.execute(select(s.schedule_rule).order_by(s.schedule_rule.c.id)).all()
            targets = conn.execute(select(s.schedule_target).order_by(s.schedule_target.c.id)).all()
        by_id: dict[int, Schedule] = {}
        for r in scheds:
            by_id[r.id] = Schedule(r.id, r.name, bool(r.enabled), _parse_date(r.valid_from), _parse_date(r.valid_to),
                                   r.notes or "")
        for r in rules:
            sc = by_id.get(r.schedule_id)
            if sc is None:
                continue
            hh, mm = (int(x) for x in r.at_time.split(":"))
            days = [int(x) for x in (r.month_days or "").split(",") if x.strip()]
            sc.rules.append(Rule(r.id, r.action, r.kind, time(hh, mm), int(r.weekdays or 0), days,
                                 _parse_date(r.once_date), r.revert_after_min))
        for r in targets:
            sc = by_id.get(r.schedule_id)
            if sc is not None:
                sc.targets.append(Target(r.target_type, r.target_id))
        return list(by_id.values())

    @staticmethod
    def validate_schedule(sc: Schedule) -> list[str]:
        errors = []
        if not sc.name.strip():
            errors.append("Dê um nome ao agendamento (ex.: Desligar fim de expediente).")
        if not sc.targets:
            errors.append("Escolha ao menos um equipamento ou linha.")
        if not sc.rules:
            errors.append("Adicione ao menos uma regra (quando ligar ou desligar).")
        if sc.valid_from and sc.valid_to and sc.valid_to < sc.valid_from:
            errors.append("A data final da validade é anterior à inicial.")
        for i, r in enumerate(sc.rules, 1):
            prefix = f"Regra {i}: "
            if r.action not in ("on", "off"):
                errors.append(prefix + "escolha Ligar ou Desligar.")
            if r.kind == "weekly" and not r.weekdays & 0x7F:
                errors.append(prefix + "marque ao menos um dia da semana.")
            if r.kind == "monthly" and not [d for d in r.month_days if 1 <= d <= LAST_DAY]:
                errors.append(prefix + "informe ao menos um dia do mês.")
            if r.kind == "once" and r.once_date is None:
                errors.append(prefix + "informe a data.")
            if r.kind not in ("once", "daily", "weekly", "monthly"):
                errors.append(prefix + "frequência inválida.")
            if r.revert_after_min is not None and not 1 <= r.revert_after_min <= 60 * 24 * 31:
                errors.append(prefix + "o retorno deve ser entre 1 minuto e 31 dias.")
        return errors

    def save_schedule(self, sc: Schedule) -> int:
        errors = self.validate_schedule(sc)
        if errors:
            raise ValidationError(errors)
        now = _now()
        values = dict(name=sc.name.strip(), enabled=bool(sc.enabled), valid_from=sc.valid_from,
                      valid_to=sc.valid_to, notes=sc.notes.strip(), updated_at=now)
        with self.engine.begin() as conn:
            if sc.id:
                conn.execute(update(s.schedule).where(s.schedule.c.id == sc.id).values(**values))
                sid = sc.id
                conn.execute(delete(s.schedule_rule).where(s.schedule_rule.c.schedule_id == sid))
                conn.execute(delete(s.schedule_target).where(s.schedule_target.c.schedule_id == sid))
            else:
                sid = conn.execute(insert(s.schedule).values(created_at=now, **values)).inserted_primary_key[0]
            for r in sc.rules:
                conn.execute(insert(s.schedule_rule).values(
                    schedule_id=sid, action=r.action, kind=r.kind, at_time=r.at_time.strftime("%H:%M"),
                    weekdays=int(r.weekdays), month_days=",".join(str(d) for d in sorted(set(r.month_days))),
                    once_date=r.once_date, revert_after_min=r.revert_after_min))
            for t in sc.targets:
                conn.execute(insert(s.schedule_target).values(schedule_id=sid, target_type=t.type, target_id=t.id))
            self._bump_rev(conn)
        return int(sid)

    def set_schedule_enabled(self, schedule_id: int, enabled: bool) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(s.schedule).where(s.schedule.c.id == schedule_id)
                         .values(enabled=bool(enabled), updated_at=_now()))
            self._bump_rev(conn)

    def delete_schedule(self, schedule_id: int) -> None:
        with self.engine.begin() as conn:
            conn.execute(delete(s.schedule_rule).where(s.schedule_rule.c.schedule_id == schedule_id))
            conn.execute(delete(s.schedule_target).where(s.schedule_target.c.schedule_id == schedule_id))
            conn.execute(update(s.pending_action).where(and_(s.pending_action.c.schedule_id == schedule_id,
                                                              s.pending_action.c.status == "pending"))
                         .values(status="cancelled"))
            conn.execute(delete(s.schedule).where(s.schedule.c.id == schedule_id))
            self._bump_rev(conn)

    # -- ações pendentes ("religar após X") ---------------------------------

    def add_pending_actions(self, rows: list[dict]) -> list[int]:
        ids = []
        if not rows:
            return ids
        now = _now()
        with self.engine.begin() as conn:
            for r in rows:
                ids.append(int(conn.execute(insert(s.pending_action).values(
                    equipment_id=r["equipment_id"], action=r["action"], due_at=r["due_at"],
                    origin=r.get("origin", "")[:200], schedule_id=r.get("schedule_id"), status="pending",
                    created_at=now)).inserted_primary_key[0]))
        return ids

    def list_pending_actions(self, include_done: bool = False, limit: int = 500) -> list[dict]:
        q = select(s.pending_action).order_by(s.pending_action.c.due_at).limit(limit)
        if not include_done:
            q = q.where(s.pending_action.c.status == "pending")
        with self.engine.connect() as conn:
            rows = conn.execute(q).mappings().all()
        return [dict(r, due_at=_parse_dt(r["due_at"]), created_at=_parse_dt(r["created_at"])) for r in rows]

    def set_pending_status(self, pending_id: int, status: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(s.pending_action).where(s.pending_action.c.id == pending_id).values(status=status))

    def cancel_pending(self, pending_id: int) -> bool:
        with self.engine.begin() as conn:
            r = conn.execute(update(s.pending_action).where(and_(s.pending_action.c.id == pending_id,
                                                                  s.pending_action.c.status == "pending"))
                             .values(status="cancelled"))
            return r.rowcount > 0

    # =====================================================================
    # Comandos (fila + auditoria de quem ligou/desligou)
    # =====================================================================

    def insert_command(self, equipment_id: int, action: str, source: str, requested_by: str,
                       origin: str = "", status: str = "pending") -> int:
        with self.engine.begin() as conn:
            return int(conn.execute(insert(s.command).values(
                equipment_id=equipment_id, action=action, source=source, origin=origin[:200],
                requested_by=requested_by[:120], requested_at=_now(), status=status, result="")
            ).inserted_primary_key[0])

    def claim_pending_commands(self, limit: int = 50, max_age_s: int = 600) -> list[dict]:
        """Pega comandos pedidos por telas remotas. Cada um só é pego uma vez."""
        claimed = []
        with self.engine.begin() as conn:
            cutoff = db_now(conn) - timedelta(seconds=max_age_s)
            rows = conn.execute(select(s.command).where(s.command.c.status == "pending")
                                .order_by(s.command.c.id).limit(limit)).mappings().all()
            for r in rows:
                if (_parse_dt(r["requested_at"]) or cutoff) < cutoff:
                    conn.execute(update(s.command).where(s.command.c.id == r["id"]).values(
                        status="failed", result="Expirado: o coletor estava parado quando o comando foi pedido.",
                        executed_at=_now()))
                    continue
                res = conn.execute(update(s.command).where(and_(s.command.c.id == r["id"],
                                                                 s.command.c.status == "pending"))
                                   .values(status="running"))
                if res.rowcount == 1:
                    claimed.append(dict(r))
        return claimed

    def finish_command(self, command_id: int, ok: bool, result: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(s.command).where(s.command.c.id == command_id).values(
                status="ok" if ok else "failed", result=result[:400], executed_at=_now()))

    def insert_finished_commands(self, rows: list[dict]) -> None:
        if not rows:
            return
        with self.engine.begin() as conn:
            conn.execute(insert(s.command), [
                dict(equipment_id=r["equipment_id"], action=r["action"], source=r["source"],
                     origin=r.get("origin", "")[:200], requested_by=r.get("requested_by", "")[:120],
                     requested_at=r["requested_at"], status=r["status"], result=r.get("result", "")[:400],
                     executed_at=r.get("executed_at"))
                for r in rows])

    def get_command(self, command_id: int) -> dict | None:
        with self.engine.connect() as conn:
            r = conn.execute(select(s.command).where(s.command.c.id == command_id)).mappings().first()
        return dict(r) if r else None

    def get_commands(self, command_ids: list[int]) -> dict[int, dict]:
        """Vários comandos numa consulta só (a tela remota acompanha uma linha inteira)."""
        if not command_ids:
            return {}
        out: dict[int, dict] = {}
        with self.engine.connect() as conn:
            for i in range(0, len(command_ids), 500):
                chunk = command_ids[i:i + 500]
                for r in conn.execute(select(s.command).where(s.command.c.id.in_(chunk))).mappings():
                    out[int(r["id"])] = dict(r)
        return out

    def recent_commands(self, equipment_id: int | None = None, limit: int = 100) -> list[dict]:
        q = select(s.command).order_by(s.command.c.id.desc()).limit(limit)
        if equipment_id:
            q = q.where(s.command.c.equipment_id == equipment_id)
        with self.engine.connect() as conn:
            rows = conn.execute(q).mappings().all()
        return [dict(r, requested_at=_parse_dt(r["requested_at"]), executed_at=_parse_dt(r["executed_at"]))
                for r in rows]

    # =====================================================================
    # Gravação do coletor
    # =====================================================================

    def write_batch(self, readings: list[dict], hours: list[dict], live: list[dict], masters: list[dict],
                    events: list[dict], commands: list[dict]) -> None:
        """Grava tudo de uma vez numa única transação (ou nada, se falhar)."""
        with self.engine.begin() as conn:
            if readings:
                conn.execute(insert(s.reading), readings)
            for h in hours:
                self._add_energy_hour(conn, h)
            if live:
                ids = [r["equipment_id"] for r in live]
                for chunk in _chunks(ids, 500):
                    conn.execute(delete(s.live_status).where(s.live_status.c.equipment_id.in_(chunk)))
                conn.execute(insert(s.live_status), live)
            if masters:
                ids = [r["master_id"] for r in masters]
                conn.execute(delete(s.master_status).where(s.master_status.c.master_id.in_(ids)))
                conn.execute(insert(s.master_status), masters)
            if events:
                conn.execute(insert(s.event), [dict(e, message=e["message"][:500]) for e in events])
            if commands:
                conn.execute(insert(s.command), commands)

    def _add_energy_hour(self, conn, h: dict) -> None:
        t = s.energy_hour
        where = and_(t.c.equipment_id == h["equipment_id"], t.c.hour_start == h["hour_start"])
        values: dict[str, Any] = {
            "energy_wh": t.c.energy_wh + h.get("energy_wh", 0.0),
            "power_sum_w": t.c.power_sum_w + h.get("power_sum_w", 0.0),
            "power_n": t.c.power_n + h.get("power_n", 0),
            "temp_sum_c": t.c.temp_sum_c + h.get("temp_sum_c", 0.0),
            "temp_n": t.c.temp_n + h.get("temp_n", 0),
            "on_seconds": t.c.on_seconds + h.get("on_seconds", 0),
        }
        for col in ("power_max_w", "temp_max_c", "current_max_a"):
            v = h.get(col)
            if v is not None:
                c = t.c[col]
                values[col] = case((or_(c.is_(None), c < v), v), else_=c)
        r = conn.execute(update(t).where(where).values(**values))
        if r.rowcount == 0:
            conn.execute(insert(t).values(
                equipment_id=h["equipment_id"], hour_start=h["hour_start"], energy_wh=h.get("energy_wh", 0.0),
                power_sum_w=h.get("power_sum_w", 0.0), power_n=h.get("power_n", 0),
                power_max_w=h.get("power_max_w"), temp_sum_c=h.get("temp_sum_c", 0.0), temp_n=h.get("temp_n", 0),
                temp_max_c=h.get("temp_max_c"), current_max_a=h.get("current_max_a"),
                on_seconds=h.get("on_seconds", 0)))

    def purge_old(self, retention_days: int, batch: int = 5000) -> int:
        """Apaga histórico detalhado antigo em lotes (não trava a tabela nem incha o log do SQL Server)."""
        cutoff = datetime.now() - timedelta(days=retention_days)
        total = 0
        if self.dialect == "mssql":
            from sqlalchemy import text as sql_text

            for table, col in (("pe_reading", "ts"), ("pe_event", "ts")):
                while True:
                    with self.engine.begin() as conn:
                        n = conn.execute(sql_text(f"DELETE TOP ({int(batch)}) FROM {table} WHERE {col} < :c"),
                                         {"c": cutoff}).rowcount or 0
                    if table == "pe_reading":
                        total += n
                    if n < batch:
                        break
        else:
            with self.engine.begin() as conn:
                total = conn.execute(delete(s.reading).where(s.reading.c.ts < cutoff)).rowcount or 0
                conn.execute(delete(s.event).where(s.event.c.ts < cutoff))
        with self.engine.begin() as conn:
            conn.execute(delete(s.pending_action).where(and_(s.pending_action.c.status != "pending",
                                                              s.pending_action.c.created_at < cutoff)))
            conn.execute(delete(s.command).where(and_(s.command.c.status.in_(["ok", "failed"]),
                                                      s.command.c.requested_at < cutoff - timedelta(days=730))))
        return int(total)

    # =====================================================================
    # Leitura para telas
    # =====================================================================

    def live_snapshot(self) -> dict:
        with self.engine.connect() as conn:
            eq = conn.execute(select(s.live_status)).mappings().all()
            ms = conn.execute(select(s.master_status)).mappings().all()
        return {
            "equipment": {r["equipment_id"]: dict(r, ts=_parse_dt(r["ts"]), last_ok_at=_parse_dt(r["last_ok_at"]))
                          for r in eq},
            "masters": {r["master_id"]: dict(r, ts=_parse_dt(r["ts"]), last_ok_at=_parse_dt(r["last_ok_at"]))
                        for r in ms},
        }

    def list_events(self, start: datetime | None = None, end: datetime | None = None,
                    levels: list[str] | None = None, kinds: list[str] | None = None,
                    equipment_ids: list[int] | None = None, text: str = "", limit: int = 2000) -> list[dict]:
        t = s.event
        q = select(t).order_by(t.c.id.desc()).limit(limit)
        if start:
            q = q.where(t.c.ts >= start)
        if end:
            q = q.where(t.c.ts < end)
        if levels:
            q = q.where(t.c.level.in_(levels))
        if kinds:
            q = q.where(t.c.kind.in_(kinds))
        if equipment_ids:
            q = q.where(t.c.equipment_id.in_(equipment_ids))
        if text:
            q = q.where(t.c.message.like(f"%{text}%"))
        with self.engine.connect() as conn:
            rows = conn.execute(q).mappings().all()
        return [dict(r, ts=_parse_dt(r["ts"])) for r in rows]

    def add_event(self, level: str, kind: str, message: str, equipment_id: int | None = None,
                  master_id: int | None = None) -> None:
        with self.engine.begin() as conn:
            conn.execute(insert(s.event).values(ts=_now(), level=level, kind=kind, message=message[:500],
                                                equipment_id=equipment_id, master_id=master_id))

    def recent_readings(self, equipment_id: int, since: datetime) -> list[dict]:
        t = s.reading
        with self.engine.connect() as conn:
            rows = conn.execute(select(t.c.ts, t.c.power_w, t.c.temp_c, t.c.current_a)
                                .where(and_(t.c.equipment_id == equipment_id, t.c.ts >= since))
                                .order_by(t.c.ts)).mappings().all()
        return [dict(r, ts=_parse_dt(r["ts"])) for r in rows]

    # =====================================================================
    # Exclusividade do coletor (só um computador fala com os módulos)
    # =====================================================================

    def lease_info(self) -> dict | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(s.engine_lease).where(s.engine_lease.c.id == 1)).mappings().first()
            now = db_now(conn)
        if not row:
            return None
        info = dict(row, heartbeat_at=_parse_dt(row["heartbeat_at"]), started_at=_parse_dt(row["started_at"]))
        info["age_s"] = (now - info["heartbeat_at"]).total_seconds()
        return info

    def acquire_lease(self, host: str, pid: int, token: str, mode: str, version: str, stale_s: int = 30) -> tuple[bool, dict | None]:
        t = s.engine_lease
        with self.engine.begin() as conn:
            now = db_now(conn)
            row = conn.execute(select(t).where(t.c.id == 1)).mappings().first()
            if row is None:
                try:
                    conn.execute(insert(t).values(id=1, host=host, pid=pid, token=token, started_at=now,
                                                  heartbeat_at=now, version=version, mode=mode))
                    return True, None
                except IntegrityError:
                    return False, None
            beat = _parse_dt(row["heartbeat_at"])
            alive = (now - beat).total_seconds() < stale_s
            if alive and row["token"] != token:
                return False, dict(row, age_s=(now - beat).total_seconds())
            # Compara só o token (texto). Comparar DATETIME por igualdade falha no SQL Server
            # por diferença de precisão entre DATETIME e o parâmetro enviado pelo driver.
            r = conn.execute(update(t).where(and_(t.c.id == 1, t.c.token == row["token"]))
                             .values(host=host, pid=pid, token=token, started_at=now, heartbeat_at=now,
                                     version=version, mode=mode))
            return r.rowcount == 1, None

    def heartbeat(self, token: str) -> bool:
        t = s.engine_lease
        with self.engine.begin() as conn:
            now = db_now(conn)
            r = conn.execute(update(t).where(and_(t.c.id == 1, t.c.token == token)).values(heartbeat_at=now))
            return r.rowcount == 1

    def release_lease(self, token: str) -> None:
        t = s.engine_lease
        with self.engine.begin() as conn:
            conn.execute(update(t).where(and_(t.c.id == 1, t.c.token == token))
                         .values(heartbeat_at=datetime(2000, 1, 1)))


def _chunks(items: list, n: int):
    for i in range(0, len(items), n):
        yield items[i : i + n]
