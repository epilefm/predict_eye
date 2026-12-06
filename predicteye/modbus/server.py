"""Servidor Modbus simples (TCP ou RTU sobre TCP) para o simulador e os testes.

Não é para produção: atende o suficiente para imitar um master WYES com slaves.
Cada slave (unit) tem coils e registradores próprios. Unidades não cadastradas
não respondem (como um slave desligado atrás de um gateway).
"""

from __future__ import annotations

import socket
import struct
import threading
import time
from typing import Callable

from .client import crc16


class UnitMemory:
    def __init__(self):
        self.coils: dict[int, bool] = {}
        self.discrete: dict[int, bool] = {}
        self.holding: dict[int, int] = {}
        self.input: dict[int, int] = {}
        self.lock = threading.RLock()
        self.max_address = 999  # acima disso responde "endereço inválido"


WriteHook = Callable[[int, str, int, int], None]  # unit, kind('coil'|'holding'), address, value


class ModbusServer:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        framing: str = "tcp",
        max_connections: int = 8,
    ):
        self.host = host
        self.framing = framing
        self.units: dict[int, UnitMemory] = {}
        self.silent_units: set[int] = set()      # existem mas não respondem
        self.response_delay = 0.0                 # atraso artificial (s)
        self.gateway_exceptions = False           # unit ausente → exceção 11 (só TCP)
        self.max_read_registers = 125             # aparelhos simples aceitam menos por pedido (→ exceção 3)
        self.unsupported_functions: set[int] = set()  # ex.: {1, 2, 5}: módulo sem coils (→ exceção 1)
        self.max_connections = max_connections
        self.on_write: WriteHook | None = None
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, port))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._clients: list[socket.socket] = []
        self._clients_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.request_count = 0

    # -- ciclo de vida -----------------------------------------------------

    def start(self) -> "ModbusServer":
        self._thread = threading.Thread(target=self._accept_loop, name=f"modbus-srv-{self.port}", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self.drop_clients()
        if self._thread:
            self._thread.join(2)

    def drop_clients(self) -> None:
        with self._clients_lock:
            for c in self._clients:
                try:
                    c.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    c.close()
                except OSError:
                    pass
            self._clients.clear()

    def unit(self, unit_id: int) -> UnitMemory:
        if unit_id not in self.units:
            self.units[unit_id] = UnitMemory()
        return self.units[unit_id]

    # -- rede --------------------------------------------------------------

    def _accept_loop(self) -> None:
        self._sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._clients_lock:
                if len(self._clients) >= self.max_connections:
                    # Imita conversores que aceitam só N conexões simultâneas.
                    conn.close()
                    continue
                self._clients.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        buf = bytearray()
        try:
            conn.settimeout(0.5)   # dentro do try: stop() pode fechar a conexão antes desta linha
            while not self._stop.is_set():
                try:
                    data = conn.recv(4096)
                except socket.timeout:
                    if self.framing == "rtu":
                        buf.clear()  # silêncio = fim de quadro no RTU
                    continue
                if not data:
                    break
                buf.extend(data)
                while True:
                    frame = self._extract(buf)
                    if frame is None:
                        break
                    reply = self._handle_frame(frame)
                    if reply:
                        if self.response_delay:
                            time.sleep(self.response_delay)
                        conn.sendall(reply)
        except OSError:
            pass
        finally:
            with self._clients_lock:
                if conn in self._clients:
                    self._clients.remove(conn)
            try:
                conn.close()
            except OSError:
                pass

    def _extract(self, buf: bytearray) -> bytes | None:
        if self.framing == "tcp":
            if len(buf) < 7:
                return None
            length = struct.unpack(">H", buf[4:6])[0]
            total = 6 + length
            if len(buf) < total:
                return None
            frame = bytes(buf[:total])
            del buf[:total]
            return frame
        # RTU: pedidos têm tamanho determinado pela função
        if len(buf) < 2:
            return None
        func = buf[1]
        if func in (1, 2, 3, 4, 5, 6):
            total = 8
        elif func in (15, 16):
            if len(buf) < 7:
                return None
            total = 7 + buf[6] + 2
        else:
            buf.clear()
            return None
        if len(buf) < total:
            return None
        frame = bytes(buf[:total])
        del buf[:total]
        if crc16(frame[:-2]) != struct.unpack("<H", frame[-2:])[0]:
            return None
        return frame

    def _handle_frame(self, frame: bytes) -> bytes | None:
        self.request_count += 1
        tid = 0
        if self.framing == "tcp":
            tid, _proto, _len, unit = struct.unpack(">HHHB", frame[:7])
            pdu = frame[7:]
        else:
            unit = frame[0]
            pdu = frame[1:-2]
        mem = self.units.get(unit)
        if mem is None or unit in self.silent_units:
            if self.framing == "tcp" and self.gateway_exceptions and mem is None:
                resp_pdu = bytes([pdu[0] | 0x80, 11])
            else:
                return None
        else:
            resp_pdu = self._handle_pdu(unit, mem, pdu)
        if self.framing == "tcp":
            return struct.pack(">HHHB", tid, 0, len(resp_pdu) + 1, unit) + resp_pdu
        body = bytes([unit]) + resp_pdu
        return body + struct.pack("<H", crc16(body))

    def _handle_pdu(self, unit: int, mem: UnitMemory, pdu: bytes) -> bytes:
        func = pdu[0]

        def exc(code: int) -> bytes:
            return bytes([func | 0x80, code])

        if func in self.unsupported_functions:
            return exc(1)
        with mem.lock:
            if func in (1, 2, 3, 4):
                address, count = struct.unpack(">HH", pdu[1:5])
                if func in (3, 4) and count > self.max_read_registers:
                    return exc(3)
                if address + count - 1 > mem.max_address:
                    return exc(2)
                if func in (1, 2):
                    store = mem.coils if func == 1 else mem.discrete
                    bits = [store.get(address + i, False) for i in range(count)]
                    out = bytearray((count + 7) // 8)
                    for i, b in enumerate(bits):
                        if b:
                            out[i // 8] |= 1 << (i % 8)
                    return bytes([func, len(out)]) + bytes(out)
                store = mem.holding if func == 3 else mem.input
                regs = [store.get(address + i, 0) & 0xFFFF for i in range(count)]
                return bytes([func, count * 2]) + b"".join(struct.pack(">H", r) for r in regs)
            if func == 5:
                address, value = struct.unpack(">HH", pdu[1:5])
                if address > mem.max_address:
                    return exc(2)
                if value not in (0x0000, 0xFF00):
                    return exc(3)
                mem.coils[address] = value == 0xFF00
                if self.on_write:
                    self.on_write(unit, "coil", address, 1 if value else 0)
                return pdu[:5]
            if func == 6:
                address, value = struct.unpack(">HH", pdu[1:5])
                if address > mem.max_address:
                    return exc(2)
                mem.holding[address] = value
                if self.on_write:
                    self.on_write(unit, "holding", address, value)
                return pdu[:5]
            if func == 16:
                address, count, _bc = struct.unpack(">HHB", pdu[1:6])
                for i in range(count):
                    v = struct.unpack(">H", pdu[6 + 2 * i : 8 + 2 * i])[0]
                    mem.holding[address + i] = v
                    if self.on_write:
                        self.on_write(unit, "holding", address + i, v)
                return pdu[:5]
        return exc(1)
