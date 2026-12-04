"""Procurar módulos na rede e cadastrar tudo de uma vez (sem o ezTCP Manager)."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QProgressBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..device import netscan
from ..model import Line, Master
from . import theme as T
from .context import AppContext
from .tasks import error_text, run_bg
from .widgets import Field, button, label


class _Bridge(QObject):
    progress = Signal(int, int, str)


def master_name(pattern: str, mod: netscan.FoundModule) -> str:
    return (pattern or "Master {ip}").replace("{ip}", mod.host).replace("{final}", mod.last_octet).strip()


class NetworkScanDialog(QDialog):
    def __init__(self, parent, ctx: AppContext, hosts_text: str | None = None, ports: list[int] | None = None,
                 timeout: float = 0.4):
        super().__init__(parent)
        self.ctx = ctx
        self.ports = ports
        self.timeout = timeout
        self.found: list[netscan.FoundModule] = []
        self.created = 0
        self._cancel = False
        self._running = False
        self.bridge = _Bridge()
        self.bridge.progress.connect(self._on_progress)
        self.setWindowTitle("Procurar módulos na rede")
        self.setMinimumSize(860, 680)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 16)
        lay.setSpacing(10)
        lay.addWidget(label("Procurar módulos na rede", "PageTitle"))
        lay.addWidget(label(
            "O app procura, na faixa de IPs abaixo, os módulos que respondem Modbus, e descobre a porta, o "
            "protocolo e quantos slaves cada um tem. É o \"Search\" do ezTCP Manager, sem precisar dele. Só lê: "
            "nada é alterado nos módulos.", "Help", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(12)
        self.range = QLineEdit(hosts_text or netscan.default_range())
        self.range.setObjectName("Mono")
        row.addWidget(Field("Faixa de IPs", self.range, "A rede dos módulos. Já vem preenchida com a rede deste PC.",
                            "192.168.20.1-254"), 1)
        self.count = QCheckBox("Contar os slaves de cada módulo")
        self.count.setChecked(True)
        row.addWidget(self.count, 0, Qt.AlignmentFlag.AlignVCenter)
        self.start_btn = button("Procurar", "primary", self._start, icon_name="search")
        row.addWidget(self.start_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.hide()
        lay.addWidget(self.bar)
        self.status = label("", "Help", wrap=True)
        lay.addWidget(self.status)

        self.table = QTableWidget(0, 5)
        self.table.setObjectName("CellTable")
        self.table.setHorizontalHeaderLabels(["Cadastrar", "Endereço", "Protocolo", "Slaves que responderam",
                                              "Situação"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        hh = self.table.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for c, w in ((0, 84), (1, 190), (2, 150), (3, 200)):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(c, w)
        lay.addWidget(self.table, 1)

        form = QGridLayout()
        form.setHorizontalSpacing(14)
        self.pattern = QLineEdit("Master {ip}")
        self.profile = QComboBox()
        for pid, p in ctx.topo.profiles:
            self.profile.addItem(p.name, pid)
        self.make_lines = QCheckBox("Criar uma linha para cada módulo, com o mesmo nome")
        self.make_lines.setChecked(True)
        self.make_eqs = QCheckBox("Cadastrar os slaves encontrados como equipamentos")
        self.make_eqs.setChecked(True)
        form.addWidget(Field("Nome dos masters", self.pattern,
                             "{ip} vira o IP e {final} o último número dele (SMD-{final} → SMD-214). Dá para "
                             "renomear depois."), 0, 0)
        form.addWidget(Field("Perfil de comunicação", self.profile,
                             "Use o mesmo perfil para módulos do mesmo tipo."), 0, 1)
        form.addWidget(self.make_lines, 1, 0)
        form.addWidget(self.make_eqs, 1, 1)
        lay.addLayout(form)
        self.error = label("", "Error", wrap=True)
        lay.addWidget(self.error)
        foot = QHBoxLayout()
        foot.addStretch(1)
        self.close_btn = button("Fechar", None, self.reject)
        self.save_btn = button("Cadastrar selecionados", "primary", self._save)
        self.save_btn.setEnabled(False)
        foot.addWidget(self.close_btn)
        foot.addWidget(self.save_btn)
        lay.addLayout(foot)

    # -- procurar ---------------------------------------------------------------

    def _start(self) -> None:
        try:
            hosts = netscan.parse_range(self.range.text())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self._cancel = False
        self._running = True
        self.start_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.table.setRowCount(0)
        self.bar.show()
        self.bar.setRange(0, len(hosts))
        self.bar.setValue(0)
        self.status.setText(f"Procurando em {len(hosts)} endereço(s)…")
        skip = {m.address for m in self.ctx.topo.masters}
        count = self.count.isChecked()
        bridge = self.bridge
        ports, timeout = self.ports, self.timeout

        def work():
            return netscan.scan_network(hosts, ports=ports, count_slaves=count, timeout=timeout, skip=skip,
                                        progress=bridge.progress.emit, cancelled=lambda: self._cancel)

        run_bg(work, on_ok=self._done, on_err=self._failed, long=True)

    def _on_progress(self, done: int, total: int, text: str) -> None:
        if done >= total:
            self.bar.setRange(0, 0)
        else:
            self.bar.setValue(done)
        self.status.setText(text)

    def _failed(self, exc: Exception) -> None:
        self._running = False
        self.start_btn.setEnabled(True)
        self.bar.hide()
        self.status.setText("✖ " + error_text(exc))

    def _done(self, found: list[netscan.FoundModule]) -> None:
        self._running = False
        self.start_btn.setEnabled(True)
        self.bar.hide()
        self.found = found
        self.table.setRowCount(0)
        for m in found:
            r = self.table.rowCount()
            self.table.insertRow(r)
            chk = QTableWidgetItem()
            usable = m.framing is not None and m.note != "já cadastrado"
            if usable:
                chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                chk.setCheckState(Qt.CheckState.Checked)
            else:
                chk.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(r, 0, chk)
            addr = QTableWidgetItem(m.address)
            addr.setFont(T.font("mono", 12))
            self.table.setItem(r, 1, addr)
            proto = {"tcp": "Modbus TCP", "rtu": "RTU sobre TCP"}.get(m.framing or "", "—")
            self.table.setItem(r, 2, QTableWidgetItem(proto))
            if m.units:
                units = (f"{len(m.units)} (" + ", ".join(str(u) for u in m.units[:8])
                         + ("…" if len(m.units) > 8 else "") + ")")
            else:
                units = "—" if m.framing else ""
            self.table.setItem(r, 3, QTableWidgetItem(units))
            note = m.note or ("novo" if usable else "")
            it = QTableWidgetItem(note)
            it.setForeground(T.qcolor(T.SUCCESS_INK if note == "novo" else T.INK_3))
            self.table.setItem(r, 4, it)
        new = [m for m in found if m.framing and m.note != "já cadastrado"]
        known = sum(1 for m in found if m.note == "já cadastrado")
        if not found:
            self.status.setText("Nenhum módulo encontrado nesta faixa. Confira se este PC está na mesma rede dos "
                                "módulos (veja o IP no visor do master) e a faixa digitada.")
        else:
            self.status.setText(f"✔ {len(new)} módulo(s) novo(s) encontrado(s)"
                                + (f", {known} já cadastrado(s)" if known else "")
                                + ". Confira e clique em \"Cadastrar selecionados\". Faltou algum? O módulo aceita "
                                "uma conexão por vez: se o sistema antigo estiver conectado nele, feche-o e procure "
                                "de novo.")
        self.save_btn.setEnabled(bool(new))

    # -- cadastrar ---------------------------------------------------------------

    def _selected(self) -> list[netscan.FoundModule]:
        out = []
        for r, m in enumerate(self.found):
            it = self.table.item(r, 0)
            if it is not None and it.flags() & Qt.ItemFlag.ItemIsUserCheckable and \
                    it.checkState() == Qt.CheckState.Checked:
                out.append(m)
        return out

    def _save(self) -> None:
        mods = self._selected()
        if not mods:
            self.error.setText("Marque ao menos um módulo.")
            return
        pattern = self.pattern.text().strip() or "Master {ip}"
        names = [master_name(pattern, m) for m in mods]
        if len(set(names)) != len(names):
            self.error.setText("Dois módulos ficariam com o mesmo nome. Use {ip} ou {final} no nome.")
            return
        pid = self.profile.currentData()
        make_lines, make_eqs = self.make_lines.isChecked(), self.make_eqs.isChecked()
        repo = self.ctx.repo
        self.save_btn.setEnabled(False)
        self.error.setText("")

        def work():
            done, problems = 0, []
            for m, name in zip(mods, names):
                try:
                    line_id = repo.save_line(Line(name=name)) if make_lines else None
                    mid = repo.save_master(Master(name=name, host=m.host, port=m.port, protocol=m.framing or "tcp",
                                                  profile_id=pid, timeout_ms=1000))
                    if make_eqs and m.units:
                        repo.bulk_create_equipment(mid, line_id, m.units, "Equipamento {n:02d}")
                    done += 1
                except Exception as exc:  # noqa: BLE001 - segue com os outros e relata no fim
                    problems.append(f"{m.address}: {error_text(exc)}")
            return done, problems

        def finished(res):
            done, problems = res
            self.created = done
            self.ctx.reload_topology()
            if problems:
                self.error.setText("Não cadastrados:\n" + "\n".join(problems))
                self.save_btn.setEnabled(True)
                return
            self.ctx.notify.emit(f"{done} módulo(s) cadastrado(s). Renomeie as linhas e os equipamentos no "
                                 "Cadastro.", "success")
            self.accept()

        run_bg(work, on_ok=finished, on_err=lambda e: (self.save_btn.setEnabled(True),
                                                        self.error.setText(error_text(e))))

    def reject(self) -> None:
        self._cancel = True
        super().reject()
