"""Conexão com o banco e inspeção das tabelas que já existem no SQL Server."""

from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QRadioButton,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import DbConfig
from ..db import mssql_tools
from ..db.database import create_database_if_missing, installed_sql_drivers, test_connection
from .tasks import error_text, run_bg
from .widgets import Banner, Field, button, label, section


class DbDialog(QDialog):
    def __init__(self, parent, cfg: DbConfig, first_run: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Banco de dados")
        self.setMinimumWidth(640)
        self.cfg = deepcopy(cfg)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(label("Onde guardar os dados", "SectionTitle"))
        lay.addWidget(label(
            "Em produção use o SQL Server do PC servidor (o mesmo onde roda o sistema antigo). O Predict Eye cria "
            "tabelas próprias (prefixo pe_) num banco separado e nunca altera as tabelas do sistema antigo.",
            "Help", wrap=True))
        if first_run:
            lay.addWidget(Banner("Primeira execução: escolha o banco para começar. Dá para trocar depois em "
                                 "Configurações.", "info"))
        row = QHBoxLayout()
        self.r_mssql = QRadioButton("SQL Server (produção)")
        self.r_sqlite = QRadioButton("Arquivo local (testes, um computador só)")
        row.addWidget(self.r_mssql)
        row.addWidget(self.r_sqlite)
        row.addStretch(1)
        lay.addLayout(row)

        self.mssql_box = QWidget()
        g = QGridLayout(self.mssql_box)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(12)
        g.setVerticalSpacing(10)
        self.server = QComboBox()
        self.server.setEditable(True)
        self.server.setCurrentText(cfg.server)
        find = button("Localizar no PC/rede", None, self._find)
        srow = QHBoxLayout()
        srow.addWidget(self.server, 1)
        srow.addWidget(find)
        sw = QWidget()
        sw.setLayout(srow)
        srow.setContentsMargins(0, 0, 0, 0)
        g.addWidget(Field("Servidor", sw, "Formato NOMEDOPC\\INSTANCIA. Use 'Localizar' para listar os SQL Server "
                                          "instalados neste PC e na rede.", "SERVIDOR01\\SQLEXPRESS"), 0, 0, 1, 2)
        self.database = QComboBox()
        self.database.setEditable(True)
        self.database.setCurrentText(cfg.database)
        drow = QHBoxLayout()
        drow.setContentsMargins(0, 0, 0, 0)
        drow.addWidget(self.database, 1)
        drow.addWidget(button("Listar bancos", None, self._list_dbs))
        drow.addWidget(button("Criar banco", None, self._create_db))
        dw = QWidget()
        dw.setLayout(drow)
        g.addWidget(Field("Banco do Predict Eye", dw, "Recomendado: um banco só nosso, ex.: PredictEye."), 1, 0, 1, 2)
        arow = QHBoxLayout()
        self.r_win = QRadioButton("Usuário do Windows")
        self.r_sql = QRadioButton("Usuário e senha do SQL Server")
        arow.addWidget(self.r_win)
        arow.addWidget(self.r_sql)
        arow.addStretch(1)
        aw = QWidget()
        aw.setLayout(arow)
        arow.setContentsMargins(0, 0, 0, 0)
        g.addWidget(Field("Autenticação", aw), 2, 0, 1, 2)
        self.user = QLineEdit(cfg.username)
        self.password = QLineEdit(cfg.get_password())
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.f_user = Field("Usuário", self.user)
        self.f_pass = Field("Senha", self.password, "Guardada cifrada (DPAPI do Windows).")
        g.addWidget(self.f_user, 3, 0)
        g.addWidget(self.f_pass, 3, 1)
        self.driver = QComboBox()
        self.driver.addItem("Automático (o melhor instalado)", "")
        for d in installed_sql_drivers():
            self.driver.addItem(d, d)
        self.driver.setCurrentIndex(max(0, self.driver.findData(cfg.driver)))
        g.addWidget(Field("Driver ODBC", self.driver, "Se nenhum aparecer, instale o 'ODBC Driver 18 for SQL Server'."),
                    4, 0)
        self.timeout = QSpinBox()
        self.timeout.setRange(2, 60)
        self.timeout.setSuffix(" s")
        self.timeout.setValue(cfg.login_timeout_s)
        g.addWidget(Field("Tempo para conectar", self.timeout), 4, 1)
        self.encrypt = QCheckBox("Criptografar a conexão")
        self.encrypt.setChecked(cfg.encrypt)
        self.trust = QCheckBox("Confiar no certificado do servidor (necessário na maioria das redes internas)")
        self.trust.setChecked(cfg.trust_server_certificate)
        g.addWidget(self.encrypt, 5, 0, 1, 2)
        g.addWidget(self.trust, 6, 0, 1, 2)
        lay.addWidget(self.mssql_box)

        self.sqlite_box = QWidget()
        sl = QHBoxLayout(self.sqlite_box)
        sl.setContentsMargins(0, 0, 0, 0)
        self.sqlite_path = QLineEdit(cfg.sqlite_path)
        self.sqlite_path.setPlaceholderText(str(cfg.resolved_sqlite_path()))
        sl.addWidget(Field("Arquivo", self.sqlite_path, "Vazio = pasta 'dados' do app. Bom para testar; para "
                                                        "produção use o SQL Server."), 1)
        lay.addWidget(self.sqlite_box)

        self.result_label = label("", "Help", wrap=True)
        self.result_label.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self.result_label)
        foot = QHBoxLayout()
        self.test_btn = button("Testar conexão", None, self._test)
        foot.addWidget(self.test_btn)
        foot.addStretch(1)
        foot.addWidget(button("Cancelar", None, self.reject))
        self.ok_btn = button("Salvar e conectar", "primary", self._ok)
        foot.addWidget(self.ok_btn)
        lay.addLayout(foot)

        (self.r_mssql if cfg.backend == "mssql" else self.r_sqlite).setChecked(True)
        (self.r_win if cfg.auth == "windows" else self.r_sql).setChecked(True)
        for rb in (self.r_mssql, self.r_sqlite, self.r_win, self.r_sql):
            rb.toggled.connect(self._modes)
        self._modes()

    def _modes(self) -> None:
        mssql = self.r_mssql.isChecked()
        self.mssql_box.setVisible(mssql)
        self.sqlite_box.setVisible(not mssql)
        sql_auth = self.r_sql.isChecked()
        self.f_user.setVisible(sql_auth)
        self.f_pass.setVisible(sql_auth)
        self.adjustSize()

    def collect(self) -> DbConfig:
        c = self.cfg
        c.backend = "mssql" if self.r_mssql.isChecked() else "sqlite"
        c.server = self.server.currentText().strip()
        c.database = self.database.currentText().strip()
        c.auth = "sql" if self.r_sql.isChecked() else "windows"
        c.username = self.user.text().strip()
        c.set_password(self.password.text())
        c.driver = self.driver.currentData()
        c.login_timeout_s = self.timeout.value()
        c.encrypt = self.encrypt.isChecked()
        c.trust_server_certificate = self.trust.isChecked()
        c.sqlite_path = self.sqlite_path.text().strip()
        return c

    def _busy(self, on: bool, text: str = "") -> None:
        self.test_btn.setEnabled(not on)
        self.ok_btn.setEnabled(not on)
        if text:
            self.result_label.setText(text)

    def _test(self) -> None:
        cfg = self.collect()
        self._busy(True, "Testando conexão…")

        def done(res):
            ok, msg = res
            self._busy(False, ("✔ " if ok else "✖ ") + msg)

        run_bg(test_connection, cfg, on_ok=done, on_err=lambda e: self._busy(False, "✖ " + error_text(e)))

    def _find(self) -> None:
        self.result_label.setText("Procurando SQL Server neste PC (registro e serviços) e na rede (SQL Browser)…")

        def done(instances):
            cur = self.server.currentText()
            self.server.clear()
            for inst in instances:
                self.server.addItem(inst.server)
            self.server.setCurrentText(instances[0].server if instances and not cur else cur)
            if instances:
                self.result_label.setText("Encontrados:\n" + "\n".join(f"• {i.server} — {i.source}"
                                                                  + (f" ({i.details})" if i.details else "")
                                                                  for i in instances))
            else:
                self.result_label.setText("Nenhuma instância encontrada. Se o SQL Server está em outro PC, digite o nome "
                                    "dele. Se o serviço SQL Browser estiver parado, a busca na rede não funciona.")

        run_bg(mssql_tools.find_local_instances, on_ok=done, on_err=lambda e: self.result_label.setText(error_text(e)))

    def _list_dbs(self) -> None:
        cfg = self.collect()
        if cfg.backend != "mssql":
            return
        self.result_label.setText("Listando bancos…")

        def done(names):
            cur = self.database.currentText()
            self.database.clear()
            self.database.addItems(names)
            self.database.setCurrentText(cur)
            self.result_label.setText("Bancos existentes: " + (", ".join(names) if names else "nenhum além dos de sistema")
                                + "\nO banco do sistema antigo provavelmente é um destes. Use um banco próprio para o "
                                  "Predict Eye.")

        run_bg(mssql_tools.list_databases, cfg, on_ok=done, on_err=lambda e: self.result_label.setText("✖ " + error_text(e)))

    def _create_db(self) -> None:
        cfg = self.collect()
        self.result_label.setText(f"Criando o banco {cfg.database}…")
        run_bg(create_database_if_missing, cfg, on_ok=lambda msg: self.result_label.setText("✔ " + msg),
               on_err=lambda e: self.result_label.setText("✖ " + error_text(e)
                                                    + "\nSe faltar permissão, peça ao TI para criar o banco."))

    def _ok(self) -> None:
        cfg = self.collect()
        if cfg.backend == "mssql" and (not cfg.server or not cfg.database):
            self.result_label.setText("✖ Informe o servidor e o nome do banco.")
            return
        self._busy(True, "Conectando…")

        def done(res):
            ok, msg = res
            self._busy(False, ("✔ " if ok else "✖ ") + msg)
            if ok:
                self.accept()

        run_bg(test_connection, cfg, on_ok=done, on_err=lambda e: self._busy(False, "✖ " + error_text(e)))


