"""Conversão de registradores Modbus (16 bits) em valores de engenharia."""

from __future__ import annotations

import math
import struct

DATA_TYPES = ("uint16", "int16", "uint32", "int32", "float32", "bit", "bool")
WORD_ORDERS = ("ABCD", "CDAB", "BADC", "DCBA")

TYPE_LABELS = {
    "uint16": "Inteiro 16 bits sem sinal",
    "int16": "Inteiro 16 bits com sinal",
    "uint32": "Inteiro 32 bits sem sinal (2 registradores)",
    "int32": "Inteiro 32 bits com sinal (2 registradores)",
    "float32": "Ponto flutuante 32 bits (2 registradores)",
    "bit": "Um bit dentro de um registrador",
    "bool": "Coil / entrada discreta (liga/desliga)",
}


TYPE_SHORT = {
    "uint16": "uint16 · 0 a 65535",
    "int16": "int16 · com sinal",
    "uint32": "uint32 · 2 registr.",
    "int32": "int32 · 2 registr.",
    "float32": "float32 · 2 registr.",
    "bit": "bit do registrador",
    "bool": "coil / discreta",
}


def register_count(data_type: str) -> int:
    if data_type in ("uint32", "int32", "float32"):
        return 2
    return 1


def _to_bytes(regs: list[int], word_order: str) -> bytes:
    raw = b"".join(struct.pack(">H", r & 0xFFFF) for r in regs)  # A B C D
    if len(raw) == 2:
        return raw if word_order in ("ABCD", "CDAB") else raw[::-1]
    a, b, c, d = raw
    order = {
        "ABCD": (a, b, c, d),
        "CDAB": (c, d, a, b),
        "BADC": (b, a, d, c),
        "DCBA": (d, c, b, a),
    }[word_order]
    return bytes(order)


def decode(regs: list[int], data_type: str, word_order: str = "ABCD", bit: int = 0):
    """Converte registradores crus no valor (sem escala). Retorna int/float/bool."""
    if data_type == "bool":
        return bool(regs[0])
    if data_type == "bit":
        return bool((regs[0] >> int(bit)) & 1)
    n = register_count(data_type)
    if len(regs) < n:
        raise ValueError(f"{data_type} precisa de {n} registradores")
    raw = _to_bytes(list(regs[:n]), word_order)
    if data_type == "uint16":
        return struct.unpack(">H", raw)[0]
    if data_type == "int16":
        return struct.unpack(">h", raw)[0]
    if data_type == "uint32":
        return struct.unpack(">I", raw)[0]
    if data_type == "int32":
        return struct.unpack(">i", raw)[0]
    if data_type == "float32":
        return struct.unpack(">f", raw)[0]
    raise ValueError(f"Tipo de dado desconhecido: {data_type}")


def encode(value, data_type: str, word_order: str = "ABCD") -> list[int]:
    """Operação inversa de decode (usada pelo simulador e testes)."""
    if data_type in ("bool", "bit"):
        return [1 if value else 0]
    fmt = {"uint16": ">H", "int16": ">h", "uint32": ">I", "int32": ">i", "float32": ">f"}[data_type]
    if data_type != "float32":
        value = int(round(value))
    raw = struct.pack(fmt, value)
    if len(raw) == 2:
        if word_order in ("BADC", "DCBA"):
            raw = raw[::-1]
        return [struct.unpack(">H", raw)[0]]
    a, b, c, d = raw
    inv = {
        "ABCD": (a, b, c, d),
        "CDAB": (c, d, a, b),
        "BADC": (b, a, d, c),
        "DCBA": (d, c, b, a),
    }[word_order]
    data = bytes(inv)
    return [struct.unpack(">H", data[0:2])[0], struct.unpack(">H", data[2:4])[0]]


def scaled(value, scale: float = 1.0, offset: float = 0.0):
    if isinstance(value, bool):
        return value
    out = value * scale + offset
    if isinstance(out, float) and (math.isnan(out) or math.isinf(out)):
        return None
    return out


def interpretations(regs: list[int], index: int) -> dict[str, str]:
    """Todas as leituras possíveis de um registrador (para o leitor do diagnóstico)."""
    r = regs[index] & 0xFFFF
    out = {
        "uint16": str(r),
        "int16": str(struct.unpack(">h", struct.pack(">H", r))[0]),
        "hex": f"0x{r:04X}",
        "bits": f"{r >> 8:08b} {r & 0xFF:08b}",
    }
    if index + 1 < len(regs):
        pair = [r, regs[index + 1] & 0xFFFF]
        for order in ("ABCD", "CDAB"):
            out[f"uint32 {order}"] = str(decode(pair, "uint32", order))
            f = decode(pair, "float32", order)
            out[f"float32 {order}"] = "—" if (math.isnan(f) or math.isinf(f) or abs(f) > 1e9) else f"{f:.4g}"
    return out
