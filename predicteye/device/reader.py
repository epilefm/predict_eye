"""Leitura de grandezas e comando do relé de um slave, usando um Profile."""

from __future__ import annotations

import time

from ..modbus.client import ModbusClient, ModbusProtocolError
from ..modbus.codec import decode, scaled
from .profile import Profile, plan_reads

# chave do perfil → chave da amostra
SAMPLE_KEYS = {
    "voltage": "voltage_v",
    "current": "current_a",
    "power": "power_w",
    "energy": "energy_kwh",
    "temperature": "temp_c",
    "power_factor": "pf",
    "relay_state": "relay_on",
}


def read_slave(client: ModbusClient, profile: Profile, slave_no: int) -> dict:
    """Lê todas as grandezas ativas. Propaga exceções Modbus para o chamador."""
    sample: dict = {}
    points = profile.active_points()
    for block in plan_reads(profile, slave_no):
        raw = client.read(block.fc, block.unit, block.start, block.count)
        for key in block.keys:
            p = points[key]
            rel = profile.address_for(slave_no, p.address) - block.start
            values = raw[rel : rel + p.count]
            if len(values) < p.count:
                raise ModbusProtocolError(f"Leitura incompleta para {key}")
            if block.fc in (1, 2):
                value = bool(values[0])
            else:
                value = scaled(decode(values, p.type, p.word_order, p.bit), p.scale, p.offset)
            sample[SAMPLE_KEYS.get(key, key)] = value
    if "relay_on" in sample:
        sample["relay_on"] = bool(sample["relay_on"])
    derive_power(sample, profile)
    return sample


def derive_power(sample: dict, profile: Profile) -> None:
    """Módulo sem potência medida: potência = corrente × tensão × fator de potência.

    Usa a tensão e o FP lidos quando existem e são plausíveis; senão, os nominais do perfil.
    """
    if not profile.derives_power() or sample.get("power_w") is not None:
        return
    i = sample.get("current_a")
    if i is None:
        return
    v = sample.get("voltage_v")
    if v is None or not 50 <= v <= 1000:
        v = profile.nominal_voltage_v
    pf = sample.get("pf")
    if pf is None or not 0.1 <= pf <= 1.0:
        pf = profile.nominal_pf
    sample["power_w"] = max(0.0, float(i)) * v * pf


def read_relay(client: ModbusClient, profile: Profile, slave_no: int) -> bool | None:
    p = profile.points.get("relay_state")
    if p is None or not p.enabled:
        return None
    unit = profile.unit_for(slave_no)
    addr = profile.address_for(slave_no, p.address)
    raw = client.read(p.fc, unit, addr, p.count)
    if p.fc in (1, 2):
        return bool(raw[0])
    return bool(scaled(decode(raw, p.type, p.word_order, p.bit), p.scale, p.offset))


class RelayVerifyError(Exception):
    pass


def write_relay(client: ModbusClient, profile: Profile, slave_no: int, on: bool) -> bool | None:
    """Envia o comando e, se o perfil pedir, confirma lendo o estado de volta.

    Retorna o estado confirmado (ou None se o perfil não tem leitura do relé).
    Lança RelayVerifyError se o estado lido não bate com o pedido.
    """
    r = profile.relay
    if not r.enabled:
        raise RelayVerifyError("Este perfil não tem comando de relé configurado.")
    unit = profile.unit_for(slave_no)
    addr = profile.address_for(slave_no, r.address)
    if r.fc == 5:
        coil_value = bool(r.on_value) if on else bool(r.off_value)
        client.write_coil(unit, addr, coil_value)
    else:
        client.write_register(unit, addr, int(r.on_value if on else r.off_value))

    if not profile.verify_after_write:
        return None
    time.sleep(max(0, profile.verify_delay_ms) / 1000.0)
    state = read_relay(client, profile, slave_no)
    if state is None:
        return None
    if state != on:
        # Uma segunda leitura: alguns relés demoram um ciclo para refletir.
        time.sleep(max(0.2, profile.verify_delay_ms / 1000.0))
        state = read_relay(client, profile, slave_no)
        if state != on:
            raise RelayVerifyError(
                f"Comando enviado, mas o relé continua {'ligado' if state else 'desligado'}."
            )
    return state
