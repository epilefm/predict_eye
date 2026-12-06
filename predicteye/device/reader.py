"""Leitura de grandezas e comando do relé de um slave, usando um Profile."""

from __future__ import annotations

import math
import time

from ..modbus.client import ModbusClient, ModbusExceptionResponse, ModbusProtocolError
from ..modbus.codec import decode, scaled
from .profile import Profile, plan_reads

# chave do perfil → chave da amostra
SAMPLE_KEYS = {
    "voltage": "voltage_v",
    "current": "current_a",
    "current_2": "current_2_a",
    "current_3": "current_3_a",
    "power": "power_w",
    "energy": "energy_kwh",
    "temperature": "temp_c",
    "power_factor": "pf",
    "relay_state": "relay_on",
}


def read_slave(client: ModbusClient, profile: Profile, slave_no: int) -> dict:
    """Lê todas as grandezas ativas.

    Um endereço que o módulo recusa (exceção Modbus) não derruba as outras medidas: aquele bloco
    fica de fora e é listado em sample["_unreadable"]. Só se TODOS os blocos forem recusados a
    exceção sobe. Falta de resposta e conexão caída sobem sempre (o slave não está respondendo).
    """
    sample: dict = {}
    points = profile.active_points()
    blocks = plan_reads(profile, slave_no)
    refused: list[tuple] = []
    for block in blocks:
        try:
            raw = client.read(block.fc, block.unit, block.start, block.count)
        except ModbusExceptionResponse as exc:
            refused.append((block, exc))
            continue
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
    if refused and len(refused) == len(blocks):
        raise refused[0][1]
    if refused:
        sample["_unreadable"] = sorted({k for b, _ in refused for k in b.keys})
    if "relay_on" in sample:
        sample["relay_on"] = bool(sample["relay_on"])
    combine_currents(sample, profile)
    derive_power(sample, profile)
    return sample


def combine_currents(sample: dict, profile: Profile) -> None:
    """Equipamento com mais de uma medição de corrente (uma por fase): a corrente é a SOMA.

    As medições ficam em sample["current_parts"] (na ordem 1, 2, 3; None = não lida) para a tela
    mostrar de onde veio o total. Com uma medição só, nada muda.
    """
    keys = profile.current_keys()
    extra = [SAMPLE_KEYS[k] for k in keys if k != "current"]
    if not extra:
        return
    parts = [sample.pop(SAMPLE_KEYS[k], None) if k != "current" else sample.get("current_a") for k in keys]
    sample.pop("current_a", None)
    got = [float(x) for x in parts if x is not None]
    if got:
        sample["current_a"] = sum(got)
    sample["current_parts"] = [None if x is None else float(x) for x in parts]


def derive_power(sample: dict, profile: Profile) -> None:
    """Módulo sem potência medida: potência = corrente × tensão × fator de potência.

    Com várias medições (uma por fase) usa a MÉDIA delas: no monofásico/bifásico a corrente que passa
    é uma só; no trifásico, potência = √3 × tensão entre fases × corrente média × FP.
    Usa a tensão e o FP lidos quando existem e são plausíveis; senão, os nominais do perfil.
    """
    if not profile.derives_power() or sample.get("power_w") is not None:
        return
    parts = [x for x in (sample.get("current_parts") or []) if x is not None]
    i = (sum(parts) / len(parts)) if parts else sample.get("current_a")
    if i is None:
        return
    v = sample.get("voltage_v")
    if v is None or not 50 <= v <= 1000:
        v = profile.nominal_voltage_v
    pf = sample.get("pf")
    if pf is None or not 0.1 <= pf <= 1.0:
        pf = profile.nominal_pf
    sample["power_w"] = max(0.0, float(i)) * v * pf * (math.sqrt(3) if profile.three_phase else 1.0)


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
    if r.unlock_enabled:
        # destrava a escrita remota antes do comando (controladores com "write lock")
        client.write_register(unit, profile.address_for(slave_no, r.unlock_address), int(r.unlock_value))
        time.sleep(0.05)
    if r.fc == 5:
        coil_value = bool(r.on_value) if on else bool(r.off_value)
        client.write_coil(unit, addr, coil_value)
    elif r.fc == 16:
        client.write_registers(unit, addr, [int(r.on_value if on else r.off_value)])
    else:
        client.write_register(unit, addr, int(r.on_value if on else r.off_value))

    if not profile.verify_after_write:
        return None
    time.sleep(max(0, profile.verify_delay_ms) / 1000.0)
    try:
        state = read_relay(client, profile, slave_no)
    except ModbusExceptionResponse:
        # O módulo não aceita a leitura do estado (ex.: não tem a função 01). O comando foi
        # enviado e aceito; só não dá para confirmar por aqui.
        return None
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
