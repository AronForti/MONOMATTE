"""Diagnostica dei click 'Togli zona' / 'Aggiungi zona' sul frame 0 del video di prova.

Per ogni click controlla: il punto cliccato esce (o entra) davvero, quanti pixel cambiano,
e quanti di questi sono LONTANI dal click (devono essere 0 o quasi: i click sono locali).
Salva gli overlay in tests/out/diag_remove/remove_tests.png.
Uso: .venv\\Scripts\\python.exe tests\\diag_remove.py
"""
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monomatte.segment import Instance, MaskEditor, Segmenter, render_overlay  # noqa: E402
from monomatte.video_io import build_proxy, probe, write_png8  # noqa: E402

VIDEO = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
OUT = ROOT / "tests" / "out" / "diag_remove"
OUT.mkdir(parents=True, exist_ok=True)


def far_changes(before, after, x, y, dist):
    yy, xx = np.nonzero(before ^ after)
    return int(np.sum((xx - x) ** 2 + (yy - y) ** 2 > dist * dist))


def main():
    info = probe(VIDEO)
    proxy = build_proxy(info, 1280, OUT / "proxy.raw")
    rgb = np.array(proxy.frames[0])
    seg = Segmenter()
    key = ("diag", 0)
    det = seg.detect(key, rgb, "person", 0.5)
    m = det[0].mask
    ys, xs = np.nonzero(m)
    h, w = m.shape
    # punti: centro del busto, estremo sinistro, estremo in basso (togli); appena fuori dal bordo destro (aggiungi)
    xr = int(xs.max())
    yr = int(ys[np.argmax(xs)])
    c = (int(np.median(xs)), int(np.median(ys)))
    # (nome, [click preparatori], click provato, esito atteso: "fuori" | "dentro" | "invariata")
    tests = [("togli centro", [], ("remove", c), "fuori"),
             ("togli sinistra", [], ("remove", (int(xs[np.argmin(xs)]) + 4, int(ys[np.argmin(xs)]))), "fuori"),
             ("togli basso", [], ("remove", (int(xs[np.argmax(ys)]), int(ys[np.argmax(ys)]) - 4)), "fuori"),
             ("aggiungi sfondo vicino", [], ("add", (min(w - 1, xr + 12), yr)), "invariata"),
             ("aggiungi sfondo", [], ("add", (w // 10, h // 10)), "dentro"),
             ("togli+riaggiungi", [("remove", c)], ("add", c), "dentro")]
    tiles, bad = [], 0
    for name, prep, (mode, (x, y)), expect in tests:
        ed = MaskEditor(m.shape)
        ed.set_instances([Instance(m.copy(), det[0].box.copy(), det[0].score)])
        for pm, (px, py) in prep:
            ed.click(seg, key, rgb, px, py, pm)
        before = ed.final_mask()
        msg = ed.click(seg, key, rgb, x, y, mode)
        after = ed.final_mask()
        far = far_changes(before, after, x, y, 0.25 * max(h, w))
        inside = bool(after[y, x])
        got = "invariata" if np.array_equal(before, after) else ("dentro" if inside else "fuori")
        ok = got == expect and (far == 0 or mode == "add")
        print(f"{name:22s} ({x},{y}): area {int(before.sum())} -> {int(after.sum())}, esito {got} "
              f"(atteso {expect}) {'OK' if ok else 'KO'}, pixel cambiati lontano (>25%): {far} | {msg}")
        bad += 0 if ok else 1
        # Annulla deve riportare esattamente alla maschera di prima
        if got != "invariata":
            ed.undo()
            if not np.array_equal(ed.final_mask(), before):
                print(f"  KO: Annulla non ripristina la maschera dopo '{name}'")
                bad += 1
            ed.click(seg, key, rgb, x, y, mode)
        tiles.append(cv2.resize(render_overlay(rgb, ed), (512, 290)))
    write_png8(OUT / "remove_tests.png", cv2.cvtColor(np.hstack(tiles), cv2.COLOR_RGB2BGR))
    proxy.release()
    (OUT / "proxy.raw").unlink(missing_ok=True)
    print("overlay ->", OUT / "remove_tests.png")
    print("ESITO:", "OK" if bad == 0 else f"{bad} problemi")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
