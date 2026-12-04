"""Perfil de comunicação: o "mapa de registradores" de um tipo de módulo.

O fabricante não publica o mapa do WYES IoT SSR. Por isso o mapa é dado,
não código: fica no banco, é editável na tela e pode ser confirmado com o
leitor de registradores do Diagnóstico ou com o manual do fabricante.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

from ..modbus.codec import DATA_TYPES, WORD_ORDERS, register_count

# Grandezas que o sistema entende. chave → (rótulo, unidade)
MEASUREMENTS: dict[str, tuple[str, str]] = {
    "voltage": ("Tensão", "V"),
    "current": ("Corrente", "A"),
    "power": ("Potência", "W"),
    "energy": ("Energia acumulada", "kWh"),
    "temperature": ("Temperatura", "°C"),
    "power_factor": ("Fator de potência", ""),
    "relay_state": ("Estado do relé", "liga/desliga"),
}

FUNCTION_LABELS = {
    1: "01 · Ler coils",
    2: "02 · Ler entradas discretas",
    3: "03 · Ler holding registers",
    4: "04 · Ler input registers",
}


@dataclass
class Point:
    fc: int = 3
    address: int = 0
    type: str = "uint16"
    scale: float = 1.0
    offset: float = 0.0
    word_order: str = "ABCD"
    bit: int = 0
    enabled: bool = True

    @property
    def count(self) -> int:
        return 1 if self.fc in (1, 2) else register_count(self.type)


@dataclass
class RelayWrite:
    fc: int = 5            # 5 = escrever coil; 6 = escrever registrador; 16 = escrever registrador (múltipla)
    address: int = 0
    on_value: int = 1      # para fc 6: valor que liga; para fc 5: 1 = coil ON liga
    off_value: int = 0
    enabled: bool = True
    # Alguns controladores travam a escrita remota ("write lock"): antes de cada comando, o app
    # grava o valor de destravar (função 06) neste endereço.
    unlock_enabled: bool = False
    unlock_address: int = 0
    unlock_value: int = 1


@dataclass
class Profile:
    name: str = "Perfil"
    # "unit_id": slave N → Unit ID (N + unit_offset), endereços iguais para todos.
    # "block":   todos no mesmo Unit ID, endereço += (N-1) * block_stride.
    addressing: str = "unit_id"
    unit_offset: int = 0
    fixed_unit: int = 1
    block_stride: int = 0
    points: dict[str, Point] = field(default_factory=dict)
    relay: RelayWrite = field(default_factory=RelayWrite)
    verify_after_write: bool = True
    verify_delay_ms: int = 300
    confirmed: bool = False
    notes: str = ""
    # Para módulos que medem só a corrente: potência = corrente × tensão × fator de potência.
    # Usa a tensão e o FP lidos do módulo quando existirem; senão, os valores nominais abaixo.
    power_from_current: bool = False
    nominal_voltage_v: float = 220.0
    nominal_pf: float = 1.0

    # -- endereçamento -----------------------------------------------------

    def unit_for(self, slave_no: int) -> int:
        if self.addressing == "block":
            return self.fixed_unit
        return slave_no + self.unit_offset

    def address_for(self, slave_no: int, address: int) -> int:
        if self.addressing == "block":
            return address + (slave_no - 1) * self.block_stride
        return address

    def active_points(self) -> dict[str, Point]:
        return {k: p for k, p in self.points.items() if p.enabled}

    def derives_power(self) -> bool:
        """True quando a potência vem do cálculo pela corrente (não há potência lida)."""
        pw = self.points.get("power")
        return self.power_from_current and not (pw is not None and pw.enabled)

    # -- validação ---------------------------------------------------------

    def validate(self) -> list[str]:
        errors: list[str] = []
        if not self.name.strip():
            errors.append("Dê um nome ao perfil.")
        if self.addressing not in ("unit_id", "block"):
            errors.append("Modo de endereçamento inválido.")
        if self.addressing == "block" and self.block_stride <= 0:
            errors.append("No modo bloco, informe quantos registradores cada slave ocupa.")
        if not 0 <= self.fixed_unit <= 247:
            errors.append("Unit ID fixo deve estar entre 0 e 247.")
        for key, p in self.points.items():
            label = MEASUREMENTS.get(key, (key, ""))[0]
            if p.fc not in (1, 2, 3, 4):
                errors.append(f"{label}: função de leitura inválida.")
            if not 0 <= p.address <= 65535:
                errors.append(f"{label}: endereço fora da faixa 0–65535.")
            if p.fc in (3, 4) and p.type not in DATA_TYPES:
                errors.append(f"{label}: tipo de dado inválido.")
            if p.fc in (3, 4) and p.type == "bool":
                errors.append(f"{label}: use o tipo 'bit' para ler um bit de registrador.")
            if p.word_order not in WORD_ORDERS:
                errors.append(f"{label}: ordem de palavras inválida.")
            if p.type == "bit" and not 0 <= p.bit <= 15:
                errors.append(f"{label}: o bit deve estar entre 0 e 15.")
            if key != "relay_state" and p.fc in (1, 2):
                errors.append(f"{label}: grandezas numéricas precisam de registradores (função 03 ou 04).")
        if self.power_from_current:
            cur = self.points.get("current")
            if cur is None or not cur.enabled:
                errors.append("Para calcular a potência pela corrente, ative a leitura da corrente.")
            if not 1 <= self.nominal_voltage_v <= 1000:
                errors.append("Tensão da rede para o cálculo: use um valor entre 1 e 1000 V (ex.: 220).")
            if not 0.1 <= self.nominal_pf <= 1.0:
                errors.append("Fator de potência para o cálculo: use um valor entre 0,1 e 1.")
        if self.relay.enabled:
            if self.relay.fc not in (5, 6, 16):
                errors.append("Comando do relé: use função 05 (coil), 06 ou 16 (registrador).")
            if not 0 <= self.relay.address <= 65535:
                errors.append("Comando do relé: endereço fora da faixa.")
            if self.relay.fc in (6, 16) and self.relay.on_value == self.relay.off_value:
                errors.append("Comando do relé: valores de ligar e desligar precisam ser diferentes.")
            if self.relay.unlock_enabled:
                if not 0 <= self.relay.unlock_address <= 65535 or not 0 <= self.relay.unlock_value <= 65535:
                    errors.append("Destravar a escrita: endereço e valor devem estar entre 0 e 65535.")
                if self.relay.fc in (6, 16) and self.relay.unlock_address == self.relay.address:
                    errors.append("Destravar a escrita: use um endereço diferente do endereço do comando.")
        return errors

    # -- serialização ------------------------------------------------------

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, text: str) -> "Profile":
        return cls.from_dict(json.loads(text))

    @classmethod
    def from_dict(cls, d: dict) -> "Profile":
        d = dict(d)
        points = {k: Point(**_known(Point, v)) for k, v in (d.pop("points", {}) or {}).items()}
        relay = RelayWrite(**_known(RelayWrite, d.pop("relay", {}) or {}))
        return cls(points=points, relay=relay, **_known(cls, d))


def with_relay_command(profile: Profile, fc: int, address: int, on_value: int, off_value: int,
                       unlock: tuple[int, int] | None = None) -> Profile:
    """Cópia do perfil com o comando de liga/desliga confirmado (teste guiado ou aprendido).

    Comando por registrador (06) com 0 = desligado: o próprio registrador vira a leitura do estado.
    Leitura do estado em coil/entrada discreta num módulo que manda por registrador é desligada
    (esses módulos costumam não ter a função 01/02, e a leitura falharia).
    """
    import copy

    p = copy.deepcopy(profile)
    p.relay = RelayWrite(fc=fc, address=address, on_value=on_value, off_value=off_value, enabled=True,
                         unlock_enabled=unlock is not None, unlock_address=unlock[0] if unlock else 0,
                         unlock_value=unlock[1] if unlock else 1)
    rs = p.points.get("relay_state")
    # Um retorno de verdade já mapeado (entrada discreta, bit/registrador de status) é mantido:
    # mostra o estado MEDIDO, não o que foi mandado.
    feedback = rs is not None and rs.enabled and (rs.fc == 2 or (rs.fc in (3, 4) and rs.address != address))
    if feedback:
        return p
    if fc in (6, 16) and off_value == 0 and on_value != 0:
        p.points["relay_state"] = Point(fc=3, address=address, type="uint16")
    elif fc == 5 and on_value and not off_value:
        p.points["relay_state"] = Point(fc=1, address=address, type="bool")
    elif rs is not None:
        rs.enabled = False   # polaridade invertida ou leitura que o módulo não tem: sem leitura do estado
    return p


def _known(klass, data: dict) -> dict:
    names = set(klass.__dataclass_fields__.keys()) - {"points", "relay"}
    return {k: v for k, v in data.items() if k in names}


@dataclass
class ReadBlock:
    fc: int
    unit: int
    start: int
    count: int
    keys: list[str]


def plan_reads(profile: Profile, slave_no: int, max_gap: int = 6, max_regs: int = 100) -> list[ReadBlock]:
    """Agrupa as grandezas em poucos pedidos contíguos (menos tráfego, ciclo mais rápido)."""
    unit = profile.unit_for(slave_no)
    items = []
    for key, p in profile.active_points().items():
        items.append((p.fc, profile.address_for(slave_no, p.address), p.count, key))
    items.sort()
    blocks: list[ReadBlock] = []
    for fc, addr, count, key in items:
        cap = 1000 if fc in (1, 2) else max_regs
        if blocks:
            b = blocks[-1]
            end = b.start + b.count
            new_end = max(end, addr + count)
            if b.fc == fc and addr - end <= max_gap and new_end - b.start <= cap:
                b.count = new_end - b.start
                b.keys.append(key)
                continue
        blocks.append(ReadBlock(fc, unit, addr, count, [key]))
    return blocks


def default_wyes_profile() -> Profile:
    """Mapa inicial (NÃO confirmado) usado também pelo simulador.

    Confirme os endereços reais no Diagnóstico → Leitor de registradores,
    ou com o manual/fornecedor, e ajuste em Cadastro → Perfis de comunicação.
    """
    return Profile(
        name="WYES IoT SSR — mapa inicial (a confirmar)",
        addressing="unit_id",
        unit_offset=0,
        points={
            "voltage": Point(fc=3, address=0, type="uint16", scale=0.1),
            "current": Point(fc=3, address=1, type="uint16", scale=0.01),
            "power": Point(fc=3, address=2, type="uint16", scale=1.0),
            "energy": Point(fc=3, address=3, type="uint32", scale=0.01, word_order="ABCD"),
            "temperature": Point(fc=3, address=5, type="int16", scale=0.1),
            "power_factor": Point(fc=3, address=6, type="uint16", scale=0.001),
            "relay_state": Point(fc=1, address=0, type="bool"),
        },
        relay=RelayWrite(fc=5, address=0, on_value=1, off_value=0),
        verify_after_write=True,
        verify_delay_ms=300,
        confirmed=False,
        notes=(
            "Mapa de partida. Endereços não confirmados pelo fabricante. "
            "Valide no Diagnóstico antes de usar em produção."
        ),
    )
