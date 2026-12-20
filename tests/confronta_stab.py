"""Confronto prima/dopo la stabilizzazione sul bordo dei capelli.

Misure (alpha 0..1, d2 = |a(t) - (a(t-1)+a(t+1))/2|, cioè quanto il matte "salta" rispetto ai vicini):
  - d2 medio nella fascia di bordo, separato tra pixel fermi e in movimento nella sorgente;
  - scarto medio |dopo - prima| nei pixel in movimento (se il filtro "trascina" il bordo cresce molto).
Immagini:
  - chimografi: una linea che attraversa il bordo, un frame per riga (bordo stabile = riga liscia, flicker = seghettato);
  - mappa del d2 medio nella zona, prima | dopo, stessa scala.
Uso: .venv\\Scripts\\python.exe tests\\confronta_stab.py <prima.mov> <dopo.mov> <sorgente> <out> [x0 y0 x1 y1]
"""
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from diag_flicker import frames  # noqa: E402
from monomatte.video_io import probe, write_png8  # noqa: E402

# linee dei chimografi: (nome, x0, y0, x1, y1) a piena risoluzione (clip verticale di prova 1080x1920)
LINES = [("cima", 500, 220, 500, 340), ("lato_sx", 260, 380, 380, 380), ("lato_dx", 600, 360, 720, 360)]
STILL = 3.0 / 255.0          # variazione della sorgente sotto la quale un pixel è "fermo"


def sample_line(img, x0, y0, x1, y1):
    n = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
    xs = np.linspace(x0, x1, n).round().astype(int)
    ys = np.linspace(y0, y1, n).round().astype(int)
    return img[ys, xs]


def main():
    a_path, b_path, src = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    out = Path(sys.argv[4])
    out.mkdir(parents=True, exist_ok=True)
    x0, y0, x1, y1 = (int(v) for v in sys.argv[5:9]) if len(sys.argv) > 8 else (240, 200, 760, 560)
    info = probe(a_path)
    w, h = info.width, info.height
    win_a, win_b, win_s = [], [], []
    acc = {k: 0.0 for k in ("a_still", "b_still", "a_move", "b_move", "diff_move", "diff_still")}
    cnt = {"still": 0, "move": 0}
    sum_a = np.zeros((y1 - y0, x1 - x0), np.float64)
    sum_b = np.zeros_like(sum_a)
    kymo = {name: ([], []) for name, *_ in LINES}
    nfr = 0
    for fa, fb, fs in zip(frames(a_path, w, h, "gray16le"), frames(b_path, w, h, "gray16le"), frames(src, w, h, "rgb24")):
        a = fa[y0:y1, x0:x1].astype(np.float32) / 65535.0
        b = fb[y0:y1, x0:x1].astype(np.float32) / 65535.0
        g = cv2.GaussianBlur(cv2.cvtColor(fs[y0:y1, x0:x1], cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0, (5, 5), 0)
        for name, lx0, ly0, lx1, ly1 in LINES:
            kymo[name][0].append(sample_line(fa, lx0, ly0, lx1, ly1))
            kymo[name][1].append(sample_line(fb, lx0, ly0, lx1, ly1))
        win_a, win_b, win_s = (win_a + [a])[-3:], (win_b + [b])[-3:], (win_s + [g])[-3:]
        nfr += 1
        if len(win_a) < 3:
            continue
        am, bm = win_a[1], win_b[1]
        d2a = np.abs(am - 0.5 * (win_a[0] + win_a[2]))
        d2b = np.abs(bm - 0.5 * (win_b[0] + win_b[2]))
        band = (am > 0.02) & (am < 0.98)
        band = cv2.dilate(band.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool)
        still = (np.abs(win_s[2] - win_s[1]) < STILL) & (np.abs(win_s[1] - win_s[0]) < STILL)
        bs, bmv = band & still, band & ~still
        acc["a_still"] += float(d2a[bs].sum())
        acc["b_still"] += float(d2b[bs].sum())
        acc["a_move"] += float(d2a[bmv].sum())
        acc["b_move"] += float(d2b[bmv].sum())
        acc["diff_move"] += float(np.abs(bm - am)[bmv].sum())
        acc["diff_still"] += float(np.abs(bm - am)[bs].sum())
        cnt["still"] += int(bs.sum())
        cnt["move"] += int(bmv.sum())
        sum_a += d2a
        sum_b += d2b
    t = nfr - 2
    cs, cm = max(cnt["still"], 1), max(cnt["move"], 1)
    lines = [f"zona x {x0}-{x1}, y {y0}-{y1}; {nfr} frame",
             f"pixel di bordo fermi: {cnt['still']}, in movimento: {cnt['move']} (somma su tutti i frame)",
             f"d2 medio bordo FERMO      prima {1000 * acc['a_still'] / cs:.2f}  dopo {1000 * acc['b_still'] / cs:.2f}"
             f"  ({100 * (1 - acc['b_still'] / max(acc['a_still'], 1e-9)):.0f}% in meno)   [x1000]",
             f"d2 medio bordo IN MOTO    prima {1000 * acc['a_move'] / cm:.2f}  dopo {1000 * acc['b_move'] / cm:.2f}"
             f"  ({100 * (1 - acc['b_move'] / max(acc['a_move'], 1e-9)):.0f}% in meno)   [x1000]",
             f"scarto |dopo-prima| medio: fermo {1000 * acc['diff_still'] / cs:.2f}, in moto {1000 * acc['diff_move'] / cm:.2f}"
             "   [x1000; alto in moto = possibile scia]"]
    text = "\n".join(lines)
    print(text)
    (out / "confronto.txt").write_text(text + "\n", encoding="utf-8")

    scale = float(np.percentile(np.concatenate([sum_a.ravel(), sum_b.ravel()]) / max(t, 1), 99.5)) or 1e-6
    def heat(s):
        v = np.clip(s / max(t, 1) / scale, 0, 1)
        return cv2.applyColorMap((v * 255).astype(np.uint8), cv2.COLORMAP_INFERNO)
    sep = np.full((y1 - y0, 6, 3), 255, np.uint8)
    write_png8(out / "mappa_d2_prima_dopo.png", np.hstack([heat(sum_a), sep, heat(sum_b)]))

    for name, (ka, kb) in kymo.items():
        ia = (np.array(ka, np.float32) / 257.0).astype(np.uint8)       # righe = frame, colonne = punti della linea
        ib = (np.array(kb, np.float32) / 257.0).astype(np.uint8)
        ia = cv2.resize(ia, (ia.shape[1] * 4, ia.shape[0] * 2), interpolation=cv2.INTER_NEAREST)
        ib = cv2.resize(ib, (ib.shape[1] * 4, ib.shape[0] * 2), interpolation=cv2.INTER_NEAREST)
        gap = np.full((ia.shape[0], 12), 128, np.uint8)
        write_png8(out / f"chimografo_{name}.png", np.hstack([ia, gap, ib]))
    print(f"immagini in {out}")


if __name__ == "__main__":
    main()
