"""Diagnostica del flicker di un matte: dove e quando il matte cambia a scatti tra frame vicini.

Misure (sola lettura, non modifica il matte):
  - mappa dell'instabilità: media di |a(t) - (a(t-1) + a(t+1)) / 2|. Un movimento regolare dà valori bassi,
    un'alternanza (flicker) valori alti;
  - la stessa misura solo dove il sorgente è fermo (lì il matte non dovrebbe cambiare affatto);
  - per frame: isole staccate dal corpo (pezzi di sfondo) e buchi dentro il corpo;
  - per i 3 punti peggiori: striscia di 8 frame consecutivi, sorgente sopra e matte sotto.
Uso: .venv\\Scripts\\python.exe tests\\diag_flicker.py <matte.mov> <sorgente> [cartella_uscita]
"""
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from monomatte.video_io import probe, write_png8  # noqa: E402

LOWRES = 8        # fattore di riduzione per lo storico per frame
CROP = 288        # lato dei ritagli dei punti caldi (pixel pieni)
STRIP = 8         # frame consecutivi per striscia


def frames(path, w, h, pix):
    ch, dt = (1, np.uint16) if pix == "gray16le" else (3, np.uint8)
    n = w * h * ch * np.dtype(dt).itemsize
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-fps_mode", "passthrough",
                          "-f", "rawvideo", "-pix_fmt", pix, "-"], stdout=subprocess.PIPE)
    try:
        while True:
            buf = p.stdout.read(n)
            if len(buf) < n:
                break
            a = np.frombuffer(buf, dt)
            yield a.reshape(h, w) if ch == 1 else a.reshape(h, w, 3)
    finally:
        p.stdout.close()
        p.wait()


