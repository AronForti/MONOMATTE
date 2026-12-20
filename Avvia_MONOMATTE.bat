@echo off
setlocal
cd /d "%~dp0"
title MONOMATTE

rem Python dell'ambiente di MONOMATTE (MONOMATTE_PYTHON permette di usarne un altro, es. nei collaudi)
set "MM_PY=%~dp0.venv\Scripts\python.exe"
rem install.ps1 scrive .monomatte-ok solo a installazione completata: se manca, l'installazione riparte
set "MM_OK=%~dp0.venv\.monomatte-ok"
if defined MONOMATTE_PYTHON set "MM_PY=%MONOMATTE_PYTHON%"
if defined MONOMATTE_PYTHON set "MM_OK=%MONOMATTE_PYTHON%"

if not exist "%MM_OK%" (
    echo Prima esecuzione: installo l'ambiente Python e PyTorch...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
    if errorlevel 1 (
        echo.
        echo Installazione non riuscita: controlla la connessione e rilancia Avvia_MONOMATTE.bat.
        pause
        exit /b 1
    )
)

echo Avvio MONOMATTE (finestra desktop)...
echo Chiudi la finestra di MONOMATTE per terminare (oppure CTRL+C qui).
echo.
set PYTHONUTF8=1
"%MM_PY%" app.py %*
if errorlevel 1 (
    echo.
    echo MONOMATTE si e' chiuso con un errore. Controlla monomatte.log.
    pause
)
