@echo off
rem Abre pelo codigo-fonte (desenvolvimento). Nos PCs da fabrica use o instalador.
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0PredictEye.pyw" --demo
