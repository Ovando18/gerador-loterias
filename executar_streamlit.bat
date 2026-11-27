@echo off
chcp 65001 >nul
title Gerador de Jogos Loterias (Streamlit)
python --version >nul 2>nul
if errorlevel 1 (
  echo Python nao encontrado. Instale em python.org e marque "Add Python to PATH".
  pause
  exit /b 1
)
python -m pip install -r requirements.txt
python -m streamlit run app_streamlit.py
pause
