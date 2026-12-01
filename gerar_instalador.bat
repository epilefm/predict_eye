@echo off
rem Gera dist\PredictEye-Setup-<versao>.exe (instalador) e a versao portatil.
rem Precisa do ambiente de desenvolvimento: instalar.bat + requirements-build.txt + Inno Setup 6.
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pip install -q -r requirements-build.txt
".venv\Scripts\python.exe" ferramentas\gerar_instalador.py %*
pause