def islands_and_holes(a):
    b = (a > 0.5).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(b, connectivity=8)
    if n <= 1:
        return 0, 0, 0
    areas = st[1:, cv2.CC_STAT_AREA]
    main = 1 + int(np.argmax(areas))
    isl = [int(x) for i, x in enumerate(areas, start=1) if i != main and x >= 30]
    body = (lab == main).astype(np.uint8)
    # cornice di sfondo di 1 px: lo sfondo toccato dal bordo del frame (anche sotto, dove il busto esce) non è un buco
    pad = cv2.copyMakeBorder(body, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    m = np.zeros((pad.shape[0] + 2, pad.shape[1] + 2), np.uint8)
    cv2.floodFill(pad, m, (0, 0), 2)
    holes = int((pad[1:-1, 1:-1] == 0).sum())   # né corpo né sfondo raggiungibile dal bordo = buchi
    return len(isl), max(isl) if isl else 0, holes


def main():
    matte, src = Path(sys.argv[1]), Path(sys.argv[2])
    out = Path(sys.argv[3]) if len(sys.argv) > 3 else ROOT / "tests" / "out" / "flicker"
    out.mkdir(parents=True, exist_ok=True)
    im, iv = probe(matte), probe(src)
    w, h = im.width, im.height
    assert (iv.width, iv.height) == (w, h), f"risoluzioni diverse: matte {w}x{h}, sorgente {iv.width}x{iv.height}"
    acc = np.zeros((h, w), np.float64)
    acc_static = np.zeros((h, w), np.float64)
    cnt_static = np.zeros((h, w), np.float64)
    hist = []          # (frame, mappa d2a ridotta)
    per_frame = []     # (frame, flicker totale, flicker su zone ferme, isole, isola max, buchi)
    a0 = a1 = y0 = y1 = None
    mid_rgb = None
    n_src = iv.frames_est or 0
    for t, (a16, rgb) in enumerate(zip(frames(matte, w, h, "gray16le"), frames(src, w, h, "rgb24"))):
        a = a16.astype(np.float32) / 65535.0
        y = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
        if n_src and t == n_src // 2:
            mid_rgb = rgb.copy()
        if a1 is not None and a0 is not None:
            d2a = np.abs(a1 - 0.5 * (a0 + a))
            static = (np.maximum(np.abs(y1 - y0), np.abs(y - y1)) < 0.02).astype(np.float32)
            acc += d2a
            acc_static += d2a * static
            cnt_static += static
            hist.append((t - 1, cv2.resize(d2a, (w // LOWRES, h // LOWRES), interpolation=cv2.INTER_AREA)))
            ni, imax, holes = islands_and_holes(a1)
            per_frame.append((t - 1, float(d2a.sum()), float((d2a * static).sum()), ni, imax, holes))
        a0, a1, y0, y1 = a1, a, y1, y
    n = len(per_frame) + 2
    if mid_rgb is None:
        mid_rgb = rgb.copy()
    mean_all = acc / max(1, len(per_frame))
    mean_static = acc_static / np.maximum(cnt_static, 1)

    # --- mappe sovrapposte al frame centrale
    def heat(mp, name):
        v = np.percentile(mp[mp > 0], 99.5) if (mp > 0).any() else 1.0
        norm = np.clip(mp / max(v, 1e-6), 0, 1)
        col = cv2.applyColorMap((norm * 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
        base = cv2.cvtColor(mid_rgb, cv2.COLOR_RGB2BGR).astype(np.float32) * 0.45
        img = np.clip(base + col.astype(np.float32) * norm[..., None] * 1.2, 0, 255).astype(np.uint8)
        write_png8(out / name, cv2.resize(img, (w // 2, h // 2), interpolation=cv2.INTER_AREA))
        return v
    v_all = heat(mean_all, "mappa_instabilita.png")
    v_st = heat(mean_static, "mappa_instabilita_zone_ferme.png")

    # --- punti caldi: massimi della mappa sfocata, distanti tra loro
    blur = cv2.blur(mean_all.astype(np.float32), (41, 41))
    hot = []
    b = blur.copy()
    for _ in range(3):
        yx = np.unravel_index(int(np.argmax(b)), b.shape)
        if b[yx] <= 0:
            break
        hot.append((int(yx[1]), int(yx[0]), float(b[yx])))
        cv2.circle(b, (int(yx[1]), int(yx[0])), 260, 0, -1)
    stack = np.stack([m for _, m in hist])          # (T, h/8, w/8)
    picks = []
    for (x, y, _) in hot:
        lx, ly, r = x // LOWRES, y // LOWRES, CROP // (2 * LOWRES)
        loc = stack[:, max(0, ly - r):ly + r, max(0, lx - r):lx + r].sum(axis=(1, 2))
        tstar = hist[int(np.argmax(loc))][0]
        t0 = int(np.clip(tstar - STRIP // 2, 0, n - STRIP))
        picks.append((x, y, t0, tstar))

    # --- seconda lettura: ritagli dei frame scelti
    want = {t for (_, _, t0, _) in picks for t in range(t0, t0 + STRIP)}
    crops = {}
    for t, (a16, rgb) in enumerate(zip(frames(matte, w, h, "gray16le"), frames(src, w, h, "rgb24"))):
        if t in want:
            crops[t] = (a16.copy(), rgb.copy())
        if want and t > max(want):
            break
    for k, (x, y, t0, tstar) in enumerate(picks, start=1):
        x0 = int(np.clip(x - CROP // 2, 0, w - CROP))
        y0_ = int(np.clip(y - CROP // 2, 0, h - CROP))
        top, bot = [], []
        for t in range(t0, t0 + STRIP):
            a16, rgb = crops[t]
            s = cv2.cvtColor(rgb[y0_:y0_ + CROP, x0:x0 + CROP], cv2.COLOR_RGB2BGR)
            m = cv2.cvtColor((a16[y0_:y0_ + CROP, x0:x0 + CROP] >> 8).astype(np.uint8), cv2.COLOR_GRAY2BGR)
            cv2.putText(s, str(t), (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2, cv2.LINE_AA)
            top.append(s)
            bot.append(m)
        write_png8(out / f"punto{k}_x{x}_y{y}_f{t0}-{t0 + STRIP - 1}.png", np.vstack([np.hstack(top), np.hstack(bot)]))

    # --- rapporto
    pf = np.array([p[1] for p in per_frame])
    worst = sorted(per_frame, key=lambda p: -p[1])[:8]
    isl_frames = [p for p in per_frame if p[3] > 0]
    hole_frames = [p for p in per_frame if p[5] >= 30]
    lines = [
        f"matte {matte.name}: {w}x{h}, {n} frame",
        f"instabilità media per frame (somma |d2a|): mediana {np.median(pf):.0f}, p95 {np.percentile(pf, 95):.0f}, "
        f"max {pf.max():.0f}",
        f"scala mappe: p99.5 tutto {v_all:.4f}, zone ferme {v_st:.4f}",
        "frame peggiori (frame: totale / zone ferme / isole / isola max px / buchi px):",
        *[f"  {p[0]:4d}: {p[1]:8.0f} / {p[2]:8.0f} / {p[3]} / {p[4]} / {p[5]}" for p in worst],
        f"frame con isole staccate dal corpo (>=30 px): {len(isl_frames)} su {len(per_frame)}"
        + (f", isola max {max(p[4] for p in isl_frames)} px" if isl_frames else ""),
        f"frame con buchi dentro il corpo (>=30 px): {len(hole_frames)}"
        + (f", buco max {max(p[5] for p in hole_frames)} px" if hole_frames else ""),
        "punti caldi (x, y, frame peggiore): " + ", ".join(f"({x},{y}, f{ts})" for (x, y, _, ts) in picks),
    ]
    (out / "rapporto.txt").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    # curva per frame
    W, H = 960, 220
    img = np.full((H, W, 3), 255, np.uint8)
    pts = np.array([[int(i * (W - 1) / max(1, len(pf) - 1)), int(H - 10 - (H - 20) * v / max(pf.max(), 1e-6))]
                    for i, v in enumerate(pf)], np.int32)
    cv2.polylines(img, [pts], False, (40, 40, 200), 1, cv2.LINE_AA)
    write_png8(out / "curva_per_frame.png", img)


if __name__ == "__main__":
    main()
