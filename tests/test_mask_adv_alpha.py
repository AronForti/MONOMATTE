"""Test unitari per Maschera avanzata (Chiudi fessure -> Erode -> Dilate -> Smooth) e vista Alpha."""
from __future__ import annotations

import sys
from pathlib import Path

from types import SimpleNamespace
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from monomatte.segment import (  # noqa: E402
    Instance,
    MaskEditor,
    close_gaps,
    refine_mask_shape,
    render_cutout,
    render_overlay,
    render_red_overlay,
)

fails: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = ""):
    global passed
    if ok:
        passed += 1
        print(f"OK   {name}" + (f" ({detail})" if detail else ""))
    else:
        fails.append(name)
        print(f"FAIL {name}" + (f" ({detail})" if detail else ""))


def make_session(mask_a: np.ndarray, mask_b: np.ndarray | None = None,
                 full_wh: tuple[int, int] | None = None):
    h, w = mask_a.shape
    fw, fh = full_wh if full_wh else (w, h)
    frames = np.full((1, h, w, 3), 120, dtype=np.uint8)
    info = SimpleNamespace(path="dummy.mp4", width=fw, height=fh, fps=24.0)
    px = SimpleNamespace(frames=frames, count=1, width=w, height=h)
    sid = "test_mask_adv"
    s = app.Session(sid)
    app.SESSIONS[sid] = s
    it = app.QueueItem(id="it1", path=info.path, info=info, ref_frame=0, editor_frame=0)
    s.queue = [it]
    s.active_id = it.id
    s.proxy = px
    ed = MaskEditor((h, w))
    insts = [Instance(mask_a.copy(), np.array([0, 0, w - 1, h - 1], np.float32), 0.99, obj_id=1)]
    if mask_b is not None:
        insts.append(Instance(mask_b.copy(), np.array([0, 0, w - 1, h - 1], np.float32), 0.95, obj_id=2))
    ed.set_instances(insts)
    s.editor = ed
    it.seed_frame = 0
    it.seed_mask = ed.final_mask().copy()
    return sid, s


