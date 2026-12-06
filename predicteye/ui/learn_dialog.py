"""Aprender com o sistema antigo: escuta o comando que ele manda e salva no perfil.

Fluxo: Começar (UAC) → "desligue pelo sistema antigo" → "ligue pelo sistema antigo" → resultado.
A escuta roda num processo de administrador (PredictEye.exe --escutar) que grava os eventos num
arquivo; esta tela lê o arquivo ao vivo. A coleta do Predict Eye fica pausada nesse tempo, para o
sistema antigo conseguir falar com os módulos (eles aceitam uma conexão por vez).
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QListWidget, QStackedWidget, QVBoxLayout, QWidget

from ..device import learn as L
from ..device.profile import with_relay_command
from ..paths import logs_dir
from .context import AppContext
from .tasks import error_text, run_bg
from .widgets import Banner, button, confirm, label

MAX_SECONDS = 900
MAX_EVENTS = 40_000
OFF_LOOKBACK_S = 90     # o comando de desligar foi mandado pouco antes do clique em "Já desliguei"


def default_launcher(out: Path, stop: Path, ports: list[int], seconds: float) -> int:
    """Abre a escuta como administrador (aviso do UAC) e espera ela terminar."""
    from ..winutil import run_elevated, self_command

    args = self_command("--escutar", str(out), str(stop), ",".join(str(p) for p in ports), str(int(seconds)))
    return run_elevated(args, timeout_s=seconds + 120)


class LearnDialog(QDialog):
    def __init__(self, parent, ctx: AppContext, launcher: Callable | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.launcher = launcher or default_launcher
        self.events: list[dict] = []
        self._line = 0
        self._running = False
        self._paused: list[int] = []
        self.out: Path | None = None
        self.stop_flag: Path | None = None
        self.t_listen = self.t_off = self.t_on = None
        self.learned: L.LearnedCommand | None = None
        self.saved = False
        self._finished_by_user = False
        self._phase = "off"
        self.setWindowTitle("Aprender com o sistema antigo")
        self.setMinimumSize(820, 640)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)
        root.addWidget(label("Aprender com o sistema antigo", "PageTitle"))
        root.addWidget(label(
            "O Predict Eye só ESCUTA a conversa entre o sistema antigo e os módulos, neste PC. Você desliga e "
            "liga um equipamento pelo sistema antigo, e o app copia o comando exato que ele usa. Nada é enviado "
            "aos módulos durante o aprendizado.", "Help", wrap=True))
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.stack.addWidget(self._page_prepare())
        self.stack.addWidget(self._page_listen())
        self.stack.addWidget(self._page_result())
        foot = QHBoxLayout()
        foot.addStretch(1)
        self.close_btn = button("Fechar", None, self.reject)
        foot.addWidget(self.close_btn)
        root.addLayout(foot)
        self.timer = QTimer(self)
        self.timer.setInterval(400)
        self.timer.timeout.connect(self._poll)

    # -- páginas ------------------------------------------------------------------

    def _page_prepare(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        for n, text in enumerate([
            "Deixe o sistema antigo aberto neste PC, coletando normalmente.",
            "Ao começar, o Windows pede permissão de administrador (é exigência do Windows para escutar a "
            "rede). A coleta do Predict Eye fica pausada até o fim, para o sistema antigo conseguir falar "
            "com os módulos.",
            "Escolha um equipamento que possa ficar desligado alguns segundos.",
        ], 1):
            row = QHBoxLayout()
            num = label(str(n), "Step")
            num.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addWidget(num, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(label(text, "Help", wrap=True), 1)
            lay.addLayout(row)
        self.prep_error = Banner("", "danger")
        self.prep_error.hide()
        lay.addWidget(self.prep_error)
        self.remote_warn = Banner("A coleta do Predict Eye está rodando como serviço (ou em outro PC), e esta tela não "
                                  "consegue pausá-la. Os módulos aceitam uma conexão por vez: pare a coleta antes de "
                                  "aprender (Configurações → Iniciar com o Windows → parar o serviço) e reabra esta "
                                  "tela.", "warning")
        self.remote_warn.setVisible(self._collector_elsewhere())
        lay.addWidget(self.remote_warn)
        lay.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.start_btn = button("Começar a escutar", "primary", self._start, icon_name="activity")
        self.start_btn.setEnabled(not self._collector_elsewhere())
        row.addWidget(self.start_btn)
        lay.addLayout(row)
        return w

    def _collector_elsewhere(self) -> bool:
        """A coleta roda fora desta janela (serviço do Windows ou outro PC) e está viva."""
        if self.ctx.local:
            return False
        return bool(self.ctx.snapshot.get("engine", {}).get("alive"))

    def _page_listen(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.stats = label("Abrindo a escuta…", "Muted")
        lay.addWidget(self.stats)
        self.instr = Banner("", "info")
        lay.addWidget(self.instr)
        row = QHBoxLayout()
        self.off_btn = button("Já desliguei", "primary", self._mark_off)
        self.on_btn = button("Já liguei", "primary", self._mark_on)
        self.skip_btn = button("Pular o ligar", None, self._finish)
        for b in (self.off_btn, self.on_btn, self.skip_btn):
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(label("O que o sistema antigo gravou nos módulos (ao vivo):", "FieldLabel"))
        self.live = QListWidget()
        self.live.setObjectName("Mono")
        lay.addWidget(self.live, 1)
        self.hint = label("", "Help", wrap=True)
        lay.addWidget(self.hint)
        return w

    def _page_result(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.res_banner = Banner("", "success")
        lay.addWidget(self.res_banner)
        self.res_text = label("", "SectionTitle", wrap=True)
        lay.addWidget(self.res_text)
        lay.addWidget(label("O que o sistema antigo lê dos módulos (ajuda a montar o mapa das medidas):",
                            "FieldLabel"))
        self.reads = QListWidget()
        lay.addWidget(self.reads, 1)
        self.res_file = label("", "Muted", wrap=True)
        lay.addWidget(self.res_file)
        row = QHBoxLayout()
        row.addStretch(1)
        self.again_btn = button("Escutar de novo", None, self._again, icon_name="refresh")
        self.save_btn = button("Salvar no perfil", "primary", self._save)
        row.addWidget(self.again_btn)
        row.addWidget(self.save_btn)
        lay.addLayout(row)
        self.res_error = label("", "Error", wrap=True)
        lay.addWidget(self.res_error)
        return w

    # -- escuta ---------------------------------------------------------------------

    def _start(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        logs = logs_dir()
        self.out = logs / f"escuta_{stamp}.jsonl"
        self.stop_flag = logs / f"escuta_{stamp}.parar"
        self.out.write_text("", encoding="utf-8")
        self.events, self._line = [], 0
        self._finished_by_user = False
        self.t_listen, self.t_off, self.t_on = time.time(), None, None
        self.live.clear()
        self.prep_error.hide()
        ports = sorted({m.port for m in self.ctx.topo.masters} | set(L.DEFAULT_PORTS))
        if self.ctx.local and self.ctx.engine:
            for m in self.ctx.topo.masters:
                self.ctx.engine.pause_master(m.id, True)
                self._paused.append(m.id)
        self._running = True
        self.stack.setCurrentIndex(1)
        self._set_phase("off")
        self.timer.start()
        out, stop, launcher = self.out, self.stop_flag, self.launcher

        def work():
            return launcher(out, stop, ports, MAX_SECONDS)

        run_bg(work, on_ok=self._capture_ended, on_err=self._capture_failed, long=True)

    def _set_phase(self, phase: str) -> None:
        self._phase = phase
        self.off_btn.setVisible(phase == "off")
        self.on_btn.setVisible(phase == "on")
        self.skip_btn.setVisible(phase == "on")
        if phase == "off":
            self.instr.set("1) No SISTEMA ANTIGO, DESLIGUE um equipamento. Depois clique em \"Já desliguei\".", "info")
        else:
            self.instr.set("2) Agora LIGUE o mesmo equipamento pelo SISTEMA ANTIGO e clique em \"Já liguei\".", "info")

    def _poll(self) -> None:
        if self.out is None:
            return
        new, self._line = L.read_events(self.out, self._line)
        if len(self.events) > MAX_EVENTS:
            # memória limitada: todas as escritas ficam; das leituras, só as mais recentes
            writes = [e for e in self.events if e.get("kind") != "read"]
            reads = [e for e in self.events if e.get("kind") == "read"][-MAX_EVENTS // 2:]
            self.events = sorted(writes + reads, key=lambda e: e.get("t", 0))
        for ev in new:
            self.events.append(ev)
            kind = ev.get("kind")
            if kind == "stat":
                mods = len({e["module"] for e in self.events if "module" in e})
                self.stats.setText(f"Escutando… {ev['packets']} pacotes vistos · {ev['modbus']} mensagens Modbus · "
                                   f"{mods} módulo(s) conversando")
                self._update_hint(ev)
            elif kind in ("write", "write_ack") and not (kind == "write_ack" and self._has_write_for(ev)):
                when = datetime.fromtimestamp(ev["t"]).strftime("%H:%M:%S")
                what = (f"coil {ev['addr']} = {'ligado' if ev.get('value') else 'desligado'}" if ev["fc"] == 5
                        else f"gravou {ev.get('value') if ev.get('value') is not None else ev.get('values')} "
                             f"no endereço {ev['addr']} (função {ev['fc']:02d})")
                self.live.addItem(f"{when}  {ev['module']}  slave {ev['unit']}: {what}")
                self.live.scrollToBottom()
            elif kind == "error":
                self._fail(ev.get("msg", "Erro na escuta."))

    def _has_write_for(self, ack: dict) -> bool:
        return any(e.get("kind") == "write" and e.get("addr") == ack.get("addr") and abs(e["t"] - ack["t"]) < 2
                   for e in self.events[-50:])

    def _update_hint(self, stat: dict) -> None:
        elapsed = time.time() - (self.t_listen or time.time())
        if elapsed < 12:
            self.hint.setText("")
        elif stat.get("packets", 0) == 0:
            self.hint.setText("Nenhum pacote visto ainda. O Firewall do Windows pode estar bloqueando a escuta: se "
                              "aparecer um aviso do Firewall, clique em \"Permitir\". Confira também se este PC está "
                              "na rede dos módulos.")
        elif stat.get("modbus", 0) == 0:
            self.hint.setText("A rede está sendo escutada, mas o sistema antigo não falou com nenhum módulo. Ele está "
                              "aberto e coletando? (Se o Predict Eye estava conectado aos módulos, o sistema antigo "
                              "pode levar alguns segundos para reconectar.)")
        else:
            self.hint.setText("")

    def _mark_off(self) -> None:
        self.t_off = time.time()
        if not any(e.get("kind") in ("write", "write_ack") and e["t"] >= (self.t_listen or 0) for e in self.events):
            if not confirm(self, "Nada gravado ainda", "O app ainda não viu nenhum comando do sistema antigo. Ele "
                                                      "desligou mesmo pelo sistema antigo? Continuar assim mesmo?",
                           "Continuar"):
                self.t_off = None
                return
        self._set_phase("on")

    def _mark_on(self) -> None:
        self.t_on = time.time()
        self._finish()

    def _finish(self) -> None:
        self._finished_by_user = True
        if self.stop_flag:
            self.stop_flag.touch()
        QTimer.singleShot(1200, self._analyze)

    def _analyze(self) -> None:
        self._poll()
        self.timer.stop()
        self._resume()
        if self.t_off is None:
            self._show_prep_error("O aprendizado foi interrompido antes de desligar um equipamento.")
            return
        split = self.t_off + 0.3          # o comando de desligar chega antes do clique em "Já desliguei"
        on_window = (split, self.t_on + 1.0) if self.t_on else None
        off_start = max(self.t_listen or 0, self.t_off - OFF_LOOKBACK_S)
        self.learned = L.learn_command(self.events, (off_start, split), on_window)
        reads = L.summarize_reads(self.events)
        self.reads.clear()
        for line in reads or ["Nenhuma leitura do sistema antigo foi vista."]:
            self.reads.addItem(line)
        self.res_file.setText(f"Tudo o que foi escutado está em {self.out.name} (pasta de logs). Mande esse arquivo se "
                              "precisar de ajuda." if self.out else "")
        self.res_error.setText("")
        if self.learned is None:
            self.res_banner.set("Nenhum comando do sistema antigo foi visto ao desligar. Confira se ele desligou o "
                                "equipamento de verdade e tente de novo.", "warning")
            self.res_text.setText("")
            self.save_btn.setEnabled(False)
        else:
            m = self._master_for(self.learned.module)
            self.res_banner.set("Comando aprendido." + ("" if self.learned.confident else
                                                         " O \"ligar\" foi deduzido: confira com o teste do passo 5."),
                                "success" if self.learned.confident else "warning")
            text = self.learned.explanation
            prof = self.ctx.topo.profile(m.profile_id) if m else None
            if prof is not None and prof.address_base == 1:
                text += (" (Endereços na numeração do protocolo, que começa em 0. O perfil deste master conta a "
                         "partir do 1: ao salvar, eles aparecem lá com +1 — é o mesmo registrador.)")
            self.res_text.setText(text)
            self.save_btn.setEnabled(m is not None)
            if m is None:
                self.res_error.setText(f"O módulo {self.learned.module} ainda não está cadastrado. Cadastre-o "
                                       "(Cadastro → Masters → Procurar na rede) e escute de novo.")
            else:
                used = sum(1 for x in self.ctx.topo.masters if x.profile_id == m.profile_id)
                self.save_btn.setText(f"Salvar no perfil do master {m.name}" + (f" (usado por {used})" if used > 1
                                                                                 else ""))
        self.stack.setCurrentIndex(2)

    def _master_for(self, module: str):
        host, _, port = module.rpartition(":")
        return next((m for m in self.ctx.topo.masters if m.host == host and str(m.port) == port), None)

    def _capture_ended(self, code) -> None:
        if self._running and self.stack.currentIndex() == 1 and not self._finished_by_user:
            if code in (0, None):
                self._fail(f"A escuta terminou sozinha (tempo máximo de {MAX_SECONDS // 60} minutos). A coleta "
                           "do Predict Eye voltou. Clique em Começar de novo quando estiver pronto.")
            else:
                msgs = {5: "A escuta precisa de permissão de administrador.", 2: "Pedido de escuta inválido."}
                self._fail(msgs.get(code, f"A escuta terminou com erro ({code}). Veja o arquivo {self.out.name}."))
        self._running = False

    def _capture_failed(self, exc: Exception) -> None:
        self._running = False
        self._fail(str(exc) if str(exc) else error_text(exc))

    def _fail(self, msg: str) -> None:
        self.timer.stop()
        self._resume()
        if self.stop_flag:
            self.stop_flag.touch()
        self._show_prep_error(msg)

    def _show_prep_error(self, msg: str) -> None:
        self.prep_error.set(msg, "danger")
        self.prep_error.show()
        self.stack.setCurrentIndex(0)

    def _resume(self) -> None:
        if self.ctx.engine:
            for mid in self._paused:
                self.ctx.engine.pause_master(mid, False)
        self._paused = []

    def _again(self) -> None:
        self.stack.setCurrentIndex(0)

    # -- salvar -----------------------------------------------------------------------

    def _save(self) -> None:
        lc = self.learned
        m = self._master_for(lc.module) if lc else None
        if not lc or not m:
            return
        base = self.ctx.topo.profile(m.profile_id)
        if base is None:
            return
        on_value = lc.on_value if lc.on_value is not None else (1 if lc.off_value == 0 else 0)
        prof = with_relay_command(base, lc.fc, lc.address, on_value, lc.off_value, lc.unlock,
                                  slave_no=base.slave_for_unit(lc.unit))
        used = [x.name for x in self.ctx.topo.masters if x.profile_id == m.profile_id]
        if len(used) > 1 and not confirm(self, "Salvar no perfil",
                                         f"O perfil \"{base.name}\" é usado por {len(used)} masters "
                                         f"({', '.join(used[:6])}{'…' if len(used) > 6 else ''}). Todos passam a usar "
                                         "este comando. Continuar?", "Salvar"):
            return
        self.save_btn.setEnabled(False)

        def done(_):
            self.saved = True
            self.ctx.reload_topology()
            self.ctx.notify.emit("Comando aprendido salvo no perfil. Teste pelo Monitoramento.", "success")
            self.accept()

        def fail(exc):
            self.save_btn.setEnabled(True)
            self.res_error.setText(error_text(exc))

        run_bg(self.ctx.repo.save_profile, m.profile_id, prof, on_ok=done, on_err=fail)

    # -- fechar ---------------------------------------------------------------------------

    def _shutdown(self) -> None:
        self.timer.stop()
        if self.stop_flag:
            self.stop_flag.touch()
        self._resume()

    def reject(self) -> None:
        self._shutdown()
        super().reject()

    def accept(self) -> None:
        self._shutdown()
        super().accept()

    def closeEvent(self, e) -> None:
        self._shutdown()
        super().closeEvent(e)
