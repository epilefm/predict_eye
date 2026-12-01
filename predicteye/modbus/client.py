"""Cliente Modbus mínimo e robusto, sem dependências externas.

Suporta dois enquadramentos sobre a mesma conexão TCP:
  * "tcp" — Modbus TCP padrão (cabeçalho MBAP), porta típica 502;
  * "rtu" — Modbus RTU encapsulado em TCP (quadro RTU + CRC dentro do socket).
    É o modo usado por conversores serial→Ethernet como o ezTCP (Sollae) quando
    configurados em modo transparente (T2S).

Princípios:
  * Toda operação tem prazo (deadline). Nada bloqueia para sempre.
  * Respostas atrasadas de pedidos anteriores são descartadas (ID de transação
    no TCP; limpeza do buffer antes de cada pedido no RTU).
  * Erros são classificados para o motor decidir o que fazer:
      ModbusConnectionError → a conexão caiu / não abriu (master offline)
      ModbusTimeout         → o slave não respondeu (slave offline)
      ModbusExceptionResponse → o slave respondeu com erro (online, mapa errado)
      ModbusProtocolError   → resposta corrompida / protocolo incompatível
  * Não é thread-safe por projeto: cada conexão pertence a uma única thread.
"""

from __future__ import annotations

import socket
import struct
import time

# ---------------------------------------------------------------------------
# Exceções
# ---------------------------------------------------------------------------


class ModbusError(Exception):
    """Erro base de comunicação Modbus."""


class ModbusConnectionError(ModbusError):
    """Não foi possível conectar ou a conexão foi perdida."""


class ModbusTimeout(ModbusError):
    """O dispositivo não respondeu dentro do prazo."""


class ModbusProtocolError(ModbusError):
    """Resposta malformada, CRC inválido ou protocolo incompatível."""


EXCEPTION_TEXT = {
    1: "função não suportada pelo dispositivo",
    2: "endereço de registrador inválido (confira o mapa de registradores)",
    3: "valor inválido para este registrador",
    4: "falha interna no dispositivo",
    5: "pedido aceito, processamento demorado",
    6: "dispositivo ocupado, tente novamente",
    8: "erro de paridade de memória no dispositivo",
    10: "gateway sem caminho para o slave",
    11: "o slave não respondeu ao gateway",
}


class ModbusExceptionResponse(ModbusError):
    """O dispositivo respondeu, mas com um código de exceção Modbus."""

    def __init__(self, function: int, code: int):
        self.function = function
        self.code = code
        text = EXCEPTION_TEXT.get(code, "exceção desconhecida")
        super().__init__(f"Exceção Modbus {code} na função {function}: {text}")


class ModbusGatewayTimeout(ModbusTimeout):
    """Exceções 10/11: o master (gateway) respondeu que o slave não respondeu."""

    def __init__(self, code: int):
        self.code = code
        super().__init__(EXCEPTION_TEXT.get(code, "gateway sem resposta do slave"))


# ---------------------------------------------------------------------------
# CRC16 Modbus (polinômio 0xA001, valor inicial 0xFFFF)
# ---------------------------------------------------------------------------

_CRC_TABLE: list[int] = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0xA001 if _c & 1 else _c >> 1
    _CRC_TABLE.append(_c)


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc = (crc >> 8) ^ _CRC_TABLE[(crc ^ b) & 0xFF]
    return crc


def _with_crc(frame: bytes) -> bytes:
    return frame + struct.pack("<H", crc16(frame))


# ---------------------------------------------------------------------------
# Cliente
# ---------------------------------------------------------------------------

READ_FUNCS = (1, 2, 3, 4)
WRITE_SINGLE_FUNCS = (5, 6)
WRITE_MULTI_FUNCS = (15, 16)
FRAMINGS = ("tcp", "rtu")


