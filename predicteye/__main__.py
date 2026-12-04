"""Ponto de entrada (o mesmo para o código-fonte e para o PredictEye.exe).

    PredictEye.exe              → abre o app (coleta + telas)
    PredictEye.exe --bandeja    → abre direto na bandeja (usado ao entrar no Windows)
    PredictEye.exe --demo       → demonstração com simuladores (não toca em nada real)
    PredictEye.exe --servico    → só a coleta, sem janela (tarefa do Windows no PC servidor)
    PredictEye.exe --verificar  → confere a instalação e grava logs/verificacao.txt
    PredictEye.exe --versao     → mostra a versão
    PredictEye.exe --escutar …  → escuta o sistema antigo (aberto pelo app, como administrador)

No código-fonte: python -m predicteye [opção]
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--versao" in argv or "--version" in argv:
        from . import APP_NAME, __version__
        from .winutil import attach_parent_console

        attach_parent_console()
        if sys.stdout is not None:
            print(f"{APP_NAME} {__version__}")
        return 0
    if "--verificar" in argv:
        from .selfcheck import run_selfcheck

        return run_selfcheck()
    if "--escutar" in argv:
        # aprender com o sistema antigo: escuta passiva (processo de administrador)
        from .device.learn import capture_cli

        idx = argv.index("--escutar")
        return capture_cli(argv[idx + 1:idx + 5])
    if "--tarefa" in argv:
        from .autostart import run_task_helper

        idx = argv.index("--tarefa")
        return run_task_helper(argv[idx + 1]) if idx + 1 < len(argv) else 3
    if "--servico" in argv or "--service" in argv:
        from .service import run_service

        return run_service()
    from .ui.app import run_gui

    return run_gui(demo="--demo" in argv, tray="--bandeja" in argv)


if __name__ == "__main__":
    sys.exit(main())