def main():
    # 1. Ordine: Chiudi fessure -> Erode -> Dilate -> Smooth
    h, w = 120, 120
    sq = np.zeros((h, w), bool)
    sq[20:100, 20:100] = True
    # Piccola fessura orizzontale interna da 4 px
    sq_gap = sq.copy()
    sq_gap[58:62, 20:100] = False

    closed = close_gaps(sq_gap, 8)
    check("close_gaps chiude fessura di 4 px", bool(closed[60, 60]))

    # Erode riduce l'area, dilate la espande
    er = refine_mask_shape(sq, erode=5)
    di = refine_mask_shape(sq, dilate=5)
    check("erode riduce area e dilate la espande",
          int(er.sum()) < int(sq.sum()) < int(di.sum()),
          f"er={int(er.sum())} base={int(sq.sum())} di={int(di.sum())}")

    # Chiudi fessure prima di erode: una fessura stretta si chiude invece di allargarsi
    gap_then_er = refine_mask_shape(sq_gap, gap=8, erode=3)
    er_then_gap = close_gaps(refine_mask_shape(sq_gap, erode=3), 8)
    check("ordine Chiudi fessure -> Erode preserva il ponte interno",
          bool(gap_then_er[60, 60]) and not bool(er_then_gap[60, 60]),
          f"gap_then_er={bool(gap_then_er[60, 60])} er_then_gap={bool(er_then_gap[60, 60])}")

    # Smooth: bordo binario arrotondato (solo bool, niente grigi, smussa gli angoli vivi)
    sm = refine_mask_shape(sq, smooth=6)
    corner_orig = bool(sq[20, 20])
    corner_sm = bool(sm[20, 20])
    center_sm = bool(sm[60, 60])
    check("smooth mantiene bool binario e arrotonda gli angoli vivi",
          sm.dtype == bool and corner_orig and not corner_sm and center_sm,
          f"dtype={sm.dtype} corner={corner_orig}->{corner_sm} center={center_sm}")

    # Bordo cornice (replicate): erode/dilate/smooth non staccano la maschera dal bordo del frame
    edge_m = np.zeros((h, w), bool)
    edge_m[80:120, 40:80] = True
    edge_er = refine_mask_shape(edge_m, erode=5, dilate=5, smooth=4)
    check("padding replicate: maschera aderente al bordo inferiore resta agganciata",
          bool(edge_er[119, 60]),
          f"bottom_px={int(edge_er[119].sum())}")

    # 2. Per-istanza: due attori vicini con fessura di 4 px NON vengono uniti
    a = np.zeros((h, w), bool)
    b = np.zeros((h, w), bool)
    a[20:100, 15:56] = True
    b[20:100, 60:101] = True  # distanza 4 px
    ed_two = MaskEditor((h, w), gap=10, erode=0, dilate=0, smooth=0)
    ed_two.set_instances([
        Instance(a, np.array([15, 20, 55, 99], np.float32), 0.9, obj_id=1),
        Instance(b, np.array([60, 20, 100, 99], np.float32), 0.9, obj_id=2),
    ])
    fm_two = ed_two.final_mask()
    check("per-istanza: due persone vicine non vengono unite da close_gaps",
          not bool(fm_two[60, 57]) and not bool(fm_two[60, 58]),
          f"gap_px_filled={int(fm_two[20:100, 56:60].sum())}")

    # 3. keep_out rispettato da close_gaps dentro refine_mask_shape
    cut = np.zeros((h, w), bool)
    cut[58:62, 55:65] = True
    kept = refine_mask_shape(sq_gap, gap=8, keep_out=cut)
    check("keep_out impedisce a close_gaps di richiudere zona tolta a mano",
          not bool(kept[60, 60]) and bool(kept[60, 30]))

    # 4. render_overlay (vista Mask) mostra in ciano SOLO le fessure chiuse, non erode/dilate/smooth
    rgb = np.full((h, w, 3), 100, dtype=np.uint8)
    ed_ov = MaskEditor((h, w), gap=8, erode=0, dilate=10, smooth=4)
    ed_ov.set_instances([Instance(sq_gap.copy(), np.array([20, 20, 99, 99], np.float32), 0.9, obj_id=1)])
    ov_img = render_overlay(rgb, ed_ov, draw_graphics=False)
    # (60, 60) è fessura chiusa -> tinta ciano (B molto più alto di R)
    # (15, 60) è aggiunto solo da dilate -> NON deve essere ciano (sfondo scurito 45%)
    px_gap = ov_img[60, 60].astype(int)
    px_dil = ov_img[15, 60].astype(int)
    check("vista Mask: fessura chiusa in ciano, pixel solo-dilate resta sfondo scurito",
          px_gap[2] > px_gap[0] + 100 and px_dil[0] == px_dil[1] == px_dil[2] and px_dil[0] < 60,
          f"gap_rgb={px_gap.tolist()} dil_rgb={px_dil.tolist()}")

    # 5. VIEW_CHOICES ordine corretto + _norm_view_mode + etichette UI rinominate
    check("VIEW_CHOICES ha ordine Original, Mask, Alpha, Overlay, Refine, Cutout",
          [v for _, v in app.VIEW_CHOICES] == ["original", "mask", "alpha", "overlay", "refine", "cutout"]
          and app._norm_view_mode("alpha") == "alpha"
          and app._norm_view_mode("overlay") == "overlay"
          and app._norm_view_mode("cutout") == "cutout",
          str(app.VIEW_CHOICES))
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    check("etichette rinominate: Mask Filters e Despot presenti in app.py",
          'gr.Accordion("Mask Filters"' in app_src
          and 'label="Despot"' in app_src
          and 'Maschera avanzata' not in app_src
          and 'Chiudi fessure (px, anteprima ciano)' not in app_src)

    # 5b. render_red_overlay: plate originale fuori maschera, tinta rossa semitrasparente dentro
    ro = render_red_overlay(rgb, sq_gap, alpha=0.45)
    px_bg = ro[5, 5].astype(int)
    px_fg = ro[30, 30].astype(int)
    check("render_red_overlay lascia intatto il plate e tinge di rosso la maschera",
          np.array_equal(px_bg, rgb[5, 5].astype(int))
          and px_fg[0] > px_fg[1] + 50
          and px_fg[1] == px_fg[2]
          and px_fg[1] < 100,
          f"bg={px_bg.tolist()} fg={px_fg.tolist()}")

    # 5c. render_cutout: parte bianca = plate originale, parte nera = scacchiera scura, grigio = blend
    rgb_c = np.full((64, 64, 3), (200, 120, 40), dtype=np.uint8)
    a_c = np.zeros((64, 64), dtype=np.uint8)
    a_c[32:, :32] = 255
    a_c[32:, 32:] = 128
    cut = render_cutout(rgb_c, a_c, tile=8, dark=38, light=66)
    bg_a = int(cut[2, 2, 0])
    bg_b = int(cut[2, 10, 0])
    fg_px = cut[40, 10].tolist()
    mid_px = cut[34, 34].tolist()
    check("render_cutout ritaglia su scacchiera scura con blend morbido",
          fg_px == [200, 120, 40]
          and {bg_a, bg_b} == {38, 66}
          and int(cut[2, 2, 0]) == int(cut[2, 2, 1]) == int(cut[2, 2, 2])
          and 38 < mid_px[2] < 66
          and mid_px[0] > mid_px[1] > mid_px[2],
          f"fg={fg_px} checker=({bg_a},{bg_b}) mid={mid_px}")

    # 6. Integrazione app.py: ui_mask_adv + ui_view_mode("alpha") + ui_gap retrocompatibile
    sid, s = make_session(sq_gap.copy())
    try:
        img_a0_u, _, ov_a0 = app.ui_view_mode("alpha", "person", 0.5, sid)
        img_a0 = img_a0_u["value"]
        is_bin0 = set(np.unique(img_a0).tolist()).issubset({0, 255})
        eq_rgb0 = bool(np.array_equal(img_a0[..., 0], img_a0[..., 1])
                       and np.array_equal(img_a0[..., 0], img_a0[..., 2]))
        check("vista Alpha B/N binaria e senza overlay SVG",
              is_bin0 and eq_rgb0 and app._overlay_html(None) == ov_a0 and int(img_a0[60, 60, 0]) == 0,
              f"uniq={np.unique(img_a0).tolist()} gap_px={int(img_a0[60, 60, 0])}")

        # Applica gap=8, erode=2, dilate=6, smooth=4 via ui_mask_adv
        img_adv, ov_adv = app.ui_mask_adv(8, 2, 6, 4, sid)
        check("ui_mask_adv in vista Alpha aggiorna immediatamente B/N e chiude fessura",
              int(img_adv[60, 60, 0]) == 255
              and int(img_adv[16, 60, 0]) == 255  # espanso dal dilate (netto +4)
              and app._overlay_html(None) == ov_adv
              and s.active.gap_px == 8
              and s.active.mask_erode_px == 2
              and s.active.mask_dilate_px == 6
              and s.active.mask_smooth_px == 4,
              f"gap={int(img_adv[60, 60, 0])} outer={int(img_adv[16, 60, 0])}")

        # ui_gap legacy non azzera erode/dilate/smooth
        app.ui_gap(12, sid)
        check("ui_gap legacy preserva erode/dilate/smooth gia' impostati",
              s.active.gap_px == 12
              and s.active.mask_erode_px == 2
              and s.active.mask_dilate_px == 6
              and s.active.mask_smooth_px == 4)

        # _conditioning_by_object riflette la maschera modificata (usata da SAM tracking e export)
        cond = app._conditioning_by_object(s.active)
        check("tracking/export ricevono la maschera rifinita da Maschera avanzata",
              1 in cond and 0 in cond[1] and bool(cond[1][0][60, 60]) and bool(cond[1][0][16, 60]))

        # ui_view_mode("overlay") mostra tinta rossa sul plate senza SVG e si aggiorna con ui_mask_adv
        img_ov_u, _, ov_ov = app.ui_view_mode("overlay", "person", 0.5, sid)
        img_ov = img_ov_u["value"]
        check("vista Overlay rosso sul plate senza overlay SVG e reattiva a Mask Filters",
              app._overlay_html(None) == ov_ov
              and int(img_ov[60, 60, 0]) > int(img_ov[60, 60, 1]) + 50  # fessura chiusa da Despot
              and int(img_ov[16, 60, 0]) > int(img_ov[16, 60, 1]) + 50  # espansa da Dilate
              and np.array_equal(img_ov[5, 5], s.proxy.frames[0][5, 5]), # sfondo = plate intatto
              f"gap={img_ov[60, 60].tolist()} outer={img_ov[16, 60].tolist()} bg={img_ov[5, 5].tolist()}")

        # ui_view_mode("mask") continua a mostrare l'overlay SVG
        _, _, ov_m = app.ui_view_mode("mask", "person", 0.5, sid)
        check("ritorno a vista Mask ripristina overlay SVG",
              ov_m != app._overlay_html(None) and "hm-ov-payload" in ov_m)

        # _save_editor_as_kf conserva gap/erode/dilate/smooth
        app._save_editor_as_kf(s, 0)
        kf_ed = s.active.keyframes[0]
        check("_save_editor_as_kf conserva tutti e 4 i parametri",
              (kf_ed.gap, kf_ed.erode, kf_ed.dilate, kf_ed.smooth) ==
              (s.editor.gap, s.editor.erode, s.editor.dilate, s.editor.smooth),
              f"{(kf_ed.gap, kf_ed.erode, kf_ed.dilate, kf_ed.smooth)}")

        # Vista Cutout: riusa refine_cache senza inferenza GPU e non emette overlay SVG
        import hashlib
        fm = s.editor.final_mask()
        m_u8 = np.ascontiguousarray(fm.astype(np.uint8) * 255)
        mh = hashlib.blake2b(m_u8.tobytes(), digest_size=8).hexdigest()
        s.refine_cache[(s.active.id, 0, "vitmatte", "native", 3, 3, 0, mh)] = m_u8
        s.proxy.frames[0] = np.full((h, w, 3), (180, 90, 40), dtype=np.uint8)
        img_co_u, _, ov_co = app.ui_view_mode("cutout", "person", 0.5, sid)
        img_co = img_co_u["value"]
        # (60, 60) e' dentro la maschera chiusa -> plate originale; (2, 2) e' fuori -> scacchiera scura
        check("ui_view_mode('cutout') riusa refine_cache, ritaglia su scacchiera e nasconde SVG",
              app._overlay_html(None) == ov_co
              and img_co[60, 60].tolist() == [180, 90, 40]
              and int(img_co[2, 2, 0]) in (38, 66)
              and int(img_co[2, 2, 0]) == int(img_co[2, 2, 1]) == int(img_co[2, 2, 2]),
              f"fg={img_co[60, 60].tolist()} bg={img_co[2, 2].tolist()}")

        # ui_refine_param_changed ricalcola anche quando la vista attiva e' Cutout
        m_u8_alt = np.zeros_like(m_u8)
        m_u8_alt[10:20, 10:20] = 255
        s.refine_cache[(s.active.id, 0, "vitmatte", "native", 6, 6, 0, mh)] = m_u8_alt
        img_co2, ov_co2 = app.ui_refine_param_changed(sid, "person", 0.5, "vitmatte", "native", 10, 6, 6)
        check("ui_refine_param_changed aggiorna anche vista Cutout",
              app._overlay_html(None) == ov_co2
              and img_co2[15, 15].tolist() == [180, 90, 40]
              and int(img_co2[60, 60, 0]) in (38, 66),
              f"new_fg={img_co2[15, 15].tolist()} old_fg={img_co2[60, 60].tolist()}")

        # ui_click ignorato su Cutout (sola lettura come Refine)
        evt_dummy = SimpleNamespace(index=(10, 10))
        c0, c1, _ = app.ui_click("add", sid, evt_dummy)
        check("ui_click ignorato su vista Cutout",
              c0.get("__type__") == "update" and "value" not in c0
              and c1.get("__type__") == "update" and "value" not in c1,
              f"click_res={(c0, c1)}")
    finally:
        app.SESSIONS.pop(sid, None)

    print(f"\nRISULTATO: {passed} OK, {len(fails)} FAIL")
    if fails:
        print("FALLITI:", ", ".join(fails))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