class ModbusClient:
    def __init__(
        self,
        host: str,
        port: int = 502,
        framing: str = "tcp",
        timeout: float = 1.0,
        connect_timeout: float = 3.0,
    ):
        if framing not in FRAMINGS:
            raise ValueError(f"Enquadramento inválido: {framing!r}")
        self.host = host
        self.port = int(port)
        self.framing = framing
        self.timeout = float(timeout)
        self.connect_timeout = float(connect_timeout)
        self._sock: socket.socket | None = None
        self._tid = 0
        self.last_latency_ms: float | None = None

    # -- conexão -----------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def connect(self) -> None:
        if self._sock is not None:
            return
        try:
            sock = socket.create_connection((self.host, self.port), timeout=self.connect_timeout)
        except socket.timeout as exc:
            raise ModbusConnectionError(
                f"Tempo esgotado ao conectar em {self.host}:{self.port}"
            ) from exc
        except OSError as exc:
            raise ModbusConnectionError(
                f"Não foi possível conectar em {self.host}:{self.port} ({_os_reason(exc)})"
            ) from exc
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
        self._sock = sock

    def close(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def __enter__(self) -> "ModbusClient":
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- API pública -------------------------------------------------------

    def read_coils(self, unit: int, address: int, count: int = 1) -> list[bool]:
        return self._read_bits(1, unit, address, count)

    def read_discrete_inputs(self, unit: int, address: int, count: int = 1) -> list[bool]:
        return self._read_bits(2, unit, address, count)

    def read_holding_registers(self, unit: int, address: int, count: int = 1) -> list[int]:
        return self._read_registers(3, unit, address, count)

    def read_input_registers(self, unit: int, address: int, count: int = 1) -> list[int]:
        return self._read_registers(4, unit, address, count)

    def read(self, function: int, unit: int, address: int, count: int) -> list:
        if function in (1, 2):
            return self._read_bits(function, unit, address, count)
        if function in (3, 4):
            return self._read_registers(function, unit, address, count)
        raise ValueError(f"Função de leitura inválida: {function}")

    def write_coil(self, unit: int, address: int, value: bool) -> None:
        _check_addr(address)
        data = struct.pack(">HH", address, 0xFF00 if value else 0x0000)
        resp = self._request(unit, bytes([5]) + data)
        if resp[1:5] != data:
            raise ModbusProtocolError("Eco inválido na escrita de coil")

    def write_register(self, unit: int, address: int, value: int) -> None:
        _check_addr(address)
        if not 0 <= int(value) <= 0xFFFF:
            raise ValueError("Valor de registrador deve estar entre 0 e 65535")
        data = struct.pack(">HH", address, int(value))
        resp = self._request(unit, bytes([6]) + data)
        if resp[1:5] != data:
            raise ModbusProtocolError("Eco inválido na escrita de registrador")

    def write_registers(self, unit: int, address: int, values: list[int]) -> None:
        _check_addr(address)
        if not 1 <= len(values) <= 123:
            raise ValueError("Quantidade de registradores deve estar entre 1 e 123")
        payload = b"".join(struct.pack(">H", int(v) & 0xFFFF) for v in values)
        pdu = bytes([16]) + struct.pack(">HHB", address, len(values), len(payload)) + payload
        resp = self._request(unit, pdu)
        if resp[1:5] != struct.pack(">HH", address, len(values)):
            raise ModbusProtocolError("Eco inválido na escrita múltipla")

    # -- leitura -----------------------------------------------------------

    def _read_registers(self, function: int, unit: int, address: int, count: int) -> list[int]:
        _check_addr(address)
        if not 1 <= count <= 125:
            raise ValueError("Quantidade de registradores deve estar entre 1 e 125")
        resp = self._request(unit, struct.pack(">BHH", function, address, count))
        byte_count = resp[1]
        if byte_count != count * 2 or len(resp) != 2 + byte_count:
            raise ModbusProtocolError(
                f"Resposta com tamanho inesperado ({byte_count} bytes para {count} registradores)"
            )
        return list(struct.unpack(f">{count}H", resp[2:]))

    def _read_bits(self, function: int, unit: int, address: int, count: int) -> list[bool]:
        _check_addr(address)
        if not 1 <= count <= 2000:
            raise ValueError("Quantidade de bits deve estar entre 1 e 2000")
        resp = self._request(unit, struct.pack(">BHH", function, address, count))
        byte_count = resp[1]
        if byte_count != (count + 7) // 8 or len(resp) != 2 + byte_count:
            raise ModbusProtocolError("Resposta de bits com tamanho inesperado")
        bits: list[bool] = []
        for byte in resp[2:]:
            for i in range(8):
                bits.append(bool(byte >> i & 1))
        return bits[:count]

    # -- transporte --------------------------------------------------------

    def _request(self, unit: int, pdu: bytes) -> bytes:
        if not 0 <= unit <= 255:
            raise ValueError("Unit ID deve estar entre 0 e 255")
        self.connect()
        assert self._sock is not None
        function = pdu[0]
        started = time.perf_counter()
        deadline = time.monotonic() + self.timeout
        try:
            if self.framing == "tcp":
                resp = self._exchange_tcp(unit, pdu, deadline)
            else:
                resp = self._exchange_rtu(unit, pdu, deadline)
        except (ConnectionError, BrokenPipeError) as exc:
            self.close()
            raise ModbusConnectionError(f"Conexão perdida com {self.host}:{self.port}") from exc
        except OSError as exc:
            if isinstance(exc, socket.timeout):
                raise ModbusTimeout(f"Unit {unit} não respondeu em {self.timeout:.1f}s") from exc
            self.close()
            raise ModbusConnectionError(
                f"Erro de rede com {self.host}:{self.port} ({_os_reason(exc)})"
            ) from exc
        self.last_latency_ms = (time.perf_counter() - started) * 1000.0

        rfunc = resp[0]
        if rfunc == function | 0x80:
            code = resp[1] if len(resp) > 1 else 0
            if code in (10, 11):
                raise ModbusGatewayTimeout(code)
            raise ModbusExceptionResponse(function, code)
        if rfunc != function:
            raise ModbusProtocolError(f"Função na resposta ({rfunc}) difere do pedido ({function})")
        return resp

    def _send(self, data: bytes) -> None:
        assert self._sock is not None
        self._sock.settimeout(self.timeout)
        self._sock.sendall(data)

    def _recv_exact(self, n: int, deadline: float) -> bytes:
        assert self._sock is not None
        buf = bytearray()
        while len(buf) < n:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout()
            self._sock.settimeout(remaining)
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionResetError("conexão fechada pelo dispositivo")
            buf.extend(chunk)
        return bytes(buf)

    def _drain(self) -> int:
        """Descarta bytes pendentes (respostas atrasadas de pedidos anteriores)."""
        assert self._sock is not None
        drained = 0
        self._sock.setblocking(False)
        try:
            while True:
                try:
                    chunk = self._sock.recv(4096)
                except (BlockingIOError, InterruptedError):
                    break
                if not chunk:
                    raise ConnectionResetError("conexão fechada pelo dispositivo")
                drained += len(chunk)
                if drained > 1 << 16:
                    break
        finally:
            self._sock.setblocking(True)
        return drained

    def _exchange_tcp(self, unit: int, pdu: bytes, deadline: float) -> bytes:
        self._tid = (self._tid + 1) & 0xFFFF
        tid = self._tid
        self._send(struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu)
        while True:
            header = self._recv_exact(7, deadline)
            rtid, proto, length, runit = struct.unpack(">HHHB", header)
            if proto != 0 or not 2 <= length <= 254:
                # Fluxo dessincronizado ou o dispositivo não fala Modbus TCP.
                self.close()
                raise ModbusProtocolError(
                    "Cabeçalho Modbus TCP inválido — o dispositivo pode usar RTU sobre TCP"
                )
            body = self._recv_exact(length - 1, deadline)
            if rtid != tid:
                continue  # resposta atrasada de um pedido anterior: descarta
            if runit != unit and unit != 0:
                continue
            if not body:
                raise ModbusProtocolError("Resposta vazia")
            return body

    def _exchange_rtu(self, unit: int, pdu: bytes, deadline: float) -> bytes:
        self._drain()
        self._send(_with_crc(bytes([unit]) + pdu))
        function = pdu[0]
        while True:
            head = self._recv_exact(2, deadline)
            runit, rfunc = head[0], head[1]
            if rfunc & 0x80:
                rest = self._recv_exact(3, deadline)
            elif rfunc in READ_FUNCS:
                bc = self._recv_exact(1, deadline)
                rest = bc + self._recv_exact(bc[0] + 2, deadline)
            elif rfunc in WRITE_SINGLE_FUNCS or rfunc in WRITE_MULTI_FUNCS:
                rest = self._recv_exact(6, deadline)
            else:
                self._drain()
                raise ModbusProtocolError(
                    f"Função desconhecida na resposta RTU ({rfunc}) — protocolo incompatível?"
                )
            frame = head + rest
            if crc16(frame[:-2]) != struct.unpack("<H", frame[-2:])[0]:
                self._drain()
                raise ModbusProtocolError("CRC inválido na resposta RTU")
            if runit != unit or (rfunc & 0x7F) != function:
                continue  # quadro de outro pedido: descarta e continua esperando
            return frame[1:-2]


def _check_addr(address: int) -> None:
    if not 0 <= int(address) <= 0xFFFF:
        raise ValueError("Endereço deve estar entre 0 e 65535")


def _os_reason(exc: OSError) -> str:
    win = getattr(exc, "winerror", None)
    if win == 10061 or isinstance(exc, ConnectionRefusedError):
        return "conexão recusada: porta fechada ou já em uso por outro programa"
    if win in (10060,):
        return "sem resposta do endereço"
    if win in (10065, 10051):
        return "rede ou host inalcançável"
    if isinstance(exc, socket.gaierror):
        return "endereço inválido"
    return exc.strerror or str(exc)
