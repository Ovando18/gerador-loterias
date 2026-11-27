@echo off
chcp 65001 >nul
title Gerando executavel - Gerador de Jogos Loterias
python --version >nul 2>nul
if errorlevel 1 (
  echo Python nao encontrado. Instale em python.org e marque "Add Python to PATH".
  pause
  exit /b 1
)
echo Instalando PyInstaller...
python -m pip install --upgrade pip pyinstaller
echo Gerando o executavel...
python -m PyInstaller --noconfirm --clean --onefile --windowed --name GeradorLoterias gerador_loterias.py
echo.
echo Pronto! O executavel esta em: dist\GeradorLoterias.exe
pause
