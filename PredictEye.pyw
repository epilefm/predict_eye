r"""Abre o Predict Eye. É também o ponto de entrada do PredictEye.exe (PyInstaller).

Pelo código-fonte: dois cliques neste arquivo, ou  .venv\Scripts\pythonw.exe PredictEye.pyw [--demo]
"""

import sys

from predicteye.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
