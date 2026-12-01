"""Testes da camada Modbus.

O cliente é testado contra o servidor do pymodbus (implementação independente,
evita o erro de "testar o código contra ele mesmo") e contra o nosso simulador,
nos dois enquadramentos (Modbus TCP e RTU sobre TCP), incluindo falhas.
"""

import asyncio
import socket
import threading
import time

import pytest

from predicteye.modbus.client import (
    ModbusClient,
    ModbusConnectionError,
    ModbusExceptionResponse,
    ModbusTimeout,
    crc16,
)
from predicteye.modbus.codec import decode, encode, interpretations
from predicteye.modbus.server import ModbusServer
from predicteye.device.profile import Profile, Point, RelayWrite, default_wyes_profile, plan_reads
from predicteye.device.reader import read_slave, write_relay, RelayVerifyError
from predicteye.device.simulator import WyesSimulator
from predicteye.device import diagnostics


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------------------------------------------------------- referência pymodbus

class PymodbusRef:
    """Sobe um servidor pymodbus numa thread com loop asyncio próprio."""

    def __init__(self, framing: str):
        from pymodbus import FramerType
        from pymodbus.server import ModbusTcpServer
        from pymodbus.simulator import DataType, SimData, SimDevice

        self.port = free_port()

        def device(dev_id: int):
            co = [SimData(0, count=200, values=False, datatype=DataType.BITS)]
            di = [SimData(0, count=200, values=False, datatype=DataType.BITS)]
            hr = [SimData(0, values=[2205, 1234, 2700, 0, 50000, 451] + [0] * 194, datatype=DataType.REGISTERS)]
            ir = [SimData(0, values=[7] * 200, datatype=DataType.REGISTERS)]
            return SimDevice(id=dev_id, simdata=(co, di, hr, ir))

        ctx = [device(1), device(2)]
        framer = FramerType.SOCKET if framing == "tcp" else FramerType.RTU
        self.loop = asyncio.new_event_loop()
        self.server = None

        async def make():
            self.server = ModbusTcpServer(ctx, framer=framer, address=("127.0.0.1", self.port))
            await self.server.serve_forever()

        def run():
            asyncio.set_event_loop(self.loop)
            try:
                self.loop.run_until_complete(make())
            except Exception:
                pass

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("servidor pymodbus não subiu")

    def stop(self):
        if self.server is not None:
            fut = asyncio.run_coroutine_threadsafe(self.server.shutdown(), self.loop)
            try:
                fut.result(3)
            except Exception:
                pass


@pytest.mark.parametrize("framing", ["tcp", "rtu"])
def test_client_against_pymodbus(framing):
    ref = PymodbusRef(framing)
    try:
        c = ModbusClient("127.0.0.1", ref.port, framing=framing, timeout=2)
        regs = c.read_holding_registers(1, 0, 6)
        assert regs == [2205, 1234, 2700, 0, 50000, 451]
        assert c.read_input_registers(1, 0, 3) == [7, 7, 7]
        c.write_coil(1, 4, True)
        assert c.read_coils(1, 0, 8) == [False, False, False, False, True, False, False, False]
        c.write_register(1, 10, 4321)
        assert c.read_holding_registers(1, 10, 1) == [4321]
        c.write_registers(1, 20, [1, 2, 3])
        assert c.read_holding_registers(1, 20, 3) == [1, 2, 3]
        with pytest.raises(ModbusExceptionResponse) as ei:
            c.read_holding_registers(1, 190, 50)  # passa do fim do bloco
        assert ei.value.code == 2
        c.close()
    finally:
        ref.stop()


def test_crc16_known_vector():
    # Exemplo clássico: 01 03 00 00 00 0A → CRC C5CD (bytes CD C5)
    assert crc16(bytes.fromhex("01030000000A")) == 0xCDC5


@pytest.mark.parametrize("framing", ["tcp", "rtu"])
def test_own_server_roundtrip_and_silent_unit(framing):
    srv = ModbusServer(framing=framing).start()
    try:
        srv.unit(3).holding.update({0: 11, 1: 22})
        c = ModbusClient("127.0.0.1", srv.port, framing=framing, timeout=0.4)
        assert c.read_holding_registers(3, 0, 2) == [11, 22]
        t0 = time.monotonic()
        with pytest.raises(ModbusTimeout):
            c.read_holding_registers(9, 0, 1)  # unit inexistente: silêncio
        assert time.monotonic() - t0 < 1.5
        # Depois de um timeout a conexão continua utilizável
        assert c.read_holding_registers(3, 1, 1) == [22]
        c.close()
    finally:
        srv.stop()


@pytest.mark.parametrize("framing", ["tcp", "rtu"])
def test_late_response_is_discarded(framing):
    """Resposta que chega depois do prazo não pode ser confundida com a próxima."""
    srv = ModbusServer(framing=framing).start()
    try:
        srv.unit(1).holding.update({0: 100, 5: 555})
        c = ModbusClient("127.0.0.1", srv.port, framing=framing, timeout=0.3)
        srv.response_delay = 0.5
        with pytest.raises(ModbusTimeout):
            c.read_holding_registers(1, 0, 1)
        srv.response_delay = 0.0
        time.sleep(0.4)  # a resposta atrasada (100) chega agora no socket
        assert c.read_holding_registers(1, 5, 1) == [555]
        c.close()
    finally:
        srv.stop()


def test_gateway_exception_maps_to_timeout():
    srv = ModbusServer(framing="tcp")
    srv.gateway_exceptions = True
    srv.start()
    try:
        c = ModbusClient("127.0.0.1", srv.port, timeout=0.5)
        with pytest.raises(ModbusTimeout):
            c.read_holding_registers(7, 0, 1)
        c.close()
    finally:
        srv.stop()


