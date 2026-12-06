"""Cadastro: linhas, equipamentos, módulos master e perfis de comunicação."""

from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...db.repo import ValidationError
from ...device.profile import (
    ADDRESS_BASES,
    FUNCTION_LABELS,
    MEASUREMENTS,
    Point,
    Profile,
    RelayWrite,
    default_wyes_profile,
)
from ...engine.state import MASTER_STATE_LABELS, STATE_LABELS
from ...modbus.codec import DATA_TYPES, TYPE_LABELS, TYPE_SHORT, WORD_ORDERS
from .. import theme as T
from ..components import CompactDoubleSpinBox, TabView, no_buttons
from ..context import AppContext
from ..icons import dot_icon, icon
from ..dialogs import EquipmentDialog, LineDialog, MasterDialog, ScanDialog
from ..tasks import error_text, run_bg
from ..widgets import Banner, Field, button, confirm, info, label, section, state_text, visual_state

EQ_COLS = ["Nome", "Situação agora", "Master", "IP do master", "Slave", "Comandos", "Código"]


class RegistryPage(QWidget):
    go_to = Signal(str, object)

    def __init__(self, ctx: AppContext):
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 16, 24, 16)
        self.tabs = TabView()
        root.addWidget(self.tabs)
        self.tabs.addTab(self._build_equipment_tab(), "Linhas e equipamentos", "layers")
        self.tabs.addTab(self._build_master_tab(), "Módulos master", "plug")
        self.profile_editor = ProfileEditor(ctx)
        self.tabs.addTab(self.profile_editor, "Perfis de comunicação", "server")
        ctx.topology_changed.connect(self.refresh)
        ctx.snapshot_updated.connect(self._update_states)

    # =====================================================================
    # Linhas e equipamentos
    # =====================================================================

    def _build_equipment_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(button("Nova linha", None, self._new_line, icon_name="plus"))
        bar.addWidget(button("Novo equipamento", "primary", self._new_eq, icon_name="plus"))
        bar.addSpacing(12)
        self.edit_btn = button("Editar", None, self._edit_selected, icon_name="pencil")
        self.del_btn = button("Excluir", "danger", self._delete_selected, icon_name="trash")
        bar.addWidget(self.edit_btn)
        bar.addWidget(self.del_btn)
        bar.addStretch(1)
        self.eq_search = QLineEdit()
        self.eq_search.setPlaceholderText("Filtrar por nome, código, slave ou IP")
        self.eq_search.addAction(icon("search", T.INK_4, 15), QLineEdit.ActionPosition.LeadingPosition)
        self.eq_search.setClearButtonEnabled(True)
        self.eq_search.setFixedWidth(260)
        self.eq_search.textChanged.connect(self._fill_tree)
        bar.addWidget(self.eq_search)
        lay.addLayout(bar)
        lay.addWidget(label("Dê dois cliques para editar. Excluir um equipamento mantém o histórico de consumo.",
                            "Muted"))
        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(EQ_COLS))
        self.tree.setHeaderLabels(EQ_COLS)
        self.tree.setUniformRowHeights(True)
        self.tree.setIconSize(QSize(10, 10))
        self.tree.setStyleSheet("QTreeView::item { min-height: 32px; }")
        self.tree.itemDoubleClicked.connect(lambda *_: self._edit_selected())
        self.tree.itemSelectionChanged.connect(self._sel_changed)
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c, width in ((1, 170), (2, 150), (3, 160), (4, 64), (5, 120), (6, 110)):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(c, width)
        lay.addWidget(self.tree, 1)
        self._sel_changed()
        return w

    def _fill_tree(self) -> None:
        topo = self.ctx.topo
        expanded = {self.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                    for i in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(i).isExpanded()}
        sel = self._selected()
        self.tree.clear()
        q = self.eq_search.text().strip().lower()
        groups = [(ln.id, ln.name, ln) for ln in topo.lines]
        groups.append((None, "Sem linha", None))
        masters = {m.id: m for m in topo.masters}
        self._eq_items: dict[int, QTreeWidgetItem] = {}
        for line_id, name, ln in groups:
            eqs = [e for e in topo.equipment if e.line_id == line_id]
            if q:
                def hit(e):
                    m = masters.get(e.master_id)
                    return (q in e.name.lower() or q in (e.code or "").lower() or q == str(e.slave_no)
                            or (m is not None and q in f"{m.host}:{m.port}"))
                eqs = [e for e in eqs if hit(e)]
            if ln is None and not eqs:
                continue
            if q and not eqs:
                continue
            top = QTreeWidgetItem([f"{name}  ({len(eqs)})"])
            top.setData(0, Qt.ItemDataRole.UserRole, ("line", line_id))
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            self.tree.addTopLevelItem(top)
            for e in sorted(eqs, key=lambda x: (x.sort_order, x.name)):
                m = masters.get(e.master_id)
                it = QTreeWidgetItem([e.name, "", m.name if m else "?", f"{m.host}:{m.port}" if m else "?",
                                      f"{e.slave_no:02d}", "Liga/desliga" if e.controllable else "Só monitora",
                                      e.code])
                it.setData(0, Qt.ItemDataRole.UserRole, ("eq", e.id))
                it.setFont(3, T.font("mono", 12))
                it.setFont(4, T.font("mono", 12))
                if m:
                    it.setToolTip(3, f"{m.name} · {m.host}:{m.port} · "
                                     f"{'Modbus TCP' if m.protocol == 'tcp' else 'RTU sobre TCP'}")
                if not e.enabled:
                    it.setForeground(0, T.qcolor(T.INK_4))
                top.addChild(it)
                self._eq_items[e.id] = it
            top.setExpanded(not expanded or ("line", line_id) in expanded or bool(q))
        if sel:
            self._reselect(sel)
        self._update_states(self.ctx.snapshot)

    def _reselect(self, sel) -> None:
        it = None
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top.data(0, Qt.ItemDataRole.UserRole) == sel:
                it = top
            for j in range(top.childCount()):
                if top.child(j).data(0, Qt.ItemDataRole.UserRole) == sel:
                    it = top.child(j)
        if it:
            self.tree.setCurrentItem(it)

    def _update_states(self, snap: dict) -> None:
        for eq_id, it in getattr(self, "_eq_items", {}).items():
            e = self.ctx.topo.eq(eq_id)
            live = snap.get("equipment", {}).get(eq_id) or {"state": "disabled" if e and not e.enabled else "unknown"}
            v = visual_state(live)
            text = "Desativado" if e and not e.enabled else state_text(live)
            it.setText(1, text)
            it.setIcon(1, dot_icon(T.STATE_COLORS.get(v, T.INK_4), 10))
            it.setForeground(1, T.qcolor(T.STATE_INK.get(v, T.INK_2)))
        for row in range(self.mtable.rowCount() if hasattr(self, "mtable") else 0):
            item = self.mtable.item(row, 0)
            if item is None:
                continue
            mid = item.data(Qt.ItemDataRole.UserRole)
            st = snap.get("masters", {}).get(mid) or {}
            state = st.get("state", "")
            cell = QTableWidgetItem(MASTER_STATE_LABELS.get(state, "—"))
            cell.setIcon(dot_icon(T.STATE_COLORS.get(state, T.INK_4), 10))
            cell.setForeground(T.qcolor(T.STATE_INK.get(state, T.INK_2)))
            self.mtable.setItem(row, 5, cell)

    def _selected(self):
        it = self.tree.currentItem() if hasattr(self, "tree") else None
        return it.data(0, Qt.ItemDataRole.UserRole) if it else None

    def _sel_changed(self) -> None:
        sel = self._selected()
        self.edit_btn.setEnabled(bool(sel) and not (sel[0] == "line" and sel[1] is None))
        self.del_btn.setEnabled(bool(sel) and not (sel[0] == "line" and sel[1] is None))

    def _after_save(self) -> None:
        self.ctx.reload_topology()

    def _new_line(self) -> None:
        if LineDialog(self, self.ctx).exec():
            self._after_save()

    def _new_eq(self) -> None:
        sel = self._selected()
        dlg = EquipmentDialog(self, self.ctx)
        if sel and sel[0] == "line":
            dlg.line.setCurrentIndex(max(0, dlg.line.findData(sel[1])))
        if dlg.exec():
            self._after_save()

    def edit_equipment(self, eq_id: int) -> None:
        self.tabs.setCurrentIndex(0)
        e = self.ctx.topo.eq(eq_id)
        if e and EquipmentDialog(self, self.ctx, deepcopy(e)).exec():
            self._after_save()

    def _edit_selected(self) -> None:
        sel = self._selected()
        if not sel:
            return
        kind, ident = sel
        if kind == "eq":
            self.edit_equipment(ident)
        elif ident is not None:
            ln = next((x for x in self.ctx.topo.lines if x.id == ident), None)
            if ln and LineDialog(self, self.ctx, deepcopy(ln)).exec():
                self._after_save()

    def _delete_selected(self) -> None:
        sel = self._selected()
        if not sel:
            return
        kind, ident = sel
        if kind == "eq":
            e = self.ctx.topo.eq(ident)
            if not e or not confirm(self, "Excluir equipamento",
                                    f"Excluir '{e.name}'? O histórico de consumo continua guardado, mas ele sai do "
                                    "monitoramento e dos agendamentos.", "Excluir", True):
                return
            fn, arg = self.ctx.repo.delete_equipment, ident
        else:
            ln = next((x for x in self.ctx.topo.lines if x.id == ident), None)
            if not ln or not confirm(self, "Excluir linha", f"Excluir a linha '{ln.name}'?", "Excluir", True):
                return
            fn, arg = self.ctx.repo.delete_line, ident
        run_bg(fn, arg, on_ok=lambda _: self._after_save(),
               on_err=lambda exc: info(self, "Não foi possível excluir", error_text(exc), True))

    # =====================================================================
    # Masters
    # =====================================================================

    def _build_master_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        bar.addWidget(button("Procurar na rede", "primary", self.scan_network,
                             "Acha os módulos da rede (IP, porta, protocolo e slaves) e cadastra tudo de uma vez.",
                             icon_name="search"))
        bar.addWidget(button("Novo master", None, self._new_master, icon_name="plus"))
        bar.addSpacing(12)
        self.m_edit = button("Editar", None, self._edit_master, icon_name="pencil")
        self.m_scan = button("Detectar slaves", None, self._scan_master,
                             "Pergunta a cada número de slave (1 a 40) e cadastra os que responderem.")
        self.m_disc = button("Descobrir mapa", None, self._discover_master,
                             "Reconhece sozinho onde estão consumo, corrente, tensão e temperatura neste módulo.",
                             icon_name="search")
        self.m_diag = button("Abrir no diagnóstico", None, self._diag_master, icon_name="activity")
        self.m_del = button("Excluir", "danger", self._delete_master, icon_name="trash")
        for b in (self.m_edit, self.m_scan, self.m_disc, self.m_diag, self.m_del):
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)
        lay.addWidget(label("Um master por módulo com visor. Os equipamentos (slaves) são cadastrados depois, "
                            "à mão ou com 'Detectar slaves'.", "Muted"))
        self.mtable = QTableWidget(0, 6)
        self.mtable.setHorizontalHeaderLabels(["Nome", "Endereço", "Protocolo", "Perfil", "Equipamentos", "Situação agora"])
        self.mtable.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.mtable.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.mtable.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.mtable.verticalHeader().hide()
        self.mtable.verticalHeader().setDefaultSectionSize(38)
        self.mtable.setShowGrid(False)
        self.mtable.setIconSize(QSize(10, 10))
        mh = self.mtable.horizontalHeader()
        mh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        mh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c, width in ((1, 170), (2, 130), (3, 240), (4, 110), (5, 170)):
            mh.setSectionResizeMode(c, QHeaderView.ResizeMode.Interactive)
            self.mtable.setColumnWidth(c, width)
        self.mtable.itemDoubleClicked.connect(lambda *_: self._edit_master())
        self.mtable.itemSelectionChanged.connect(self._m_sel)
        lay.addWidget(self.mtable, 1)
        self._m_sel()
        return w

    def _fill_masters(self) -> None:
        topo = self.ctx.topo
        sel = self._sel_master()
        self.mtable.setRowCount(0)
        pnames = {pid: p.name for pid, p in topo.profiles}
        for m in topo.masters:
            r = self.mtable.rowCount()
            self.mtable.insertRow(r)
            n = sum(1 for e in topo.equipment if e.master_id == m.id)
            cells = [m.name + ("" if m.enabled else "  (desativado)"), f"{m.host}:{m.port}",
                     "Modbus TCP" if m.protocol == "tcp" else "RTU sobre TCP", pnames.get(m.profile_id, "?"),
                     str(n), ""]
            for c, text in enumerate(cells):
                it = QTableWidgetItem(text)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, m.id)
                if c == 1:
                    it.setFont(T.font("mono", 12))
                self.mtable.setItem(r, c, it)
            if m.id == sel:
                self.mtable.selectRow(r)
        self._update_states(self.ctx.snapshot)
        self._m_sel()

    def _sel_master(self):
        rows = self.mtable.selectionModel().selectedRows() if self.mtable.selectionModel() else []
        if not rows:
            return None
        it = self.mtable.item(rows[0].row(), 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _m_sel(self) -> None:
        has = self._sel_master() is not None
        for b in (self.m_edit, self.m_scan, self.m_disc, self.m_diag, self.m_del):
            b.setEnabled(has)

    def _new_master(self) -> None:
        if not self.ctx.topo.profiles:
            info(self, "Sem perfil", "Nenhum perfil de comunicação encontrado. Reabra o app.", True)
            return
        dlg = MasterDialog(self, self.ctx)
        if dlg.exec():
            self._after_save()
            if confirm(self, "Detectar slaves agora?",
                       "Master salvo. Quer procurar agora os slaves ligados a ele e cadastrá-los?", "Detectar slaves"):
                from ...model import Master

                m = Master(id=getattr(dlg, "result_id", None), name=dlg.master.name, host=dlg.master.host,
                           port=dlg.master.port, protocol=dlg.master.protocol, profile_id=dlg.master.profile_id,
                           timeout_ms=dlg.master.timeout_ms)
                if m.id and ScanDialog(self, self.ctx, m).exec():
                    self._after_save()

    def scan_network(self) -> None:
        from ..netscan_dialog import NetworkScanDialog

        if not self.ctx.topo.profiles:
            info(self, "Sem perfil", "Nenhum perfil de comunicação encontrado. Reabra o app.", True)
            return
        self.tabs.setCurrentIndex(1)   # aba "Módulos master"
        if NetworkScanDialog(self, self.ctx).exec():
            self._after_save()

    def _edit_master(self) -> None:
        m = self.ctx.topo.master(self._sel_master())
        if m and MasterDialog(self, self.ctx, deepcopy(m)).exec():
            self._after_save()

    def _scan_master(self) -> None:
        m = self.ctx.topo.master(self._sel_master())
        if m and ScanDialog(self, self.ctx, m).exec():
            self._after_save()

    def _discover_master(self) -> None:
        m = self.ctx.topo.master(self._sel_master())
        if not m:
            return
        from ..discovery_dialog import DiscoveryDialog

        dlg = DiscoveryDialog(self, self.ctx, m)
        dlg.exec()
        if dlg.applied:
            self._after_save()

    def _diag_master(self) -> None:
        mid = self._sel_master()
        if mid:
            self.go_to.emit("diagnostics", mid)

    def _delete_master(self) -> None:
        m = self.ctx.topo.master(self._sel_master())
        if not m:
            return
        n = sum(1 for e in self.ctx.topo.equipment if e.master_id == m.id)
        text = f"Excluir o master '{m.name}' ({m.host}:{m.port})?"
        if n:
            text += f"\n\nOs {n} equipamento(s) ligados a ele também serão excluídos do cadastro (o histórico fica)."
        if not confirm(self, "Excluir master", text, "Excluir", True):
            return
        run_bg(self.ctx.repo.delete_master, m.id, True, on_ok=lambda _: self._after_save(),
               on_err=lambda exc: info(self, "Não foi possível excluir", error_text(exc), True))

    # =====================================================================

    def refresh(self) -> None:
        self._fill_tree()
        self._fill_masters()
        self.profile_editor.refresh()


# ===========================================================================
# Editor de perfil (mapa de registradores)
# ===========================================================================

# Textos curtos dentro da tabela (o texto completo aparece ao passar o mouse)
FC_SHORT = {1: "01 · Coils", 2: "02 · Discretas", 3: "03 · Holding", 4: "04 · Input"}
TYPE_CELL = {"uint16": "uint16", "int16": "int16", "uint32": "uint32", "int32": "int32", "float32": "float32",
             "bit": "bit", "bool": "coil"}

POINT_ORDER = ["voltage", "current", "current_2", "current_3", "power", "energy", "temperature", "power_factor",
               "relay_state"]


class ProfileEditor(QWidget):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.current_id: int | None = None
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.setFixedWidth(230)
        self.list.setWordWrap(True)
        self.list.currentItemChanged.connect(self._load_selected)
        left.addWidget(self.list, 1)
        left.addWidget(button("Duplicar perfil", None, self._duplicate,
                              "Cria uma cópia para testar outro mapa sem mexer no atual.", icon_name="plus"))
        self.use_btn = button("Usar em vários masters…", None, self._assign_masters,
                              "Escolha de uma vez quais masters usam este perfil (ex.: todas as linhas de módulo "
                              "único).", icon_name="server")
        left.addWidget(self.use_btn)
        self.del_btn = button("Excluir perfil", "danger", self._delete, icon_name="trash")
        left.addWidget(self.del_btn)
        root.addLayout(left)

        frame, lay = section("Mapa de registradores",
                             "Diz ao app em qual endereço Modbus está cada medida. O fabricante não publica o mapa "
                             "do WYES; confirme os endereços no Diagnóstico (leitor de registradores) antes de usar "
                             "em produção. Mudanças valem para todos os masters que usam este perfil.")
        self.unconfirmed = Banner("Este perfil ainda não foi confirmado no equipamento real.", "warning")
        lay.addWidget(self.unconfirmed)
        top = QGridLayout()
        top.setHorizontalSpacing(14)
        self.name = QLineEdit()
        self.addressing = QComboBox()
        self.addressing.addItem("Cada slave tem o seu Unit ID (slave 5 → Unit ID 5)", "unit_id")
        self.addressing.addItem("Todos no mesmo Unit ID, em blocos de registradores", "block")
        self.unit_offset = QSpinBox()
        self.unit_offset.setMaximumWidth(220)
        self.unit_offset.setRange(-247, 247)
        self.fixed_unit = QSpinBox()
        self.fixed_unit.setMaximumWidth(220)
        self.fixed_unit.setRange(0, 247)
        self.stride = QSpinBox()
        self.stride.setMaximumWidth(220)
        self.stride.setRange(0, 10000)
        top.addWidget(Field("Nome do perfil", self.name), 0, 0, 1, 2)
        top.addWidget(Field("Como o master separa os slaves", self.addressing), 1, 0, 1, 2)
        self.f_offset = Field("Somar ao número do slave", self.unit_offset, "Normalmente 0.")
        self.f_fixed = Field("Unit ID fixo", self.fixed_unit)
        self.f_stride = Field("Registradores por slave", self.stride, "Ex.: 20 → slave 2 começa no endereço base + 20.")
        top.addWidget(self.f_offset, 2, 0)
        top.addWidget(self.f_fixed, 2, 0)
        top.addWidget(self.f_stride, 2, 1)
        self.addr_base = QComboBox()
        for b, text in ADDRESS_BASES.items():
            self.addr_base.addItem(text, b)
        top.addWidget(Field("Numeração dos endereços", self.addr_base,
                            "Valores trocados ou vindos do endereço vizinho (ex.: temperatura no lugar do consumo)? "
                            "Troque aqui. Com \"começa em 1\", o endereço 7 digitado lê o registrador 6 do "
                            "protocolo — igual ao manual e ao sistema antigo."), 3, 0, 1, 2)
        self.addressing.currentIndexChanged.connect(self._addr_mode)
        lay.addLayout(top)

        self.table = QTableWidget(len(POINT_ORDER), 8)
        self.table.setHorizontalHeaderLabels(["Medida", "Ler", "Função", "Endereço", "Tipo", "Ordem", "Escala", "Bit"])
        self.table.setObjectName("CellTable")
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(46)
        self.table.setShowGrid(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        hh = self.table.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 48), (2, 150), (3, 96), (4, 118), (5, 104), (6, 104), (7, 72)):
            hh.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setMinimumHeight(46 * len(POINT_ORDER) + 46)
        self.rows: dict[str, dict] = {}
        for r, key in enumerate(POINT_ORDER):
            name, unit = MEASUREMENTS[key]
            self.table.setItem(r, 0, QTableWidgetItem(f"{name} ({unit})" if unit else name))
            en = QCheckBox()
            en.setToolTip("Ler esta medida")
            en_box = QWidget()
            en_lay = QHBoxLayout(en_box)
            en_lay.setContentsMargins(0, 0, 0, 0)
            en_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            en_lay.addWidget(en)
            fc = QComboBox()
            for i, (f, t) in enumerate(FUNCTION_LABELS.items()):
                fc.addItem(FC_SHORT.get(f, t), f)
                fc.setItemData(i, t, Qt.ItemDataRole.ToolTipRole)
            fc.view().setMinimumWidth(200)
            addr = no_buttons(QSpinBox())
            addr.setRange(0, 65536)
            addr.setToolTip("Endereço Modbus, na numeração escolhida acima (começa em 0 ou em 1)")
            typ = QComboBox()
            for i, t in enumerate(DATA_TYPES):
                typ.addItem(TYPE_CELL.get(t, t), t)
                typ.setItemData(i, f"{TYPE_SHORT[t]} — {TYPE_LABELS[t]}", Qt.ItemDataRole.ToolTipRole)
            typ.setToolTip("Tipo do dado (passe o mouse nas opções para ver a explicação)")
            order = QComboBox()
            for o in WORD_ORDERS:
                order.addItem(o, o)
            scale = no_buttons(CompactDoubleSpinBox())
            scale.setDecimals(6)
            scale.setRange(-1e6, 1e6)
            scale.setToolTip("O valor lido é multiplicado por este número. Ex.: 0,1 ou 0,01")
            bit = no_buttons(QSpinBox())
            bit.setRange(0, 15)
            bit.setToolTip("Só para tipo 'bit de registrador': qual bit (0 a 15) indica ligado")
            for wdg in (addr, scale, bit):
                wdg.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            for c, wdg in enumerate((en_box, fc, addr, typ, order, scale, bit), 1):
                self.table.setCellWidget(r, c, wdg)
            self.rows[key] = dict(enabled=en, fc=fc, address=addr, type=typ, word_order=order, scale=scale, bit=bit)
        lay.addWidget(self.table)
        lay.addWidget(label("Escala: o valor lido é multiplicado por ela. Ex.: o módulo envia 2205 e a tensão real é "
                            "220,5 V → escala 0,1. Ordem: só para tipos de 32 bits (ABCD é o mais comum). "
                            "Corrente — medições 2 e 3: para equipamentos trifásicos (ex.: forno), com uma medição "
                            "por fase. A corrente do equipamento passa a ser a SOMA das medições marcadas.",
                            "Help", wrap=True))

        derive_box = QGridLayout()
        derive_box.setHorizontalSpacing(14)
        self.derive = QCheckBox("Calcular a potência pela corrente (para módulos que não medem potência)")
        self.d_volts = QSpinBox()
        self.d_volts.setRange(1, 1000)
        self.d_volts.setSuffix(" V")
        self.d_volts.setMaximumWidth(160)
        self.d_pf = CompactDoubleSpinBox()
        self.d_pf.setDecimals(2)
        self.d_pf.setRange(0.1, 1.0)
        self.d_pf.setSingleStep(0.05)
        self.d_pf.setMaximumWidth(160)
        self.d_three = QCheckBox("Equipamento trifásico (3 fases)")
        derive_box.addWidget(label("Potência calculada", "SectionTitle"), 0, 0, 1, 2)
        derive_box.addWidget(self.derive, 1, 0, 1, 2)
        derive_box.addWidget(Field("Tensão da rede", self.d_volts, "Usada quando o módulo não mede a tensão. "
                                   "No trifásico: a tensão ENTRE FASES (ex.: 220 ou 380)."), 2, 0)
        derive_box.addWidget(Field("Fator de potência", self.d_pf, "1 para resistências (fornos, aquecedores)."), 2, 1)
        derive_box.addWidget(self.d_three, 3, 0, 1, 2)
        derive_box.addWidget(label("Potência = corrente × tensão × fator de potência (trifásico: × 1,73, com a média "
                                   "das medições de corrente). A tensão e o fator de potência lidos do módulo têm "
                                   "prioridade. Só vale com a linha \"Potência\" desmarcada e a \"Corrente\" "
                                   "marcada. O consumo é calculado a partir dessa potência.",
                                   "Help", wrap=True), 4, 0, 1, 2)
        self.derive.toggled.connect(lambda on: (self.d_volts.setEnabled(on), self.d_pf.setEnabled(on),
                                                self.d_three.setEnabled(on)))
        lay.addLayout(derive_box)

        relay_box = QGridLayout()
        relay_box.setHorizontalSpacing(14)
        self.r_enabled = QCheckBox("Este perfil permite ligar/desligar")
        self.r_fc = QComboBox()
        self.r_fc.addItem("05 · Escrever coil (liga/desliga)", 5)
        self.r_fc.addItem("06 · Escrever registrador", 6)
        self.r_fc.addItem("16 · Escrever registradores (múltipla)", 16)
        self.r_addr = QSpinBox()
        self.r_addr.setRange(0, 65536)
        self.r_on = QSpinBox()
        self.r_on.setRange(0, 65535)
        self.r_off = QSpinBox()
        self.r_off.setRange(0, 65535)
        self.r_unlock = QCheckBox("Antes de cada comando, destravar a escrita (função 06)")
        self.r_unlock_addr = QSpinBox()
        self.r_unlock_addr.setRange(0, 65536)
        self.r_unlock_val = QSpinBox()
        self.r_unlock_val.setRange(0, 65535)
        self.r_unlock.toggled.connect(lambda on: (self.r_unlock_addr.setEnabled(on), self.r_unlock_val.setEnabled(on)))
        self.verify = QCheckBox("Confirmar lendo o estado do relé após o comando")
        self.verify_ms = QSpinBox()
        self.verify_ms.setRange(0, 10000)
        self.verify_ms.setSuffix(" ms")
        self.confirmed = QCheckBox("Mapa conferido no equipamento real")
        relay_box.setVerticalSpacing(10)
        relay_box.addWidget(label("Comando do relé (ligar/desligar)", "SectionTitle"), 0, 0, 1, 2)
        relay_box.addWidget(self.r_enabled, 1, 0, 1, 2)
        relay_box.addWidget(Field("Função", self.r_fc), 2, 0)
        relay_box.addWidget(Field("Endereço", self.r_addr), 2, 1)
        relay_box.addWidget(Field("Valor que LIGA", self.r_on, "Coil: 1 = ON. Relé invertido (NF)? Troque os valores."), 3, 0)
        relay_box.addWidget(Field("Valor que DESLIGA", self.r_off), 3, 1)
        relay_box.addWidget(self.r_unlock, 4, 0, 1, 2)
        relay_box.addWidget(Field("Endereço da trava", self.r_unlock_addr, "Ex.: 0"), 5, 0)
        relay_box.addWidget(Field("Valor que destrava", self.r_unlock_val,
                                  "Ex.: 1. Módulos com trava de escrita ignoram o comando sem isso."), 5, 1)
        relay_box.addWidget(self.verify, 6, 0)
        relay_box.addWidget(Field("Esperar antes de confirmar", self.verify_ms), 6, 1)
        relay_box.addWidget(self.confirmed, 7, 0, 1, 2)
        lay.addLayout(relay_box)
        self.error = label("", "Error", wrap=True)
        lay.addWidget(self.error)
        foot = QHBoxLayout()
        foot.addStretch(1)
        foot.addWidget(button("Restaurar mapa inicial", None, self._restore_default, icon_name="refresh"))
        self.save_btn = button("Salvar perfil", "primary", self._save)
        foot.addWidget(self.save_btn)
        lay.addLayout(foot)

        from PySide6.QtWidgets import QScrollArea

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(frame)
        root.addWidget(scroll, 1)

    def refresh(self) -> None:
        cur = self.current_id
        self.list.blockSignals(True)
        self.list.clear()
        for pid, p in self.ctx.topo.profiles:
            used = sum(1 for m in self.ctx.topo.masters if m.profile_id == pid)
            it = QListWidgetItem(f"{p.name}\n{used} master(s) · {'conferido' if p.confirmed else 'não conferido'}")
            it.setData(Qt.ItemDataRole.UserRole, pid)
            self.list.addItem(it)
            if pid == cur:
                self.list.setCurrentItem(it)
        self.list.blockSignals(False)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)
        else:
            self._load_selected()

    def _load_selected(self, *_):
        it = self.list.currentItem()
        if it is None:
            return
        pid = it.data(Qt.ItemDataRole.UserRole)
        p = self.ctx.topo.profile(pid)
        if p is None:
            return
        self.current_id = pid
        self._load(p)

    def _load(self, p: Profile) -> None:
        self.name.setText(p.name)
        self.addressing.setCurrentIndex(max(0, self.addressing.findData(p.addressing)))
        self.unit_offset.setValue(p.unit_offset)
        self.fixed_unit.setValue(p.fixed_unit)
        self.stride.setValue(p.block_stride)
        self.addr_base.setCurrentIndex(max(0, self.addr_base.findData(p.address_base)))
        for key, w in self.rows.items():
            pt = p.points.get(key) or Point(enabled=False, fc=1 if key == "relay_state" else 3,
                                            type="bool" if key == "relay_state" else "uint16")
            w["enabled"].setChecked(pt.enabled and key in p.points)
            w["fc"].setCurrentIndex(max(0, w["fc"].findData(pt.fc)))
            w["address"].setValue(pt.address)
            w["type"].setCurrentIndex(max(0, w["type"].findData(pt.type)))
            w["word_order"].setCurrentIndex(max(0, w["word_order"].findData(pt.word_order)))
            w["scale"].setValue(pt.scale)
            w["bit"].setValue(pt.bit)
        self.r_enabled.setChecked(p.relay.enabled)
        self.r_fc.setCurrentIndex(max(0, self.r_fc.findData(p.relay.fc)))
        self.r_addr.setValue(p.relay.address)
        self.r_on.setValue(p.relay.on_value)
        self.r_off.setValue(p.relay.off_value)
        self.r_unlock.setChecked(p.relay.unlock_enabled)
        self.r_unlock_addr.setValue(p.relay.unlock_address)
        self.r_unlock_val.setValue(p.relay.unlock_value)
        self.r_unlock_addr.setEnabled(p.relay.unlock_enabled)
        self.r_unlock_val.setEnabled(p.relay.unlock_enabled)
        self.verify.setChecked(p.verify_after_write)
        self.verify_ms.setValue(p.verify_delay_ms)
        self.confirmed.setChecked(p.confirmed)
        self.unconfirmed.setVisible(not p.confirmed)
        self.derive.setChecked(p.power_from_current)
        self.d_volts.setValue(int(round(p.nominal_voltage_v)))
        self.d_pf.setValue(p.nominal_pf)
        self.d_three.setChecked(p.three_phase)
        self.d_volts.setEnabled(p.power_from_current)
        self.d_pf.setEnabled(p.power_from_current)
        self.d_three.setEnabled(p.power_from_current)
        self._notes = p.notes
        self.error.setText("")
        self.del_btn.setEnabled(len(self.ctx.topo.profiles) > 1)
        self._addr_mode()

    def _addr_mode(self) -> None:
        block = self.addressing.currentData() == "block"
        self.f_offset.setVisible(not block)
        self.f_fixed.setVisible(block)
        self.f_stride.setVisible(block)

    def _collect(self) -> Profile:
        points = {}
        for key, w in self.rows.items():
            points[key] = Point(fc=w["fc"].currentData(), address=w["address"].value(), type=w["type"].currentData(),
                                scale=w["scale"].value(), word_order=w["word_order"].currentData(),
                                bit=w["bit"].value(), enabled=w["enabled"].isChecked())
        return Profile(
            name=self.name.text().strip(), addressing=self.addressing.currentData(),
            unit_offset=self.unit_offset.value(), fixed_unit=self.fixed_unit.value(), block_stride=self.stride.value(),
            points=points,
            relay=RelayWrite(fc=self.r_fc.currentData(), address=self.r_addr.value(), on_value=self.r_on.value(),
                             off_value=self.r_off.value(), enabled=self.r_enabled.isChecked(),
                             unlock_enabled=self.r_unlock.isChecked(), unlock_address=self.r_unlock_addr.value(),
                             unlock_value=self.r_unlock_val.value()),
            verify_after_write=self.verify.isChecked(), verify_delay_ms=self.verify_ms.value(),
            confirmed=self.confirmed.isChecked(), notes=getattr(self, "_notes", ""),
            power_from_current=self.derive.isChecked(), nominal_voltage_v=float(self.d_volts.value()),
            nominal_pf=float(self.d_pf.value()), three_phase=self.d_three.isChecked(),
            address_base=int(self.addr_base.currentData() or 0))

    def _save(self) -> None:
        p = self._collect()
        errors = p.validate()
        if errors:
            self.error.setText("\n".join(f"• {e}" for e in errors))
            return
        used = sum(1 for m in self.ctx.topo.masters if m.profile_id == self.current_id)
        if used and not confirm(self, "Salvar perfil", f"Este perfil é usado por {used} master(s). A coleta passa a "
                                                       "usar o novo mapa em poucos segundos. Continuar?", "Salvar"):
            return
        self.save_btn.setEnabled(False)

        def done(pid):
            self.save_btn.setEnabled(True)
            self.current_id = pid
            self.ctx.notify.emit("Perfil salvo.", "success")
            self.ctx.reload_topology()

        def fail(exc):
            self.save_btn.setEnabled(True)
            self.error.setText(error_text(exc))

        run_bg(self.ctx.repo.save_profile, self.current_id, p, on_ok=done, on_err=fail)

    def _assign_masters(self) -> None:
        if self.current_id is None:
            return
        dlg = AssignProfileDialog(self, self.ctx, self.current_id)
        if dlg.exec():
            self.ctx.reload_topology()

    def _duplicate(self) -> None:
        p = self._collect()
        names = {pp.name for _, pp in self.ctx.topo.profiles}
        base = p.name or "Perfil"
        n = 2
        while f"{base} (cópia {n})" in names:
            n += 1
        p.name = f"{base} (cópia {n})"
        p.confirmed = False
        run_bg(self.ctx.repo.save_profile, None, p,
               on_ok=lambda pid: (setattr(self, "current_id", pid), self.ctx.reload_topology()),
               on_err=lambda e: self.error.setText(error_text(e)))

    def _delete(self) -> None:
        if self.current_id is None:
            return
        if not confirm(self, "Excluir perfil", "Excluir este perfil?", "Excluir", True):
            return
        run_bg(self.ctx.repo.delete_profile, self.current_id,
               on_ok=lambda _: (setattr(self, "current_id", None), self.ctx.reload_topology()),
               on_err=lambda e: info(self, "Não foi possível excluir", error_text(e), True))

    def _restore_default(self) -> None:
        d = default_wyes_profile()
        d.name = self.name.text().strip() or d.name
        self._load(d)


