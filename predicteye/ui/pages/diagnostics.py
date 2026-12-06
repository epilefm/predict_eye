"""Diagnóstico: testar conexão, achar slaves, ler registradores e testar o relé.

É o "ezTCP Manager didático" do app: tudo o que é preciso para descobrir se o
módulo está acessível e onde estão os dados, com explicação em cada passo.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...device import diagnostics as diag
from ...device.profile import ADDRESS_BASES
from ...modbus.client import ModbusClient
from ...modbus.codec import interpretations
from .. import theme as T
from ..context import AppContext
from ..tasks import error_text, run_bg
from ..widgets import Banner, Field, button, confirm, label, section


def _step(n: int, title: str, text: str):
    frame, lay = section(None, None)
    head = QHBoxLayout()
    head.setSpacing(10)
    num = QLabel(str(n))
    num.setObjectName("Step")
    num.setAlignment(Qt.AlignmentFlag.AlignCenter)
    head.addWidget(num)
    head.addWidget(label(title, "SectionTitle"))
    head.addStretch(1)
    lay.addLayout(head)
    lay.addWidget(label(text, "Help", wrap=True))
    return frame, lay


class DiagnosticsPage(QWidget):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self._reading = False
        self._prev_regs: dict[int, int] = {}
        self._last_read: tuple[int, int, list] | None = None
        self._paused_master: int | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(24, 16, 24, 24)
        root.setSpacing(12)

        # -- alvo --------------------------------------------------------------
        tgt, tl = section("Qual módulo testar",
                          "Escolha um master cadastrado ou digite um IP para testar antes de cadastrar.")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        self.master = QComboBox()
        self.master.currentIndexChanged.connect(self._master_chosen)
        self.host = QLineEdit()
        self.host.setObjectName("Mono")
        self.host.setPlaceholderText("192.168.0.50")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(502)
        self.framing = QComboBox()
        self.framing.addItem("Modbus TCP", "tcp")
        self.framing.addItem("RTU sobre TCP", "rtu")
        grid.addWidget(Field("Master cadastrado", self.master), 0, 0)
        grid.addWidget(Field("IP", self.host), 0, 1)
        grid.addWidget(Field("Porta", self.port), 0, 2)
        grid.addWidget(Field("Protocolo", self.framing), 0, 3)
        self.addr_base = QComboBox()
        for b, text in ADDRESS_BASES.items():
            self.addr_base.addItem(text, b)
        self._base_now = 0
        self.addr_base.currentIndexChanged.connect(lambda _=0: self._set_base(self._base(), shift=True))
        grid.addWidget(Field("Numeração dos endereços (passos 4 e 5)", self.addr_base,
                             "Segue o perfil do master escolhido. Trocar aqui só muda os NÚMEROS mostrados: os "
                             "registradores lidos continuam os mesmos. Útil para comparar com o manual ou com o "
                             "sistema antigo, que costumam contar a partir do 1."), 1, 0, 1, 2)
        tl.addLayout(grid)
        self.pause = QCheckBox("Pausar a coleta deste master enquanto testo (o módulo aceita uma conexão por vez)")
        self.pause.toggled.connect(self._toggle_pause)
        tl.addWidget(self.pause)
        self.remote_note = label("A coleta roda em outro computador. Se os testes falharem por conexão, pare a "
                                 "coleta lá ou teste fora do horário.", "Muted", wrap=True)
        tl.addWidget(self.remote_note)
        root.addWidget(tgt)

        # -- 1. conexão ---------------------------------------------------------
        s1, l1 = _step(1, "Testar a conexão",
                       "Verifica se o PC enxerga o módulo na rede (ping), se a porta está aberta e qual protocolo ele "
                       "fala. Se o ping falhar: cabo, IP errado ou PC em outra rede.")
        row = QHBoxLayout()
        self.b_test = button("Testar conexão", "primary", self._test)
        self.b_ports = button("Descobrir porta", None, self._ports)
        row.addWidget(self.b_test)
        row.addWidget(self.b_ports)
        row.addStretch(1)
        l1.addLayout(row)
        self.out1 = label("", "Mono", wrap=True)
        self.out1.setTextFormat(Qt.TextFormat.PlainText)
        l1.addWidget(self.out1)
        root.addWidget(s1)

        # -- 2. slaves ----------------------------------------------------------
        s2, l2 = _step(2, "Procurar slaves",
                       "Pergunta a cada número (Unit ID) quem responde. No WYES os slaves vão de 1 a 40. "
                       "Um slave que responde com 'exceção' existe, só não tem aquele registrador.")
        row = QHBoxLayout()
        self.u_from = QSpinBox()
        self.u_from.setRange(0, 247)
        self.u_from.setValue(1)
        self.u_to = QSpinBox()
        self.u_to.setRange(0, 247)
        self.u_to.setValue(40)
        row.addWidget(label("De", "FieldLabel"))
        row.addWidget(self.u_from)
        row.addWidget(label("até", "FieldLabel"))
        row.addWidget(self.u_to)
        self.b_scan = button("Procurar", None, self._scan)
        row.addWidget(self.b_scan)
        row.addStretch(1)
        l2.addLayout(row)
        self.out2 = label("", "Mono", wrap=True)
        l2.addWidget(self.out2)
        root.addWidget(s2)

        # -- 3. descoberta automática ------------------------------------------
        sd, ld = _step(3, "Descobrir o mapa automaticamente (recomendado)",
                       "O app reconhece sozinho onde estão a tensão, a corrente, a potência, o consumo e a "
                       "temperatura, comparando o equipamento ligado e desligado. Use quando o consumo aparecer "
                       "zerado ou estranho. No final, um clique aplica o resultado ao cadastro.")
        row = QHBoxLayout()
        self.b_discover = button("Descobrir mapa…", "primary", self._discover, icon_name="search")
        row.addWidget(self.b_discover)
        self.discover_note = label("Escolha um master cadastrado acima.", "Muted")
        row.addWidget(self.discover_note)
        row.addStretch(1)
        ld.addLayout(row)
        root.addWidget(sd)

        # -- 4. registradores ------------------------------------------------
        s3, l3 = _step(4, "Ler registradores à mão",
                       "Mostra os valores crus de um slave. Dica: anote o que o visor/multímetro mostra, ligue e "
                       "desligue o equipamento e veja quais endereços mudam — ali estão corrente e potência. "
                       "Valores que mudam ficam destacados.")
        row = QHBoxLayout()
        self.r_unit = QSpinBox()
        self.r_unit.setRange(0, 247)
        self.r_unit.setValue(1)
        self.r_fc = QComboBox()
        self.r_fc.addItem("03 · Holding registers", 3)
        self.r_fc.addItem("04 · Input registers", 4)
        self.r_fc.addItem("01 · Coils", 1)
        self.r_fc.addItem("02 · Entradas discretas", 2)
        self.r_start = QSpinBox()
        self.r_start.setRange(0, 65535)
        self.r_count = QSpinBox()
        self.r_count.setRange(1, 125)
        self.r_count.setValue(20)
        for t, w in (("Slave (Unit ID)", self.r_unit), ("Função", self.r_fc), ("Endereço inicial", self.r_start),
                     ("Quantidade", self.r_count)):
            row.addWidget(Field(t, w))
        self.b_read = button("Ler", "primary", self._read)
        self.auto = QCheckBox("Ler a cada 2 s")
        self.auto.toggled.connect(self._toggle_auto)
        row.addWidget(self.b_read, 0, Qt.AlignmentFlag.AlignBottom)
        row.addWidget(self.auto, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        l3.addLayout(row)
        self.regs = QTableWidget(0, 8)
        self.regs.setHorizontalHeaderLabels(["Endereço", "Valor", "Hex", "Com sinal", "32 bits ABCD", "Float ABCD",
                                             "Float CDAB", "Bits"])
        self.regs.verticalHeader().hide()
        self.regs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.regs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.regs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.regs.horizontalHeader().setStretchLastSection(True)
        self.regs.setMinimumHeight(320)
        l3.addWidget(self.regs)
        self.out3 = label("", "Help", wrap=True)
        l3.addWidget(self.out3)
        root.addWidget(s3)

        # -- 5. relé (teste guiado) ---------------------------------------------
        s4, l4 = _step(5, "Testar o liga/desliga (teste guiado)",
                       "Envia o comando de verdade e pergunta se o equipamento obedeceu. Antes de gravar, o app "
                       "guarda os valores atuais dos endereços; se não funcionar, \"Desfazer\" devolve tudo como "
                       "estava. Use com o equipamento em condição segura. Funcionou? Um clique salva no perfil.")
        row = QHBoxLayout()
        self.w_unit = QSpinBox()
        self.w_unit.setRange(0, 247)
        self.w_unit.setValue(1)
        self.w_fc = QComboBox()
        self.w_fc.addItem("06 · Registrador", 6)
        self.w_fc.addItem("05 · Coil", 5)
        self.w_fc.addItem("16 · Registradores (múltipla)", 16)
        self.w_addr = QSpinBox()
        self.w_addr.setRange(0, 65535)
        self.w_on = QSpinBox()
        self.w_on.setRange(0, 65535)
        self.w_on.setValue(1)
        self.w_off = QSpinBox()
        self.w_off.setRange(0, 65535)
        for t_, w in (("Slave", self.w_unit), ("Função do comando", self.w_fc), ("Endereço do comando", self.w_addr),
                      ("Valor que LIGA", self.w_on), ("Valor que DESLIGA", self.w_off)):
            row.addWidget(Field(t_, w))
        row.addStretch(1)
        l4.addLayout(row)
        urow = QHBoxLayout()
        urow.setSpacing(10)
        self.w_unlock = QCheckBox("Antes do comando, destravar a escrita: gravar")
        self.w_unlock_val = QSpinBox()
        self.w_unlock_val.setRange(0, 65535)
        self.w_unlock_val.setValue(1)
        self.w_unlock_addr = QSpinBox()
        self.w_unlock_addr.setRange(0, 65535)
        urow.addWidget(self.w_unlock)
        urow.addWidget(self.w_unlock_val)
        urow.addWidget(label("no endereço", "FieldLabel"))
        urow.addWidget(self.w_unlock_addr)
        urow.addWidget(label("(função 06)", "Muted"))
        urow.addStretch(1)
        l4.addLayout(urow)
        l4.addWidget(label("Controladores com \"trava de escrita\" (write lock) ignoram o comando se ela estiver "
                           "fechada: o módulo responde OK, mas nada acontece.", "Muted", wrap=True))
        prow = QHBoxLayout()
        self.b_preset = button(self._preset_text(0), None, self._preset_lock_runstop,
                               "Modelo comum em controladores coreanos (write lock + RUN/STOP). Confira com o "
                               "manual do módulo.")
        prow.addWidget(self.b_preset)
        prow.addStretch(1)
        self.b_off = button("Enviar DESLIGAR", "danger", lambda: self._write(False), icon_name="power")
        self.b_on = button("Enviar LIGAR", "on", lambda: self._write(True), icon_name="power")
        prow.addWidget(self.b_off)
        prow.addWidget(self.b_on)
        l4.addLayout(prow)
        lrow = QHBoxLayout()
        lrow.addWidget(label("Não sabe o comando? O app pode copiar o do sistema antigo (rodando neste PC).", "Muted"))
        lrow.addWidget(button("Aprender com o sistema antigo…", None, self._learn, icon_name="activity"))
        lrow.addStretch(1)
        l4.addLayout(lrow)
        self.out4 = label("", "Help", wrap=True)
        l4.addWidget(self.out4)
        self.ask = QWidget()
        al = QHBoxLayout(self.ask)
        al.setContentsMargins(0, 0, 0, 0)
        self.ask_text = label("", "SectionTitle", wrap=True)
        al.addWidget(self.ask_text, 1)
        self.b_yes = button("Sim, obedeceu", "on", self._worked, icon_name="check")
        self.b_no = button("Não — desfazer", None, self._undo, icon_name="refresh")
        al.addWidget(self.b_yes)
        al.addWidget(self.b_no)
        self.ask.hide()
        l4.addWidget(self.ask)
        self.save_row = QWidget()
        sl = QHBoxLayout(self.save_row)
        sl.setContentsMargins(0, 0, 0, 0)
        self.save_text = label("", "Help", wrap=True)
        sl.addWidget(self.save_text, 1)
        self.b_save_cmd = button("Salvar este comando no perfil", "primary", self._save_command)
        sl.addWidget(self.b_save_cmd)
        self.save_row.hide()
        l4.addWidget(self.save_row)
        self._last_test: dict | None = None
        root.addWidget(s4)

        # -- ezTCP -----------------------------------------------------------
        ez, el = section("E o ezTCP Manager?")
        el.addWidget(label(
            "O ezTCP (Sollae Systems) é a plaquinha de rede dentro do master. O ezTCP Manager serve para uma coisa: "
            "mudar a configuração de REDE dessa plaquinha — IP, máscara, gateway e porta. Ele não é necessário para "
            "o dia a dia: depois que o módulo tem IP, este app conversa direto com ele.\n\n"
            "Quando você ainda vai precisar dele: só se for trocar o IP de um módulo (ex.: mudança de rede). "
            "Nesse caso, no ezTCP Manager: 1) aba MAC → 'Search All' (o PC precisa estar na mesma rede física); "
            "2) clique no módulo encontrado e confira o MAC na etiqueta; 3) em 'Network', altere 'Local IP Address', "
            "'Subnet Mask' e 'Gateway'; 4) confira 'Local Port' (é a porta que você cadastra aqui) e o modo "
            "'T2S'/'TCP Server'; 5) 'Write'. Depois atualize o IP no cadastro do master.\n\n"
            "O protocolo de configuração do ezTCP é fechado e não documentado. Por isso este app não grava "
            "configurações de rede no módulo: um erro poderia deixar o equipamento inacessível na produção.",
            "Help", wrap=True))
        root.addWidget(ez)
        root.addStretch(1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._read)
        ctx.topology_changed.connect(self._fill_masters)
        ctx.snapshot_updated.connect(lambda _s: self.remote_note.setVisible(not self.ctx.local))

    # -- alvo ---------------------------------------------------------------

    def _fill_masters(self) -> None:
        cur = self.master.currentData()
        self.master.blockSignals(True)
        self.master.clear()
        self.master.addItem("Digitar IP manualmente", None)
        for m in self.ctx.topo.masters:
            self.master.addItem(f"{m.name} ({m.host}:{m.port})", m.id)
        self.master.setCurrentIndex(max(0, self.master.findData(cur)))
        self.master.blockSignals(False)
        self._master_chosen()

    def select_master(self, master_id: int) -> None:
        idx = self.master.findData(master_id)
        if idx >= 0:
            self.master.setCurrentIndex(idx)

    def _master_chosen(self) -> None:
        m = self.ctx.topo.master(self.master.currentData())
        manual = m is None
        for w in (self.host, self.port, self.framing):
            w.setEnabled(manual)
        if m:
            self.host.setText(m.host)
            self.port.setValue(m.port)
            self.framing.setCurrentIndex(self.framing.findData(m.protocol))
            p = self.ctx.topo.profile(m.profile_id)
            if p:
                self._set_base(p.address_base if p.address_base in (0, 1) else 0, shift=True)
                relay = p.relay
                self.w_fc.setCurrentIndex(max(0, self.w_fc.findData(relay.fc)))
                self.w_addr.setValue(relay.address)
                self.w_on.setValue(relay.on_value)
                self.w_off.setValue(relay.off_value)
                self.w_unlock.setChecked(relay.unlock_enabled)
                self.w_unlock_addr.setValue(relay.unlock_address)
                self.w_unlock_val.setValue(relay.unlock_value)
        self.pause.blockSignals(True)
        self.pause.setChecked(m is not None and self._paused_master == m.id)
        self.pause.blockSignals(False)
        self.pause.setEnabled(m is not None and self.ctx.local)
        self.b_discover.setEnabled(m is not None)
        self.discover_note.setVisible(m is None)

    def _toggle_pause(self, on: bool) -> None:
        m = self.ctx.topo.master(self.master.currentData())
        if not m or not self.ctx.engine:
            return
        if self._paused_master and self._paused_master != m.id:
            self.ctx.engine.pause_master(self._paused_master, False)
        self.ctx.engine.pause_master(m.id, on)
        self._paused_master = m.id if on else None

    def release_pause(self) -> None:
        if self._paused_master and self.ctx.engine:
            self.ctx.engine.pause_master(self._paused_master, False)
        self._paused_master = None
        self.pause.blockSignals(True)
        self.pause.setChecked(False)
        self.pause.blockSignals(False)
        self.auto.setChecked(False)

    def _discover(self) -> None:
        m = self.ctx.topo.master(self.master.currentData())
        if not m:
            return
        from ..discovery_dialog import DiscoveryDialog

        self.release_pause()  # o assistente pausa a coleta por conta própria
        DiscoveryDialog(self, self.ctx, m).exec()

    def _target(self) -> tuple[str, int, str] | None:
        host = self.host.text().strip()
        err = diag.validate_host(host)
        if err:
            self.out1.setText("✖ " + err)
            return None
        return host, self.port.value(), self.framing.currentData()

    # -- numeração dos endereços (0 ou 1) -------------------------------------

    def _base(self) -> int:
        return int(self.addr_base.currentData() or 0)

    def _set_base(self, base: int, shift: bool) -> None:
        """Troca a numeração mostrada. Com shift, os campos de endereço são ajustados para continuar
        apontando para os MESMOS registradores (só o número muda)."""
        delta = base - self._base_now
        if self._base() != base:
            self.addr_base.blockSignals(True)
            self.addr_base.setCurrentIndex(max(0, self.addr_base.findData(base)))
            self.addr_base.blockSignals(False)
        self._base_now = base
        if shift and delta:
            for w in (self.r_start, self.w_addr, self.w_unlock_addr):
                w.setValue(max(0, w.value() + delta))
        self.regs.setHorizontalHeaderItem(0, QTableWidgetItem("Endereço" if base == 0 else "Endereço (desde 1)"))
        self.b_preset.setText(self._preset_text(base))
        if self._last_read:
            self._show_regs(*self._last_read)

    def _wire(self, shown: int) -> int | None:
        """Número mostrado → endereço do pacote Modbus (None se não existe nessa numeração)."""
        w = shown - self._base()
        return w if w >= 0 else None

    def _shown(self, wire: int) -> int:
        return wire + self._base()

    # -- 1 ------------------------------------------------------------------

    def _test(self) -> None:
        t = self._target()
        if not t:
            return
        host, port, _ = t
        self.b_test.setEnabled(False)
        self.out1.setText("Testando…")

        def work():
            out = []
            pr = diag.ping(host)
            out.append(("✔ " if pr.ok else "✖ ") + "Ping: " + pr.message)
            tp = diag.tcp_probe(host, port)
            out.append(("✔ " if tp.open else "✖ ") + "Porta: " + tp.message)
            if tp.open:
                res = diag.detect_protocol(host, port, units=[self.r_unit.value(), 1, 2, 0], timeout=1.0)
                out.append(("✔ " if res.responded else "✖ ") + "Protocolo: " + res.message)
                return out, res.framing
            return out, None

        def done(res):
            out, framing = res
            self.b_test.setEnabled(True)
            if framing and framing != self.framing.currentData():
                if self.framing.isEnabled():
                    self.framing.setCurrentIndex(self.framing.findData(framing))
                    out.append("Protocolo ajustado para o detectado.")
                else:
                    out.append("⚠ O master cadastrado usa outro protocolo. Ajuste no cadastro do master.")
            self.out1.setText("\n".join(out))

        run_bg(work, on_ok=done, long=True,
               on_err=lambda e: (self.b_test.setEnabled(True), self.out1.setText(error_text(e))))

    def _ports(self) -> None:
        t = self._target()
        if not t:
            return
        self.b_ports.setEnabled(False)
        self.out1.setText("Procurando portas abertas…")

        def done(results):
            self.b_ports.setEnabled(True)
            lines = [("✔ " if r.open else "· ") + r.message for r in results]
            self.out1.setText("\n".join(lines))

        run_bg(diag.scan_ports, t[0], on_ok=done, long=True,
               on_err=lambda e: (self.b_ports.setEnabled(True), self.out1.setText(error_text(e))))

    # -- 2 ------------------------------------------------------------------

    def _scan(self) -> None:
        t = self._target()
        if not t:
            return
        host, port, framing = t
        a, b = self.u_from.value(), self.u_to.value()
        if b < a:
            self.out2.setText("O número final deve ser maior que o inicial.")
            return
        self.b_scan.setEnabled(False)
        self.out2.setText(f"Procurando slaves {a} a {b}…")
        fc = self.r_fc.currentData() if self.r_fc.currentData() in (3, 4) else 3

        def done(results):
            self.b_scan.setEnabled(True)
            found = [r for r in results if r.present]
            conn = next((r for r in results if "conectar" in r.message.lower()), None)
            if conn:
                self.out2.setText("✖ " + conn.message)
            elif found:
                self.out2.setText(f"✔ {len(found)} responderam: " + ", ".join(f"{r.unit}" for r in found)
                                  + "\n" + "\n".join(f"   slave {r.unit:>3}: {r.message}" for r in found[:40]))
            else:
                self.out2.setText("Nenhum slave respondeu. Teste o outro protocolo (TCP × RTU) ou confira a porta.")

        run_bg(diag.scan_units, host, port, framing, list(range(a, b + 1)), fc, self._wire(self.r_start.value()) or 0,
               0.5,
               on_ok=done, long=True,
               on_err=lambda e: (self.b_scan.setEnabled(True), self.out2.setText(error_text(e))))

    # -- 3 ------------------------------------------------------------------

    def _toggle_auto(self, on: bool) -> None:
        if on:
            self._read()
            self.timer.start(2000)
        else:
            self.timer.stop()

    def _read(self) -> None:
        if self._reading:
            return
        t = self._target()
        if not t:
            self.auto.setChecked(False)
            return
        host, port, framing = t
        unit, fc, count = self.r_unit.value(), self.r_fc.currentData(), self.r_count.value()
        start = self._wire(self.r_start.value())
        if start is None:
            self.auto.setChecked(False)
            self.out3.setText("Na numeração que começa em 1, o primeiro endereço é o 1.")
            return
        self._reading = True
        self.b_read.setEnabled(False)
        key = (host, port, unit, fc, start)
        if getattr(self, "_last_key", None) != key:
            self._prev_regs = {}
            self._last_key = key

        def work():
            with ModbusClient(host, port, framing=framing, timeout=1.5) as c:
                return c.read(fc, unit, start, count), c.last_latency_ms

        def done(res):
            self._reading = False
            self.b_read.setEnabled(True)
            values, lat = res
            self._last_read = (fc, start, list(values))
            self._show_regs(fc, start, values)
            self.out3.setText(f"Lidos {len(values)} valores em {lat:.0f} ms." if lat else "")

        def fail(exc):
            self._reading = False
            self.b_read.setEnabled(True)
            self.out3.setText("✖ " + error_text(exc))

        run_bg(work, on_ok=done, on_err=fail)

    def _show_regs(self, fc: int, start: int, values: list) -> None:
        """`start` é o endereço do pacote; a coluna Endereço mostra na numeração escolhida."""
        self.regs.setRowCount(len(values))
        changed_bg = QBrush(QColor(T.WARNING_SOFT))
        normal_bg = QBrush(QColor(T.RAISED))
        base = self._base()
        for i, v in enumerate(values):
            addr = start + i
            iv = int(v)
            if fc in (1, 2):
                cells = [str(addr + base), "1 (ligado)" if v else "0 (desligado)", "", "", "", "", "", ""]
            else:
                info = interpretations([int(x) for x in values], i)
                cells = [str(addr + base), info["uint16"], info["hex"], info["int16"], info.get("uint32 ABCD", ""),
                         info.get("float32 ABCD", ""), info.get("float32 CDAB", ""), info["bits"]]
            changed = addr in self._prev_regs and self._prev_regs[addr] != iv
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if c == 0:
                    it.setForeground(QBrush(QColor(T.INK_3)))
                    if base:
                        it.setToolTip(f"No protocolo Modbus: endereço {addr}")
                it.setBackground(changed_bg if changed else normal_bg)
                self.regs.setItem(i, c, it)
            self._prev_regs[addr] = iv

    # -- 4 ------------------------------------------------------------------

    def _learn(self) -> None:
        from ..learn_dialog import LearnDialog

        self.release_pause()
        dlg = LearnDialog(self, self.ctx)
        dlg.exec()
        if dlg.saved:
            self._master_chosen()   # mostra o comando salvo nos campos do teste
            self.out4.setText("✔ Comando aprendido e salvo no perfil. Teste com \"Enviar DESLIGAR\" acima ou pelo "
                              "Monitoramento.")

    @staticmethod
    def _preset_text(base: int) -> str:
        return (f"Preencher: destravar no endereço {base} (=1) e liga/desliga no endereço {base + 1} (1 liga, 0 "
                "desliga)")

    def _preset_lock_runstop(self) -> None:
        self.w_fc.setCurrentIndex(self.w_fc.findData(6))
        self.w_addr.setValue(self._shown(1))
        self.w_on.setValue(1)
        self.w_off.setValue(0)
        self.w_unlock.setChecked(True)
        self.w_unlock_addr.setValue(self._shown(0))
        self.w_unlock_val.setValue(1)
        extra = (" Na numeração que começa em 1, os endereços 0 e 1 do protocolo aparecem como 1 e 2."
                 if self._base() else "")
        self.out4.setText("Preenchido." + extra + " Confira o slave e envie DESLIGAR com o equipamento em condição "
                          "segura.")

    def _plan_text(self, on: bool) -> str:
        fc, addr = self.w_fc.currentData(), self.w_addr.value()
        value = self.w_on.value() if on else self.w_off.value()
        steps = []
        if self.w_unlock.isChecked():
            steps.append(f"gravar {self.w_unlock_val.value()} no endereço {self.w_unlock_addr.value()} (destravar)")
        if fc == 5:
            steps.append(f"coil {addr} = {'LIGADO' if on else 'DESLIGADO'} (função 05)")
        else:
            steps.append(f"gravar {value} no endereço {addr} (função {fc:02d})")
        return "; depois ".join(steps) + (" — numeração que começa em 1" if self._base() else "")

    def _write(self, on: bool) -> None:
        t = self._target()
        if not t:
            return
        host, port, framing = t
        unit, fc = self.w_unit.value(), self.w_fc.currentData()
        addr = self._wire(self.w_addr.value())
        verb = "LIGAR" if on else "DESLIGAR"
        unlock = self.w_unlock.isChecked()
        u_addr, u_val = self._wire(self.w_unlock_addr.value()), self.w_unlock_val.value()
        base = self._base()
        if addr is None or (unlock and u_addr is None):
            self.out4.setText("✖ Na numeração que começa em 1, não existe o endereço 0.")
            return
        if unlock and fc in (6, 16) and u_addr == addr:
            self.out4.setText("✖ O endereço de destravar tem de ser diferente do endereço do comando.")
            return
        if not confirm(self, f"Enviar {verb}",
                       f"Isto vai {verb.lower()} DE VERDADE o equipamento do slave {unit} em {host}.\n\n"
                       f"Sequência: {self._plan_text(on)}.\n\nOs valores atuais desses endereços são guardados "
                       "antes, para poder desfazer. Continuar?", f"Enviar {verb}", danger=True):
            return
        value = self.w_on.value() if on else self.w_off.value()
        regs = ([u_addr] if unlock else []) + ([addr] if fc in (6, 16) else [])
        m = self.ctx.topo.master(self.master.currentData())
        paused_here = False
        if m and self.ctx.local and self.ctx.engine and self._paused_master != m.id:
            self.ctx.engine.pause_master(m.id, True)   # o módulo aceita uma conexão por vez
            paused_here = True

        def work():
            import time as _t

            if paused_here:
                _t.sleep(0.6)
            with ModbusClient(host, port, framing=framing, timeout=1.5) as c:
                backup = {}
                for a in regs:
                    try:
                        backup[a] = int(c.read(3, unit, a, 1)[0])
                    except Exception:  # noqa: BLE001 - endereço que não se lê: só não dá para desfazer
                        backup[a] = None
                if unlock:
                    c.write_register(unit, u_addr, u_val)
                    _t.sleep(0.05)
                if fc == 5:
                    c.write_coil(unit, addr, on)
                elif fc == 16:
                    c.write_registers(unit, addr, [value])
                else:
                    c.write_register(unit, addr, value)
                _t.sleep(0.3)
                after = {}
                for a in regs:
                    try:
                        after[a] = int(c.read(3, unit, a, 1)[0])
                    except Exception:  # noqa: BLE001
                        after[a] = None
            return backup, after

        def resume():
            if paused_here and m and self.ctx.engine:
                self.ctx.engine.pause_master(m.id, False)

        def done(res):
            resume()
            backup, after = res
            self._last_test = dict(host=host, port=port, framing=framing, unit=unit, fc=fc, addr=addr, on=on,
                                   on_value=self.w_on.value(), off_value=self.w_off.value(), unlock=unlock,
                                   u_addr=u_addr, u_val=u_val, backup=backup, master_id=m.id if m else None,
                                   base=base)
            fmt = lambda d: ", ".join(f"end. {a + base} = {'?' if v is None else v}" for a, v in d.items())  # noqa: E731
            self.out4.setText(f"✔ Comando {verb} aceito pelo módulo."
                              + (f" Antes: {fmt(backup)}. Agora: {fmt(after)}." if regs else ""))
            self.ask_text.setText(f"Olhe o equipamento: ele {'LIGOU' if on else 'DESLIGOU'} de verdade?")
            self.ask.show()
            self.save_row.hide()

        def fail(exc):
            resume()
            self.out4.setText("✖ " + error_text(exc) + (" — o módulo recusou: confira a função e o endereço."
                                                       if "Exceção Modbus" in str(exc) else ""))

        self.out4.setText("Enviando…")
        self.ask.hide()
        self.save_row.hide()
        run_bg(work, on_ok=done, on_err=fail)

    def _worked(self) -> None:
        self.ask.hide()
        lt = self._last_test
        if not lt:
            return
        m = self.ctx.topo.master(lt["master_id"])
        if not m:
            self.out4.setText("✔ Anotado. Para salvar no cadastro, escolha um master cadastrado lá em cima e repita.")
            return
        prof = self.ctx.topo.profile(m.profile_id)
        used = sum(1 for x in self.ctx.topo.masters if x.profile_id == m.profile_id)
        self.save_text.setText(f"Funcionou. Salve para o app usar este comando no Monitoramento e nos agendamentos: "
                               f"perfil \"{prof.name if prof else '?'}\" ({used} master(s) usam).")
        self.save_row.show()

    def _undo(self) -> None:
        self.ask.hide()
        lt = self._last_test
        if not lt:
            return
        restore = {a: v for a, v in lt["backup"].items() if v is not None}
        if not restore:
            self.out4.setText("Nada para desfazer: os valores anteriores não puderam ser lidos (ou o comando foi por "
                              "coil). Se precisar, envie o comando oposto.")
            return
        order = sorted(restore, key=lambda a: a == lt["u_addr"])   # o comando volta antes da trava

        def work():
            with ModbusClient(lt["host"], lt["port"], framing=lt["framing"], timeout=1.5) as c:
                for a in order:
                    c.write_register(lt["unit"], a, restore[a])
            return True

        run_bg(work, on_ok=lambda _: self.out4.setText(
            "↩ Valores originais devolvidos: " + ", ".join(f"end. {a + lt.get('base', 0)} = {restore[a]}"
                                                           for a in order)
            + ". Tente outro endereço ou função."),
            on_err=lambda e: self.out4.setText("✖ Não foi possível desfazer: " + error_text(e)))

    def _save_command(self) -> None:
        lt = self._last_test
        m = self.ctx.topo.master(lt["master_id"]) if lt else None
        if not lt or not m:
            return
        from ...device.profile import with_relay_command

        base = self.ctx.topo.profile(m.profile_id)
        if base is None:
            return
        prof = with_relay_command(base, lt["fc"], lt["addr"], lt["on_value"], lt["off_value"],
                                  (lt["u_addr"], lt["u_val"]) if lt["unlock"] else None,
                                  slave_no=base.slave_for_unit(lt["unit"]))
        used = [x.name for x in self.ctx.topo.masters if x.profile_id == m.profile_id]
        if len(used) > 1 and not confirm(self, "Salvar no perfil",
                                         f"O perfil \"{prof.name}\" é usado por {len(used)} masters "
                                         f"({', '.join(used[:6])}{'…' if len(used) > 6 else ''}). Todos passam a "
                                         "usar este comando. Continuar?", "Salvar"):
            return
        self.b_save_cmd.setEnabled(False)

        def done(_):
            self.b_save_cmd.setEnabled(True)
            self.save_row.hide()
            self.ctx.reload_topology()
            self.ctx.notify.emit("Comando de liga/desliga salvo no perfil.", "success")
            self.out4.setText("✔ Salvo. O Monitoramento e os agendamentos já usam este comando.")

        def fail(exc):
            self.b_save_cmd.setEnabled(True)
            self.out4.setText("✖ " + error_text(exc))

        run_bg(self.ctx.repo.save_profile, m.profile_id, prof, on_ok=done, on_err=fail)
