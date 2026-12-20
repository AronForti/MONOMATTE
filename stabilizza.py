"""Stabilizza nel tempo un matte già esportato, senza rifare lo scontorno (bordi dei capelli che tremano).

Il matte viene filtrato con i frame vicini riallineati dal flusso ottico della sorgente; il file originale
non viene toccato e accanto nasce <nome>_stab.mov (+ anteprima).

Esempi:
  .venv\\Scripts\\python.exe stabilizza.py output\\scena01_matte_MAE.mov "D:\\riprese\\scena01.mov"
  .venv\\Scripts\\python.exe stabilizza.py matte.mov sorgente.mov --raggio 3 --uscita D:\\matte
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Iterator

import cv2
import numpy as np

from monomatte.config import CFG
from monomatte.pipeline import MatteSink, unique_path
from monomatte.stabilize import TemporalStabilizer
from monomatte.video_io import (FFMPEG, FFPROBE, VideoError, build_proxy, count_frames, encode_preview,
                                 encode_prores_matte, probe)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def color_range(path: Path) -> str:
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_range",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return (r.stdout or "").strip().split(",")[0] or "unknown"


def matte_frames(path: Path, w: int, h: int, full_range: bool) -> Iterator[np.ndarray]:
    """Luma del matte come alpha uint16 (0..65535), frame per frame. Lettura diretta del piano Y a 10 bit:
    per i matte di MONOMATTE (range video 64..940) il giro lettura -> scrittura è esatto."""
    codes = np.arange(1024, dtype=np.float64)
    a = codes / 1023.0 if full_range else (codes - 64.0) / 876.0
    lut = np.round(np.clip(a, 0.0, 1.0) * 65535.0).astype(np.uint16)
    ysz, csz = w * h * 2, ((w + 1) // 2) * h * 2 * 2
    proc = subprocess.Popen([FFMPEG, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:v:0", "-an",
                             "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv422p10le", "pipe:1"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=ysz + csz)
    err: list[bytes] = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t.start()
    try:
        while True:
            buf = bytearray(ysz + csz)
            view, got = memoryview(buf), 0
            while got < len(buf):
                k = proc.stdout.readinto(view[got:])
                if not k:
                    break
                got += k
            if got < len(buf):
                break
            y = np.frombuffer(buf, "<u2", count=w * h).reshape(h, w)
            yield lut[np.minimum(y, 1023)]
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        t.join(timeout=5)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Stabilizza nel tempo un matte già esportato (bordi che tremano)")
    ap.add_argument("matte", help="matte esportato da MONOMATTE (o altro matte bianco = soggetto)")
    ap.add_argument("sorgente", help="il video originale da cui è nato il matte (serve per il flusso ottico)")
    ap.add_argument("--raggio", type=int, default=2,
                    help="frame vicini per lato da usare (1 leggero, 2 consigliato, 3 forte; 0 = copia identica)")
    ap.add_argument("--uscita", default=None, help="cartella di uscita (default: quella del matte)")
    a = ap.parse_args(argv)

    t0 = time.time()
    matte, src = Path(a.matte), Path(a.sorgente)
    work = Path(CFG["work_dir"]) / f"stab_{time.strftime('%Y%m%d_%H%M%S')}"
    proxy = sink = None
    try:
        mi, si = probe(matte), probe(src)
        if (mi.width, mi.height) != (si.width, si.height):
            raise VideoError(f"Il matte è {mi.width}x{mi.height}, la sorgente {si.width}x{si.height}: "
                             "devono avere le stesse dimensioni.")
        n_matte = count_frames(matte)
        rng = color_range(matte)
        print(f"[matte]     {matte}\n            {mi.describe(n_matte)} · range {rng}")
        print(f"[sorgente]  {src}")
        work.mkdir(parents=True, exist_ok=True)
        proxy = build_proxy(si, int(CFG["proxy_max_side"]), work / "proxy.raw")
        n = min(n_matte, proxy.count)
        if n_matte != proxy.count:
            print(f"[attenzione] il matte ha {n_matte} frame e la sorgente {proxy.count}: uso i primi {n}")
        out_dir = Path(a.uscita) if a.uscita else matte.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        out = unique_path(out_dir / f"{matte.stem}_stab.mov")

        t1 = time.time()
        stab = TemporalStabilizer(n, (mi.height, mi.width), (proxy.height, proxy.width), a.raggio)
        sink = MatteSink(work, proxy, tag="_stab")
        grays = (cv2.cvtColor(np.asarray(proxy.frames[i]), cv2.COLOR_RGB2GRAY) for i in range(n))
        alphas = matte_frames(matte, mi.width, mi.height, rng == "pc")
        done = 0
        for t, alpha in stab.run(alphas, grays):
            sink.put(t, alpha)
            done += 1
            if t % 24 == 0 or t == n - 1:
                print(f"  stabilizzo {t + 1}/{n}", flush=True)
        sink.close()
        if done != n:
            raise VideoError(f"Stabilizzati {done} frame su {n}")
        t_stab = time.time() - t1
        encode_prores_matte(sink.alpha_dir, n, mi, out)
        preview = out.with_name(out.stem + "_preview.mp4")
        encode_preview(sink.prev_dir, n, mi.fps_str, preview)
        got = count_frames(out)
        if got != n:
            raise VideoError(f"{out.name} ha {got} frame invece di {n}")
        print(f"[ok] {out}\n     anteprima: {preview}\n     {n} frame, filtro {t_stab:.1f} s "
              f"({n / max(t_stab, 1e-6):.1f} fps), totale {time.time() - t0:.1f} s")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"[ERRORE] {type(e).__name__}: {e}")
        return 1
    finally:
        if sink is not None:
            try:
                sink.close()
            except Exception:  # noqa: BLE001
                pass
        if proxy is not None:
            proxy.release()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
