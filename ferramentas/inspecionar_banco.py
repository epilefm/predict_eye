"""Mostra o que existe no SQL Server (somente leitura) e salva um relatório.

Use no PC da fábrica para descobrir onde está o banco do sistema antigo:

    python ferramentas\\inspecionar_banco.py
        → lista as instâncias de SQL Server encontradas neste PC e na rede

    python ferramentas\\inspecionar_banco.py --servidor "PCSERVIDOR\\SQLEXPRESS"
        → lista os bancos dessa instância

    python ferramentas\\inspecionar_banco.py --servidor "PCSERVIDOR\\SQLEXPRESS" --banco NomeDoBanco
        → salva relatorio_banco_NomeDoBanco.txt com todas as tabelas, colunas e nº de linhas

Autenticação: por padrão usa o usuário do Windows. Para usuário do SQL: --usuario sa --senha ...
Nada é alterado no banco: só consulta a estrutura.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from predicteye.config import DbConfig  # noqa: E402
from predicteye.db import mssql_tools  # noqa: E402
from predicteye.db.database import explain_db_error, installed_sql_drivers  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspeciona o SQL Server (somente leitura)")
    ap.add_argument("--servidor")
    ap.add_argument("--banco")
    ap.add_argument("--usuario")
    ap.add_argument("--senha", default="")
    args = ap.parse_args()

    drivers = installed_sql_drivers()
    print("Drivers ODBC do SQL Server instalados:", ", ".join(drivers) or "NENHUM (instale o ODBC Driver 18)")
    if not args.servidor:
        print("\nProcurando instâncias de SQL Server…")
        found = mssql_tools.find_local_instances()
        if not found:
            print("Nenhuma encontrada neste PC. Se o banco está em outro computador, informe --servidor.")
        for inst in found:
            print(f"  {inst.server:<35} {inst.source}  {inst.details}")
        return 0

    cfg = DbConfig(backend="mssql", server=args.servidor, database=args.banco or "master",
                   auth="sql" if args.usuario else "windows", username=args.usuario or "")
    if args.usuario:
        cfg.set_password(args.senha)
    try:
        if not args.banco:
            names = mssql_tools.list_databases(cfg)
            print(f"\nBancos em {args.servidor}:")
            for n in names:
                print("  ", n)
            print("\nRode de novo com --banco NOME para ver as tabelas de um deles.")
            return 0
        tables = mssql_tools.inspect_tables(cfg, args.banco)
    except Exception as exc:
        print("Erro:", explain_db_error(exc))
        return 1
    report = mssql_tools.tables_report(tables, args.banco)
    out = f"relatorio_banco_{args.banco}.txt"
    with open(out, "w", encoding="utf-8") as f:
        f.write(report)
    print(report[:3000])
    print(f"\nRelatório completo salvo em {os.path.abspath(out)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
