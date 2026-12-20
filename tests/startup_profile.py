"""Misura le fasi di avvio dell'app (import, CUDA, pulizia temp, costruzione UI, launch Gradio).
Uso: .venv\\Scripts\\python.exe tests\\startup_profile.py
"""
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
T0 = time.perf_counter()


def lap(name, t):
    print(f"{time.perf_counter() - t:7.2f} s  {name}", flush=True)
    return time.perf_counter()


t = time.perf_counter()
import app  # noqa: E402
t = lap("import app (torch, gradio, humanmatte)", t)
import torch  # noqa: E402
name = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "nessuna"
t = lap(f"init CUDA ({name})", t)
url = app.running_instance(7895)
t = lap(f"controllo istanza già aperta ({url})", t)
app.clean_work_dir()
t = lap("pulizia cartella temp", t)
demo = app.build_ui()
demo.queue(default_concurrency_limit=1)
t = lap("costruzione interfaccia", t)
demo.launch(server_name="127.0.0.1", server_port=7895, inbrowser=False, prevent_thread_lock=True,
            theme=app.gr.themes.Soft(primary_hue="orange", neutral_hue="slate"), css=app.CSS,
            allowed_paths=[app.CFG["output_dir"]], show_error=True, footer_links=[])
t = lap("demo.launch (server in ascolto)", t)
demo.close()
t = lap("chiusura", t)
print(f"{time.perf_counter() - T0:7.2f} s  TOTALE", flush=True)
