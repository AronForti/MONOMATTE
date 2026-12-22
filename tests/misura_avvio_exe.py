"""Tempo dal lancio di MONOMATTE.exe (copia di sviluppo) alla comparsa della finestra, poi la chiude (WM_CLOSE).

Con --subito la chiude appena compare, altrimenti dopo 12 s. Porta 7893.
Uso: .venv\\Scripts\\python.exe tests\\misura_avvio_exe.py [--subito]
"""
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
u32 = ctypes.windll.user32


def window_of(root_pid: int):
    try:
        pids = {p.pid for p in psutil.Process(root_pid).children(recursive=True)}
    except psutil.Error:
        return None
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        buf = ctypes.create_unicode_buffer(64)
        u32.GetWindowTextW(hwnd, buf, 64)
        if pid.value in pids and u32.IsWindowVisible(hwnd) and buf.value == "MONOMATTE":
            found.append(hwnd)
        return True
    u32.EnumWindows(cb, 0)
    return found[0] if found else None


env = dict(os.environ, MONOMATTE_PORT="7893", MONOMATTE_UPDATE_CHECK="0", MONOMATTE_NO_MODEL_CLEANUP="1")
t0 = time.perf_counter()
p = subprocess.Popen([str(ROOT / "MONOMATTE.exe")], cwd=str(ROOT), env=env)
hwnd = None
while not hwnd and time.perf_counter() - t0 < 60 and p.poll() is None:
    hwnd = window_of(p.pid)
    time.sleep(0.03)
print(f"finestra dopo {time.perf_counter() - t0:.2f} s" if hwnd else "finestra non trovata", flush=True)
if hwnd:
    if "--subito" not in sys.argv:
        time.sleep(12)
    u32.PostMessageW(hwnd, 0x0010, 0, 0)
try:
    print("codice di uscita", p.wait(30))
except subprocess.TimeoutExpired:
    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
    print("KO: non si è chiuso")
sys.exit(0 if hwnd and p.returncode == 0 else 1)