class AssignProfileDialog(QDialog):
    """Marca de uma vez quais masters usam um perfil (as linhas de módulo único usam o mesmo mapa)."""

    def __init__(self, parent, ctx: AppContext, profile_id: int):
        super().__init__(parent)
        self.ctx = ctx
        self.profile_id = profile_id
        prof = ctx.topo.profile(profile_id)
        names = {pid: p.name for pid, p in ctx.topo.profiles}
        self.setWindowTitle("Usar o perfil em vários masters")
        self.setMinimumSize(560, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(label(f"Quais masters usam \"{prof.name if prof else '?'}\"?", "SectionTitle"))
        lay.addWidget(label("Marque os masters do mesmo tipo de módulo. Desmarcar um master que usa este perfil o "
                            "passa para o mapa inicial. A coleta muda em poucos segundos.", "Help", wrap=True))
        self.list = QListWidget()
        for m in ctx.topo.masters:
            it = QListWidgetItem(f"{m.name}  ({m.host}:{m.port})  —  hoje: {names.get(m.profile_id, '?')}")
            it.setData(Qt.ItemDataRole.UserRole, m.id)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if m.profile_id == profile_id else Qt.CheckState.Unchecked)
            self.list.addItem(it)
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addWidget(button("Marcar todos", None, lambda: self._mark(True)))
        row.addWidget(button("Desmarcar todos", None, lambda: self._mark(False)))
        row.addStretch(1)
        lay.addLayout(row)
        self.error = label("", "Error", wrap=True)
        lay.addWidget(self.error)
        foot = QHBoxLayout()
        foot.addStretch(1)
        foot.addWidget(button("Cancelar", None, self.reject))
        self.ok_btn = button("Salvar", "primary", self._save)
        foot.addWidget(self.ok_btn)
        lay.addLayout(foot)

    def _mark(self, on: bool) -> None:
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def _save(self) -> None:
        from copy import deepcopy as _dc

        default_id = next((pid for pid, p in self.ctx.topo.profiles if pid != self.profile_id), None)
        changes = []
        for i in range(self.list.count()):
            it = self.list.item(i)
            m = self.ctx.topo.master(it.data(Qt.ItemDataRole.UserRole))
            want = it.checkState() == Qt.CheckState.Checked
            if m is None:
                continue
            if want and m.profile_id != self.profile_id:
                mm = _dc(m)
                mm.profile_id = self.profile_id
                changes.append(mm)
            elif not want and m.profile_id == self.profile_id:
                if default_id is None:
                    self.error.setText(f"\"{m.name}\" precisa de outro perfil: crie (Duplicar) antes de desmarcar.")
                    return
                mm = _dc(m)
                mm.profile_id = default_id
                changes.append(mm)
        if not changes:
            self.accept()
            return
        self.ok_btn.setEnabled(False)

        def work():
            for mm in changes:
                self.ctx.repo.save_master(mm)
            return len(changes)

        def done(n):
            self.ctx.notify.emit(f"{n} master(s) atualizado(s).", "success")
            self.accept()

        def fail(exc):
            self.ok_btn.setEnabled(True)
            self.error.setText(error_text(exc))

        run_bg(work, on_ok=done, on_err=fail)
