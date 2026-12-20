"""MONOMATTE da riga di comando (anche per lotti di file).

Esempi:
  .venv\\Scripts\\python.exe cli.py "D:\\riprese\\scena01.mov"
  .venv\\Scripts\\python.exe cli.py clip1.mov clip2.mov --engine matanyone2 --work 720
  .venv\\Scripts\\python.exe cli.py clip.mov --ref 120 --prompt "person" --out D:\\matte
  .venv\\Scripts\\python.exe cli.py clip.mov --mask maschera_f0.png      (maschera tua sul frame --ref)
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

import numpy as np

if hasattr(sys.stdout, "reconfigure"):          # console Windows cp1252: niente crash su "→" nei log
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from monomatte.config import CFG
from monomatte.engines import ENGINES, RefineParams
from monomatte.pipeline import JobSettings, run_job
from monomatte.segment import MaskEditor, SHARED_SEG, gap_to_proxy, upscale_mask
from monomatte.video_io import build_proxy, probe, read_image_any


def parse_work(v: str):
    v = v.lower().rstrip("p")
    return None if v in ("native", "nativa", "0") else int(v)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Scontorno video di attori -> matte ProRes 422 HQ (bianco = attore)")
    ap.add_argument("videos", nargs="+")
    ap.add_argument("--engine", default="matanyone_e", choices=list(ENGINES))
    ap.add_argument("--prompt", default="person", help="testo per SAM 3 (default: person)")
    ap.add_argument("--threshold", type=float, default=0.5, help="soglia di rilevamento SAM 3")
    ap.add_argument("--ref", type=int, default=0, help="frame di riferimento per la maschera")
    ap.add_argument("--mask", help="maschera PNG del frame di riferimento (salta SAM 3)")
    ap.add_argument("--sam-video", default=None,
                    help="video Roto SAM (_sam.mov) da raffinare con --engine vitmatte/sdmatte (default: <nome>_sam.mov accanto al video)")
    ap.add_argument("--keyframe", action="append", default=[],
                    help="keyframe aggiuntivo FRAME:MASCHERA.png (ripetibile; per sam3 / sam3_vitmatte / sam3_sdmatte)")
    ap.add_argument("--work", default=None, help="risoluzione di lavoro: native | 1440 | 1080 | 720 (default per motore)")
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--erode", type=int, default=10)
    ap.add_argument("--dilate", type=int, default=10)
    ap.add_argument("--trimap-adaptive", type=float, default=0.0,
                    help="ViTMatte/SDMatte: banda trimap extra in %% del lato maggiore dell'oggetto (default 0)")
    ap.add_argument("--trimap-min-band", type=int, default=2,
                    help="ViTMatte/SDMatte: banda incerta minima in px (default 2)")
    ap.add_argument("--trimap-core-max", type=int, default=45,
                    help="ViTMatte/SDMatte: nucleo certo max in %% dello spessore dell'oggetto (default 45)")
    ap.add_argument("--no-trimap-clamp", action="store_true",
                    help="ViTMatte/SDMatte: non forzare alpha 1/0 fuori dalla banda incerta del trimap")
    ap.add_argument("--transparent", action="store_true",
                    help="SDMatte: oggetto trasparente (vetro, lenti, veli)")
    ap.add_argument("--stabilize", type=int, default=2,
                    help="filtro anti-flicker nel tempo: raggio in frame (0 = spento, 2 = consigliato)")
    ap.add_argument("--export-unfiltered", action="store_true",
                    help="con --stabilize > 0 esporta anche la copia _senza_filtro.mov")
    ap.add_argument("--no-unfiltered", action="store_true",
                    help="(compatibilità) non esporta la copia _senza_filtro.mov")
    ap.add_argument("--close-gaps", type=int, default=0,
                    help="chiudi fessure strette nella maschera iniziale in px a piena risoluzione (0 = spento)")
    ap.add_argument("--keep-png", action="store_true", help="conserva anche la sequenza PNG 16 bit")
    ap.add_argument("--out", default=None, help="cartella di uscita (default: accanto al video originale)")
    a = ap.parse_args(argv)

    eng = ENGINES[a.engine]
    ok, why = eng.available()
    if not ok:
        print(f"ERRORE: {why}")
        return 2
    work_short = parse_work(a.work) if a.work else eng.default_work
    seg = SHARED_SEG if (eng.needs_mask and not a.mask) else None
    failures = 0
    for vpath in a.videos:
        t0 = time.time()
        proxy = None
        try:
            info = probe(vpath)
            h = hashlib.sha1(f"{Path(vpath).resolve()}|{Path(vpath).stat().st_mtime}".encode()).hexdigest()[:12]
            proxy = build_proxy(info, CFG["proxy_max_side"], Path(CFG["work_dir"]) / "proxies" / f"{h}.raw")
            print(f"[video] {vpath}\n        {info.describe(proxy.count)}")
            mask_full = None
            extra_kfs: dict[int, np.ndarray] = {}
            sam_vid_path = None
            if getattr(eng, "needs_sam_video", False):
                ref = 0
                cand = Path(a.sam_video) if a.sam_video else Path(vpath).with_name(f"{Path(vpath).stem}_sam.mov")
                if not cand.is_file():
                    raise RuntimeError(f"Roto SAM non trovata: {cand} (usa --sam-video o lancia prima --engine sam3)")
                sam_vid_path = cand
            elif eng.needs_mask:
                ref = min(max(0, a.ref), proxy.count - 1)
                if a.mask:
                    m = read_image_any(Path(a.mask))
                    m = m if m.ndim == 2 else m[..., :3].max(axis=2)
                    mask_full = upscale_mask(m > (m.max() / 2), info.width, info.height)
                else:
                    rgb = np.array(proxy.frames[ref])
                    inst = seg.detect(("cli", vpath, ref), rgb, a.prompt, a.threshold)
                    print(f"[sam3] '{a.prompt}' sul frame {ref}: {len(inst)} istanze, score "
                          f"{[round(i.score, 3) for i in inst]}")
                    if not inst:
                        raise RuntimeError("SAM 3 non ha trovato persone: prova --threshold 0.3 o --mask")
                    gap = gap_to_proxy(a.close_gaps, (info.height, info.width), (proxy.height, proxy.width)) if a.close_gaps else 0
                    ed = MaskEditor((proxy.height, proxy.width), gap=gap)
                    ed.set_instances(inst)
                    mask_full = upscale_mask(ed.final_mask(), info.width, info.height)
                    if a.engine not in ("sam3", "sam3_vitmatte", "sam3_sdmatte"):
                        seg.offload()
                if a.keyframe:
                    extra_kfs[ref] = mask_full
                    for spec in a.keyframe:
                        if ":" not in spec:
                            raise RuntimeError(f"--keyframe non valido (usa FRAME:PERCORSO.png): {spec}")
                        f_str, p_str = spec.split(":", 1)
                        kf_idx = min(max(0, int(f_str)), proxy.count - 1)
                        km = read_image_any(Path(p_str))
                        km = km if km.ndim == 2 else km[..., :3].max(axis=2)
                        extra_kfs[kf_idx] = upscale_mask(km > (km.max() / 2), info.width, info.height)
            else:
                ref = 0
            st = JobSettings(engine=a.engine, ref=ref, work_short=work_short, warmup=a.warmup, erode=a.erode,
                             dilate=a.dilate, keep_png=a.keep_png, stabilize=a.stabilize,
                             export_unfiltered=bool(a.export_unfiltered and not a.no_unfiltered),
                             refine_params=RefineParams(adaptive_pct=a.trimap_adaptive, min_band=a.trimap_min_band,
                                                        core_max_pct=a.trimap_core_max,
                                                        clamp=not a.no_trimap_clamp, transparent=a.transparent))
            last = [0.0]

            def prog(f, d):
                if f - last[0] >= 0.1 or f >= 1.0:
                    last[0] = f
                    print(f"  {100 * f:5.1f}%  {d}", flush=True)

            out_target = Path(a.out) if a.out else None
            aux_target = None if out_target else Path(CFG["output_dir"])
            res = run_job(info, proxy, mask_full, st, out_target, progress=prog, aux_dir=aux_target,
                          extra_keyframes=extra_kfs or None, sam_video=sam_vid_path)
            extra = f"\n     senza filtro: {res['unfiltered']}" if res.get("unfiltered") else ""
            print(f"[ok] {res['output']}  ({res['frames']} frame, {res['seconds']:.1f} s, modello "
                  f"{res['model_fps']:.1f} fps)\n     anteprima: {res['preview']}{extra}")
        except Exception as e:  # noqa: BLE001 - in lotto si continua con il file successivo
            failures += 1
            print(f"[ERRORE] {vpath}: {type(e).__name__}: {e}")
        finally:
            if proxy is not None:                      # il proxy può pesare GB: via anche in caso di errore
                proxy.release()
                Path(proxy.path).unlink(missing_ok=True)
        print(f"        tempo totale {time.time() - t0:.1f} s")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
