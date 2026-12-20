"""Trimap parametrico: con i parametri di default deve coincidere al pixel con il trimap ViTMatte precedente
(logica copiata dalla versione originale), e i nuovi parametri devono avere l'effetto atteso."""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monomatte.engines import DEFAULT_PARAMS, RefineParams, build_trimap  # noqa: E402


def old_trimap(m_crop, erode_px, dilate_px, scale):
    dist_in = cv2.distanceTransform(m_crop, cv2.DIST_L2, 5)
    max_in = float(dist_in.max())
    e_s, d_s = erode_px * scale, dilate_px * scale
    r_in = min(e_s, max(1.0, max_in * 0.45)) if e_s > 0 else min(2.0, max(1.0, max_in * 0.25))
    r_out = max(2, int(round(d_s))) if d_s > 0 else 2
    k_out = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r_out + 1, 2 * r_out + 1))
    t = np.zeros(m_crop.shape, np.uint8)
    t[cv2.dilate(m_crop, k_out) > 0] = 128
    t[dist_in > r_in] = 255
    return t


def masks():
    rng = np.random.default_rng(7)
    out = []
    m = np.zeros((300, 400), np.uint8); cv2.ellipse(m, (200, 150), (120, 80), 0, 0, 360, 255, -1); out.append(m)
    m = np.zeros((300, 400), np.uint8); cv2.line(m, (20, 20), (380, 280), 255, 3); out.append(m)       # sottile
    m = np.zeros((300, 400), np.uint8)
    for _ in range(12):
        cv2.circle(m, (int(rng.integers(30, 370)), int(rng.integers(30, 270))), int(rng.integers(4, 40)), 255, -1)
    out.append(m)
    return out


fails = 0
checks = 0
for mi, m in enumerate(masks()):
    for er, di, sc in [(3, 3, 1.0), (10, 10, 1.0), (0, 0, 1.0), (10, 10, 0.5), (25, 6, 1.0), (1, 40, 0.75)]:
        checks += 1
        a, b = old_trimap(m, er, di, sc), build_trimap(m, er, di, DEFAULT_PARAMS, sc)
        if not np.array_equal(a, b):
            fails += 1
            print(f"DIVERSO mask{mi} er={er} di={di} sc={sc}: {(a != b).sum()} px")

m = masks()[0]
base = build_trimap(m, 3, 3, DEFAULT_PARAMS)
wide = build_trimap(m, 3, 3, RefineParams(adaptive_pct=5.0))
checks += 1
if not ((wide == 128).sum() > (base == 128).sum() * 2):
    fails += 1; print("banda adattiva non allarga la banda")
mb = build_trimap(m, 0, 0, RefineParams(min_band=12))
checks += 1
if not ((mb == 128).sum() > (build_trimap(m, 0, 0, DEFAULT_PARAMS) == 128).sum()):
    fails += 1; print("banda minima senza effetto")
thin = masks()[1]
core_lo = build_trimap(thin, 30, 3, RefineParams(core_max_pct=10))
core_hi = build_trimap(thin, 30, 3, RefineParams(core_max_pct=90))
checks += 1
if not ((core_lo == 255).sum() > (core_hi == 255).sum()):
    fails += 1; print("nucleo max non protegge l'oggetto sottile")
print(f"{checks - fails}/{checks} controlli ok")
sys.exit(1 if fails else 0)