class TablesDialog(QDialog):
    """Mostra (somente leitura) as tabelas de qualquer banco do SQL Server — útil para o sistema antigo."""

    def __init__(self, parent, cfg: DbConfig):
        super().__init__(parent)
        self.cfg = cfg
        self.setWindowTitle("Tabelas existentes no SQL Server")
        self.resize(820, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.addWidget(label("Tabelas existentes", "SectionTitle"))
        lay.addWidget(label("Consulta apenas a estrutura (nomes, colunas e quantidade de linhas). Nada é alterado. "
                            "Use para entender o banco do sistema antigo e, se quiser, salve o relatório.",
                            "Help", wrap=True))
        row = QHBoxLayout()
        self.db = QComboBox()
        self.db.setEditable(True)
        row.addWidget(Field("Banco", self.db), 1)
        row.addWidget(button("Listar bancos", None, self._list), 0, Qt.AlignmentFlag.AlignBottom)
        row.addWidget(button("Ver tabelas", "primary", self._inspect), 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(row)
        self.status = label("", "Help", wrap=True)
        lay.addWidget(self.status)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Tabela / coluna", "Tipo", "Linhas"])
        self.tree.setColumnWidth(0, 420)
        lay.addWidget(self.tree, 1)
        foot = QHBoxLayout()
        foot.addStretch(1)
        self.save_btn = button("Salvar relatório (.txt)", None, self._save)
        self.save_btn.setEnabled(False)
        foot.addWidget(self.save_btn)
        foot.addWidget(button("Fechar", None, self.accept))
        lay.addLayout(foot)
        self._tables = []
        self._list()

    def _list(self) -> None:
        self.status.setText("Listando bancos…")

        def done(names):
            self.db.clear()
            self.db.addItems(names)
            self.status.setText(f"{len(names)} banco(s) de usuário encontrados.")

        run_bg(mssql_tools.list_databases, self.cfg, on_ok=done,
               on_err=lambda e: self.status.setText("✖ " + error_text(e)))

    def _inspect(self) -> None:
        name = self.db.currentText().strip()
        if not name:
            return
        self.status.setText(f"Lendo a estrutura de {name}…")

        def done(tables):
            self._tables = tables
            self.tree.clear()
            for t in tables:
                top = QTreeWidgetItem([f"{t.schema}.{t.name}", "", f"{t.rows:,}".replace(",", ".")])
                for col, kind in t.columns:
                    top.addChild(QTreeWidgetItem([col, kind, ""]))
                self.tree.addTopLevelItem(top)
            self.status.setText(f"{len(tables)} tabela(s) em {name}.")
            self.save_btn.setEnabled(bool(tables))

        run_bg(mssql_tools.inspect_tables, self.cfg, name, on_ok=done,
               on_err=lambda e: self.status.setText("✖ " + error_text(e)))

    def _save(self) -> None:
        name = self.db.currentText().strip()
        path, _ = QFileDialog.getSaveFileName(self, "Salvar relatório", f"tabelas_{name}.txt", "Texto (*.txt)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(mssql_tools.tables_report(self._tables, name))
            self.status.setText(f"✔ Relatório salvo em {path}")
        except OSError as exc:
            self.status.setText(f"✖ {exc}")
