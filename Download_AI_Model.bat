@echo off
cd /d "%~dp0"
echo [1/2] Downloading basic model YOLOv8n ...
py download_ai_model.py
echo.
echo [2/2] Checking advanced models (YOLO11 / pose) ...
py download_models.py
echo.
pause