def test_connection_refused_and_drop():
    port = free_port()
    c = ModbusClient("127.0.0.1", port, timeout=0.5, connect_timeout=1)
    with pytest.raises(ModbusConnectionError):
        c.read_holding_registers(1, 0, 1)
    srv = ModbusServer(port=0).start()
    try:
        srv.unit(1).holding[0] = 1
        c = ModbusClient("127.0.0.1", srv.port, timeout=0.5)
        assert c.read_holding_registers(1, 0, 1) == [1]
        srv.drop_clients()  # o módulo derruba a conexão
        time.sleep(0.1)
        with pytest.raises((ModbusConnectionError, ModbusTimeout)):
            c.read_holding_registers(1, 0, 1)
        # O próximo pedido reconecta sozinho
        assert c.read_holding_registers(1, 0, 1) == [1]
        c.close()
    finally:
        srv.stop()


def test_wrong_framing_is_detected():
    """Cliente TCP falando com módulo RTU (e vice-versa) não pode travar."""
    srv = ModbusServer(framing="rtu").start()
    try:
        srv.unit(1).holding[0] = 9
        c = ModbusClient("127.0.0.1", srv.port, framing="tcp", timeout=0.5)
        with pytest.raises(Exception):
            c.read_holding_registers(1, 0, 1)
        c.close()
        res = diagnostics.detect_protocol("127.0.0.1", srv.port, timeout=0.4)
        assert res.responded and res.framing == "rtu"
    finally:
        srv.stop()


# ---------------------------------------------------------------- codec

@pytest.mark.parametrize("dtype,value", [("uint16", 65000), ("int16", -1234), ("uint32", 3_000_000_000),
                                         ("int32", -70000), ("float32", 3.5)])
@pytest.mark.parametrize("order", ["ABCD", "CDAB", "BADC", "DCBA"])
def test_codec_roundtrip(dtype, value, order):
    assert decode(encode(value, dtype, order), dtype, order) == pytest.approx(value)


def test_codec_bit_and_interpretations():
    assert decode([0b100], "bit", bit=2) is True
    assert decode([0b100], "bit", bit=1) is False
    info = interpretations([0x4148, 0x0000], 0)
    assert info["float32 ABCD"] == "12.5"
    assert info["int16"] == str(0x4148)


# ---------------------------------------------------------------- perfil e leitura

def test_plan_reads_groups_contiguous_points():
    blocks = plan_reads(default_wyes_profile(), 5)
    fc3 = [b for b in blocks if b.fc == 3]
    assert len(fc3) == 1 and fc3[0].start == 0 and fc3[0].count == 7 and fc3[0].unit == 5
    assert any(b.fc == 1 for b in blocks)


def test_block_addressing():
    p = default_wyes_profile()
    p.addressing, p.fixed_unit, p.block_stride = "block", 1, 20
    blocks = plan_reads(p, 3)
    assert all(b.unit == 1 for b in blocks)
    assert min(b.start for b in blocks if b.fc == 3) == 40


def test_profile_validation_and_json():
    p = default_wyes_profile()
    assert p.validate() == []
    q = Profile.from_json(p.to_json())
    assert q == p
    p.relay = RelayWrite(fc=6, address=1, on_value=1, off_value=1)
    p.points["voltage"] = Point(fc=1, address=0)
    errs = p.validate()
    assert any("relé" in e for e in errs) and any("Tensão" in e for e in errs)


@pytest.mark.parametrize("framing", ["tcp", "rtu"])
def test_simulator_read_and_relay(framing):
    sim = WyesSimulator({1: 2000, 2: 500}, framing=framing, seed=1).start()
    try:
        c = ModbusClient("127.0.0.1", sim.port, framing=framing, timeout=1)
        s = read_slave(c, sim.profile, 1)
        assert s["relay_on"] is True
        assert 200 < s["voltage_v"] < 240
        assert s["power_w"] > 1000
        assert s["energy_kwh"] > 0
        assert write_relay(c, sim.profile, 1, False) is False
        sim.update()
        s = read_slave(c, sim.profile, 1)
        assert s["relay_on"] is False and s["power_w"] < 10
        assert write_relay(c, sim.profile, 1, True) is True
        c.close()
    finally:
        sim.stop()


def test_relay_verify_detects_stuck_relay():
    sim = WyesSimulator({1: 1000}, seed=2).start()
    try:
        # Relé "travado": o perfil escreve num endereço e lê de outro que não muda.
        sim.profile.points["relay_state"] = Point(fc=1, address=9, type="bool")
        sim.profile.verify_delay_ms = 50
        c = ModbusClient("127.0.0.1", sim.port, timeout=1)
        with pytest.raises(RelayVerifyError):
            write_relay(c, sim.profile, 1, True)
        c.close()
    finally:
        sim.stop()


def test_diagnostics_scan_units_and_ports():
    sim = WyesSimulator({1: 100, 2: 100, 4: 100}, seed=3).start()
    try:
        found = diagnostics.scan_units("127.0.0.1", sim.port, "tcp", list(range(1, 6)), timeout=0.2)
        assert [r.unit for r in found if r.present] == [1, 2, 4]
        ports = diagnostics.scan_ports("127.0.0.1", [sim.port, free_port()], timeout=0.5)
        assert ports[0].open and ports[0].port == sim.port and not ports[1].open
    finally:
        sim.stop()


def test_validate_host():
    assert diagnostics.validate_host("192.168.0.10") is None
    assert diagnostics.validate_host("") is not None
    assert diagnostics.validate_host("192.168.0") is not None
    assert diagnostics.validate_host("10.1.300.4") is not None
    assert diagnostics.validate_host("servidor-01") is None
