@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Instalando o Predict Eye (precisa de Python 3.10 ou mais novo)...
where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")
%PY% -m venv .venv
if errorlevel 1 (
  echo Nao foi possivel criar o ambiente. O Python esta instalado e no PATH?
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
  echo Falha ao instalar as dependencias. Confira a internet/proxy.
  pause
  exit /b 1
)
echo.
echo Pronto. Use iniciar.bat para abrir o app ou demo.bat para a demonstracao.
pause
