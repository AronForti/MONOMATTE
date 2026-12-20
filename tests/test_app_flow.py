"""Collaudo headless del flusso in 2 step (Step 1 Roto SAM -> Step 2 Rifinitura Alpha, singolo + coda).
Uso: .venv\\Scripts\\python.exe tests\\test_app_flow.py
"""
import html as _html
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import gradio as gr
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app  # noqa: E402
from monomatte.video_io import FFMPEG, count_frames  # noqa: E402

VIDEO = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
OUT = ROOT / "tests" / "out" / "app"
Q_IN = ROOT / "tests" / "out" / "queue_in"
Q_OUT = ROOT / "tests" / "out" / "queue_out"
P = lambda *a, **k: None  # noqa: E731 - progress finto
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)


def sel(x, y):
    return gr.SelectData(None, {"index": [int(x), int(y)], "value": None, "selected": True})


def area(sid):
    return int(app.SESSIONS[sid].editor.final_mask().sum())


def unwrap(x):
    return x.get("value") if isinstance(x, dict) else x


def run_all(gen):
    last = None
    for item in gen:
        last = item
    return last


def make_short_clip(src: Path, dst: Path, frames: int = 16):
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([
        FFMPEG, "-v", "error", "-y", "-i", str(src), "-frames:v", str(frames),
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p", str(dst),
    ], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg clip fallito: {r.stderr}")


def parse_overlay(ov_html):
    raw = unwrap(ov_html) or ""
    m = re.search(r"class=['\"]hm-ov-payload['\"]>(.*?)</div>", raw, re.S)
    txt = _html.unescape(m.group(1)).strip() if m else ""
    return json.loads(txt) if txt.startswith("{") else None


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)

    # --- 0. Verifica strutturale UI (branding MONOMATTE, 01 IMPORT minimalista, Batch in 04 EXPORT) ---
    demo = app.build_ui()
    labels = [str(getattr(b, "label", "") or "") for b in demo.blocks.values()]
    eids = {str(getattr(b, "elem_id", "") or "") for b in demo.blocks.values()}
    reset_val = next((getattr(b, "value", "") for b in demo.blocks.values() if getattr(b, "elem_id", "") == "hm-reset-btn"), "")
    import_plus = next((getattr(b, "value", "") for b in demo.blocks.values() if getattr(b, "elem_id", "") == "hm-import-add-btn"), "")
    has_4_secs = {"hm-sec-import", "hm-sec-mask", "hm-sec-refine", "hm-sec-export", "hm-view-mode"}.issubset(eids)
    has_new_ids = {"hm-import-add-btn", "hm-import-info", "hm-batch-add-files", "hm-batch-add-dir",
                   "hm-batch-clear", "hm-batch-list", "hm-batch-run-btn", "hm-drop-box", "hm-drop-btn"}.issubset(eids)
    removed_gone = not ({"hm-step2-badge", "hm-png16", "hm-view-hint", "hm-bottom-bar", "hm-status",
                         "hm-result", "hm-mode", "hm-path-box", "hm-load-btn", "hm-queue-row", "hm-empty-dir-btn"} & eids)
    refine_eng = next((b for b in demo.blocks.values() if getattr(b, "label", None) == "Motore"), None)
    refine_stab = next((b for b in demo.blocks.values() if getattr(b, "elem_id", None) == "hm-stab"), None)
    refine_work = next((b for b in demo.blocks.values() if getattr(b, "label", None) == "Risoluzione"), None)
    refine_acc = next((b for b in demo.blocks.values() if isinstance(b, gr.Accordion) and b.label == "Avanzate"), None)
    refine_notes = [str(getattr(b, "value", "") or "") for b in demo.blocks.values()
                    if isinstance(b, gr.Markdown) and "hm-note" in (getattr(b, "elem_classes", None) or [])]
    def _in_acc(block):
        cur = getattr(block, "parent", None) if block is not None and refine_acc is not None else None
        while cur is not None:
            if cur is refine_acc:
                return True
            cur = getattr(cur, "parent", None)
        return False

    work_in_acc = _in_acc(refine_work)
    stab_in_acc = _in_acc(refine_stab)
    check("UI 03 REFINE: niente stelline, default ViTMatte + anti-flicker 2, niente nota ViTMatte, Risoluzione e Anti-flicker in Avanzate",
          refine_eng is not None and refine_eng.value == "vitmatte" and
          all("★" not in str(c[0]) for c in refine_eng.choices) and
          refine_stab is not None and refine_stab.value == 2 and
          all("★" not in str(c[0]) for c in refine_stab.choices) and
          refine_acc is not None and not any("Avanzate (Erode" in lb for lb in labels) and
          work_in_acc and stab_in_acc and all("Raffina direttamente" not in t for t in refine_notes),
          f"eng={getattr(refine_eng, 'value', None)} stab={getattr(refine_stab, 'value', None)} work_in_acc={work_in_acc} stab_in_acc={stab_in_acc}")
    check("UI MONOMATTE: 01 IMPORT minimalista (+), Batch in 04 EXPORT, Cancella tutto e zero controlli rimossi",
          demo.title == "MONOMATTE" and has_4_secs and has_new_ids and removed_gone and
          reset_val == "Cancella tutto" and import_plus == "+" and
          app._import_info_html(None) == "" and
          not any("Cartella di uscita" in lb or "Cartella (opzionale)" in lb for lb in labels) and
          not any("copia senza filtro" in lb.lower() for lb in labels) and
          not any("salta se" in lb.lower() for lb in labels) and
          not any("png 16 bit" in lb.lower() for lb in labels) and
          not any("maschera png" in lb.lower() for lb in labels),
          f"title={demo.title!r} secs={has_4_secs} new={has_new_ids} removed={removed_gone} plus={import_plus!r}")

    # --- 1. Flusso singolo video ---
    res = app.ui_load(str(VIDEO), "person", 0.5, None, progress=P)
    sid, info_html, slider, img_upd = res[:4]
    img = unwrap(img_upd)
    s2_btn, vm_upd, ov_load = res[-3:]
    ov_data = parse_overlay(ov_load)
    s = app.SESSIONS[sid]
    check("load: proxy, rilevamento e 6 metadati in 01 IMPORT (file, codec, container, frames, fps, durata)",
          s.proxy.count == 96 and len(s.editor.instances) == 1 and
          all(tok in info_html for tok in ("test-sample2.mp4", "h264", "MP4", "96", "24", "00:04.00")) and
          not any(bad in info_html for bad in ("yuv420p", "(4.00 s)", "(QuickTime)", "(Matroska)")),
          f"frames={s.proxy.count} container={s.info.container} dur={s.info.duration_str(s.proxy.count)}")
    check("load: overlay alla risoluzione proxy, vista Mask e vettori SVG estratti",
          img.shape[:2] == (s.proxy.height, s.proxy.width) and vm_upd.get("value") == "mask" and
          ov_data is not None and ov_data["w"] == s.proxy.width and ov_data["h"] == s.proxy.height and
          len(ov_data["instances"]) == 1 and len(ov_data["instances"][0]["contours"]) >= 1,
          f"{img.shape} vm={vm_upd.get('value')} cnts={len(ov_data['instances'][0]['contours']) if ov_data else 0}")
    check("Alpha rifinito inizialmente disabilitato (nessun _sam.mov)",
          s2_btn.get("interactive") is False, str(s2_btn))

    # Toggle viste prima degli export (Original, Refine B/N live da ViTMatte, ritorno a Mask)
    orig_u, pv_u, ov_orig = app.ui_view_mode("original", "person", 0.5, sid)
    ref0_u, _, ov_ref0 = app.ui_view_mode("refine", "person", 0.5, sid, engine="vitmatte", work="native", warmup=10, erode=3, dilate=3, progress=P)
    ref0_arr = unwrap(ref0_u)
    is_bw = bool(np.array_equal(ref0_arr[..., 0], ref0_arr[..., 1]) and np.array_equal(ref0_arr[..., 0], ref0_arr[..., 2]))
    soft0_px = int(((ref0_arr[..., 0] > 10) & (ref0_arr[..., 0] < 245)).sum())
    cache_ok = len(s.refine_cache) == 1
    app.ui_view_mode("mask", "person", 0.5, sid)
    orig_arr = unwrap(orig_u)
    check("toggle viste pre-export: Original/Refine B/N live (ViTMatte) con cache e senza vettori SVG",
          orig_arr.shape == img.shape and pv_u.get("visible") is False and
          ref0_arr.shape == img.shape and is_bw and soft0_px > 10 and cache_ok and
          not np.array_equal(orig_arr, img) and
          parse_overlay(ov_orig) is None and parse_overlay(ov_ref0) is None,
          f"orig={orig_arr.shape} ref_bw={is_bw} soft_px={soft0_px} cache={len(s.refine_cache)}")

    # Tentativo di avviare Alpha rifinito prima di Roto SAM -> bloccato con errore chiaro
    try:
        run_all(app.ui_run_refine("vitmatte", "native", 10, 3, 3, sid, out_dir=str(OUT), progress=P))
        check("Alpha rifinito prima di Roto SAM: bloccato con errore chiaro", False)
    except gr.Error as e:
        check("Alpha rifinito prima di Roto SAM: bloccato con errore chiaro", "Roto SAM" in str(e), str(e))

    a0 = area(sid)
    inst = s.editor.instances[0]
    ys, xs = np.nonzero(inst.mask)
    k = len(ys) // 2
    img, ov_rm, _ = app.ui_viewer_action(json.dumps({"op": "remove", "x": int(xs[k]), "y": int(ys[k])}), sid)
    a1 = area(sid)
    ov_rm_d = parse_overlay(ov_rm)
    check("click destro (remove): la maschera cambia, il pin negativo compare e auto-salva KF f0",
          a1 != a0 and ov_rm_d is not None and any(p["lab"] == 0 for p in ov_rm_d["points"]) and
          0 in s.active.keyframes,
          f"{a0} -> {a1} kfs={sorted(s.active.keyframes)}")
    # Elimina il punto negativo cliccandoci sopra -> ripristino esatto
    p0 = ov_rm_d["points"][0]
    img, ov_del, _ = app.ui_viewer_action(json.dumps({"op": "del_pt", "inst": p0["inst"], "pt": p0["pt"]}), sid)
    ov_del_d = parse_overlay(ov_del)
    check("click su pin esistente (del_pt): rimuove il pin e ripristina la maschera",
          area(sid) == a0 and ov_del_d is not None and len(ov_del_d["points"]) == 0, f"area={area(sid)}")
    img, ov_un, _ = app.ui_undo(sid)
    check("annulla dopo del_pt: ripristina il pin eliminato", area(sid) == a1, f"area={area(sid)}")
    app.ui_undo(sid)
    # Click su pallino numerato (toggle_inst): esclude persona 1 e poi ri-include
    img, _, _ = app.ui_viewer_action(json.dumps({"op": "toggle_inst", "inst": 0}), sid)
    check("toggle pallino numerato: persona esclusa", area(sid) == 0, f"area={area(sid)}")
    try:
        run_all(app.ui_run_sam(sid, out_dir=str(OUT), progress=P))
        check("Step 1 senza soggetti: errore chiaro", False)
    except gr.Error as e:
        check("Step 1 senza soggetti: errore chiaro", True, str(e))
    img, _, _ = app.ui_viewer_action(json.dumps({"op": "toggle_inst", "inst": 0}), sid)
    check("toggle pallino numerato: persona di nuovo inclusa", area(sid) == a0, f"area={area(sid)}")
    # Cancella tutto -> svuota tutte le istanze (annullabile con Annulla)
    img_clr, ov_clr, _ = app.ui_reset(sid)
    ov_clr_d = parse_overlay(ov_clr)
    check("Cancella tutto: svuota completamente le istanze del frame corrente",
          len(s.editor.instances) == 0 and area(sid) == 0 and ov_clr_d is not None and len(ov_clr_d["instances"]) == 0,
          f"inst={len(s.editor.instances)}")
    app.ui_undo(sid)
    check("Annulla dopo Cancella tutto: ripristina le istanze", area(sid) == a0, f"area={area(sid)}")
    img_gap, _ = app.ui_gap(20, sid)
    a_gap = area(sid)
    app.ui_gap(0, sid)
    check("chiudi fessure: area >= originale e reset a 0", img_gap.shape[:2] == (s.proxy.height, s.proxy.width) and
          a_gap >= a0 and area(sid) == a0, f"{a0} -> {a_gap} -> {area(sid)}")
    h, w = inst.mask.shape
    bx, by = (w // 10, h // 10) if not inst.mask[h // 10, w // 10] else (w - w // 10, h // 10)
    img, ov_add, _ = app.ui_viewer_action(json.dumps({"op": "add", "x": int(bx), "y": int(by)}), sid)
    ov_add_d = parse_overlay(ov_add)
    check("click sinistro fuori dalla persona (add): crea zona manuale",
          area(sid) > a0 and ov_add_d is not None and any(p["lab"] == 1 for p in ov_add_d["points"]),
          f"{a0} -> {area(sid)}")
    # Elimina il solo pin + della zona manuale -> elimina l'intera zona manuale
    mp = next(p for p in ov_add_d["points"] if p["lab"] == 1)
    app.ui_viewer_action(json.dumps({"op": "del_pt", "inst": mp["inst"], "pt": mp["pt"]}), sid)
    check("del_pt sul solo pin + di una zona manuale: elimina la zona", area(sid) == a0, f"area={area(sid)}")
    img, _, _ = app.ui_frame(48, "person", 0.5, sid)
    check("frame 48: tracking live sul nuovo frame", s.frame == 48 and len(s.editor.instances) >= 1, f"f={s.frame}")

    # Selettori motori Step 2
    _, note = app.ui_engine("vrmbg3")
    check("V-RMBG: nessun testo descrittivo", "ignora la selezione" not in note, note.replace("\n", " ")[:120])
    upd, note = app.ui_engine("matanyone2")
    check("MatAnyone 2: default 720p", upd.get("value") == "720", note.replace("\n", " ")[:80])
    upd_v, note_v = app.ui_engine("vitmatte")
    check("ViTMatte: default native e nessuna nota 'Raffina direttamente'", upd_v.get("value") == "native" and "Raffina direttamente" not in note_v, repr(note_v)[:100])

    # EXPORT Roto SAM su test-sample2 (96 frame, rif 48) -> sblocca Alpha rifinito e resta in vista Mask
    prev_s1_u, btn_s1, img_s1_u, vm_s1_u, ov_s1 = run_all(app.ui_run_sam(sid, out_dir=str(OUT), progress=P))
    prev_s1, img_s1 = unwrap(prev_s1_u), unwrap(img_s1_u)
    sam1 = Path(s.active.sam_path)
    check("Export Roto SAM: esporta _sam.mov, sblocca Alpha rifinito e resta in vista Mask",
          sam1.exists() and "_sam" in sam1.stem and count_frames(sam1) == 96 and
          btn_s1.get("interactive") is True and
          vm_s1_u.get("value") == "mask" and img_s1 is not None and img_s1.shape[:2] == (s.proxy.height, s.proxy.width) and
          parse_overlay(ov_s1) is not None and Path(prev_s1).exists(),
          f"{sam1.name} | vm={vm_s1_u.get('value')} | {s.active.detail}")

    # Verifica vista Refine B/N live (cambio parametro erode ricalcola e aggiorna cache)
    r_p1_u, _, _ = app.ui_view_mode("refine", "person", 0.5, sid, engine="vitmatte", work="native", warmup=10, erode=2, dilate=2, progress=P)
    r_p2_u, _ = app.ui_refine_param_changed(sid, "person", 0.5, "vitmatte", "native", 10, 8, 8, progress=P)
    r_p1, r_p2 = unwrap(r_p1_u), unwrap(r_p2_u)
    check("vista Refine B/N live: cambio parametri 03 // REFINE ricalcola l'alpha sul frame corrente",
          r_p1.shape[:2] == (s.proxy.height, s.proxy.width) and not np.array_equal(r_p1, r_p2),
          f"cache={len(s.refine_cache)}")

    # EXPORT Alpha rifinito (ViTMatte da _sam.mov, senza rifare SAM 3!)
    prev_v_u, _, img_v_u, vm_v_u, _ = run_all(app.ui_run_refine(
        "vitmatte", "native", 10, 4, 4, sid,
        stabilize=1, out_dir=str(OUT), progress=P,
    ))
    prev_v, img_v = unwrap(prev_v_u), unwrap(img_v_u)
    out_v = Path(s.active.output_path)
    check("Export Alpha rifinito ViTMatte (da Roto SAM): _mask.mov e passa a vista Refine",
          out_v.exists() and "_mask" in out_v.stem and count_frames(out_v) == 96 and
          "da Roto SAM" in s.active.detail and Path(prev_v).exists() and
          vm_v_u.get("value") == "refine" and img_v is not None and img_v.shape[:2] == (s.proxy.height, s.proxy.width),
          f"{out_v.name} | vm={vm_v_u.get('value')} | {s.active.detail}")

    # Verifica vista Refine B/N da _mask.mov esportato (morbido) + scrub frame rapido senza rilanciare SAM 3
    ref_r_u, _, _ = app.ui_view_mode("refine", "person", 0.5, sid, engine="vitmatte", work="native", warmup=10, erode=4, dilate=4, progress=P)
    ref_r = unwrap(ref_r_u)[..., 0]
    soft_px = int(((ref_r > 10) & (ref_r < 245)).sum())
    ref_f10, _, _ = app.ui_frame(10, "person", 0.5, sid, engine="vitmatte", work="native", warmup=10, erode=4, dilate=4, progress=P)
    check("vista Refine B/N da export (bordo morbido) e scrub frame 10 in Refine dal memmap",
          soft_px > 20 and ref_f10.shape[:2] == (s.proxy.height, s.proxy.width) and s.frame == 10,
          f"soft_px={soft_px} frame={s.frame}")
    app.ui_view_mode("mask", "person", 0.5, sid)
    app.ui_frame(48, "person", 0.5, sid)

    # EXPORT Alpha rifinito MatAnyone-E (r=2, senza mai generare copia _senza_filtro dalla UI)
    prev_me_u, _, _, _, _ = run_all(app.ui_run_refine(
        "matanyone_e", "native", 10, 10, 10, sid,
        stabilize=2, out_dir=str(OUT), progress=P,
    ))
    prev_me = unwrap(prev_me_u)
    out_me = Path(s.active.output_path)
    unf_files = list(OUT.glob("*_senza_filtro*"))
    check("Export Alpha rifinito MatAnyone-E (r=2): _mask.mov, anteprima e nessuna copia _senza_filtro",
          out_me.exists() and "_mask" in out_me.stem and not unf_files and Path(prev_me).exists(),
          f"{out_me.name} | {s.active.detail}")

    # EXPORT Alpha rifinito MatAnyone 2 (720p)
    prev_m2_u, _, _, _, _ = run_all(app.ui_run_refine(
        "matanyone2", "720", 10, 10, 10, sid,
        stabilize=0, out_dir=str(OUT), progress=P,
    ))
    prev_m2 = unwrap(prev_m2_u)
    out_m2 = Path(s.active.output_path)
    check("Export Alpha rifinito MatAnyone 2 (720p, r=0): file e anteprima",
          out_m2.exists() and Path(prev_m2).exists(),
          f"{out_m2.name} | {s.active.detail}")
    app.ui_clear_queue(sid)

    # --- 2. Clip singola (keyframe multipli + sostituzione + preesistenza _sam/_mask) e Batch in 04 // EXPORT ---
    shutil.rmtree(Q_IN, ignore_errors=True)
    shutil.rmtree(Q_OUT, ignore_errors=True)
    clip_a = Q_IN / "clip_a.mp4"
    clip_b = Q_IN / "clip_b.mp4"
    make_short_clip(VIDEO, clip_a, frames=16)
    make_short_clip(VIDEO, clip_b, frames=16)
    (Q_IN / "clip_a_matte_MAE.mov").write_bytes(b"fake-old-output")   # ignorato dallo scan cartella

    # Drop di 1 singolo file -> apre nel viewer (01 // IMPORT)
    d1 = app.ui_receive_drop(json.dumps({"paths": [str(clip_a)], "target": "auto"}), "person", 0.5, None, progress=P)
    qsid = d1[0]
    qs = app.SESSIONS[qsid]
    check("drop 1 singolo file: apre clip_a nel viewer e lascia vuoto il Batch",
          qs.active is not None and qs.active.name == "clip_a.mp4" and len(qs.queue) == 1 and len(qs.batch) == 0,
          f"active={qs.active.name if qs.active else None} batch={len(qs.batch)}")

    # Keyframe multipli su clip_a (f8 + f14), salto e export Roto SAM con 2 KF
    app.ui_frame(8, "person", 0.5, qsid)
    ys_a, xs_a = np.nonzero(qs.editor.instances[0].mask)
    ka = len(ys_a) // 2
    app.ui_click("remove", qsid, sel(xs_a[ka], ys_a[ka]))
    area_a_edited = area(qsid)
    app.ui_frame(14, "person", 0.5, qsid)
    app.ui_kf_add(qsid)
    _, _, kf_jump_dd, _ = app.ui_kf_jump(8, "person", 0.5, qsid)
    check("keyframe multipli: salva f8+f14 e ripristina f8 esatto al salto",
          sorted(qs.active.keyframes) == [8, 14] and qs.frame == 8 and area(qsid) == area_a_edited and
          getattr(kf_jump_dd, "value", 8) == 8,   # ui_kf_jump ora restituisce l'HTML keyframe, non il dropdown
          f"kfs={sorted(qs.active.keyframes)} area={area(qsid)}=={area_a_edited}")

    sam_prev_u, qbtn1, _, _, _ = run_all(app.ui_run_sam(qsid, progress=P))
    sam_prev = unwrap(sam_prev_u)
    sam_a = Q_IN / "clip_a_sam.mov"
    check("Export Roto SAM clip_a (2 KF): crea clip_a_sam.mov accanto al sorgente e sblocca Alpha rifinito",
          qs.active.status == "completata" and sam_a.exists() and count_frames(sam_a) == 16 and
          "2 KF" in qs.active.detail and qbtn1.get("interactive") is True and
          sam_prev is not None and Path(sam_prev).exists(),
          f"{qs.active.detail}")

    # Rimuovi keyframe f8 -> resta solo f14
    app.ui_kf_del(8, qsid)
    check("ui_kf_del: rimuove f8 lasciando f14", sorted(qs.active.keyframes) == [14], str(sorted(qs.active.keyframes)))

    # Drop di una cartella (Q_IN) -> accoda clip_a e clip_b nel Batch di 04 // EXPORT SENZA toccare il viewer!
    d_dir = app.ui_receive_drop(json.dumps({"paths": [str(Q_IN)], "target": "auto"}), "person", 0.5, qsid, progress=P)
    b_html_0, b_run_0, b_clr_0 = d_dir[9:12]
    check("drop cartella -> accoda 2 clip nel Batch di 04 EXPORT (ignora _sam/_matte_MAE) senza toccare il viewer",
          qs.active.name == "clip_a.mp4" and [i.name for i in qs.batch] == ["clip_a.mp4", "clip_b.mp4"] and
          b_run_0.get("value") == "Avvia batch (2)" and b_run_0.get("interactive") is True and
          b_clr_0.get("interactive") is True and "clip_b.mp4" in b_html_0,
          f"batch={[i.name for i in qs.batch]} btn={b_run_0.get('value')}")

    # Drop di un nuovo singolo file (clip_b) -> sostituisce clip_a nel viewer SENZA svuotare il Batch!
    app.ui_receive_drop(json.dumps({"paths": [str(clip_b)], "target": "auto"}), "person", 0.5, qsid, progress=P)
    check("drop 1 altro file sostituisce la clip nel viewer preservando il Batch",
          qs.active.name == "clip_b.mp4" and len(qs.queue) == 1 and len(qs.batch) == 2,
          f"active={qs.active.name} batch={len(qs.batch)}")

    # Avvia batch con ViTMatte (usa 02 MASK + 03 REFINE -> sam3_vitmatte) -> clip_a_mask.mov e clip_b_mask.mov accanto ai sorgenti!
    b_html_1, b_run_1, _ = run_all(app.ui_run_batch(
        "person", 0.5, 0, "vitmatte", "native", 4, 3, 3, 1, qsid, progress=P,
    ))
    in_files = sorted(p.name for p in Q_IN.iterdir())
    check("Avvia batch (02 MASK + 03 REFINE ViTMatte): genera _mask.mov accanto ai sorgenti (cartella pulita)",
          all(it.status == "completata" for it in qs.batch) and
          (Q_IN / "clip_a_mask.mov").exists() and (Q_IN / "clip_b_mask.mov").exists() and
          count_frames(Q_IN / "clip_a_mask.mov") == 16 and count_frames(Q_IN / "clip_b_mask.mov") == 16 and
          in_files == ["clip_a.mp4", "clip_a_mask.mov", "clip_a_matte_MAE.mov", "clip_a_sam.mov",
                       "clip_b.mp4", "clip_b_mask.mov"] and
          "✅ 2" in b_html_1 and b_run_1.get("interactive") is True,
          f"Q_IN={in_files}")
    check("scan cartella ignora sia *_sam.mov sia *_mask.mov",
          [p.name for p in app.parse_input_paths(str(Q_IN), None)] == ["clip_a.mp4", "clip_b.mp4"])

    # Versioning automatico nel batch con MatAnyone-E -> crea clip_a_mask_v002.mov e clip_b_mask_v002.mov
    run_all(app.ui_run_batch(
        "person", 0.5, 0, "matanyone_e", "native", 4, 10, 10, 0, qsid, progress=P,
    ))
    check("Batch con MatAnyone-E + versioning automatico: crea _mask_v002.mov senza sovrascrivere",
          all(it.status == "completata" for it in qs.batch) and
          (Q_IN / "clip_a_mask_v002.mov").exists() and (Q_IN / "clip_b_mask_v002.mov").exists())

    # Svuota batch -> lista vuota ma clip_b resta aperta nel viewer!
    b_html_e, b_run_e, b_clr_e = app.ui_batch_clear(qsid)
    check("Svuota batch (✕) azzera il Batch senza toccare il viewer",
          len(qs.batch) == 0 and qs.active.name == "clip_b.mp4" and
          b_run_e.get("interactive") is False and b_clr_e.get("interactive") is False and "Nessun file" in b_html_e)

    # Drop di 1 file direttamente sopra 04 // EXPORT (target='export') -> va nel Batch senza cambiare viewer!
    app.ui_receive_drop(json.dumps({"paths": [str(clip_a)], "target": "export"}), "person", 0.5, qsid, progress=P)
    check("drop 1 file sopra 04 EXPORT (target='export') -> aggiunge al Batch senza cambiare viewer",
          qs.active.name == "clip_b.mp4" and [i.name for i in qs.batch] == ["clip_a.mp4"],
          f"active={qs.active.name} batch={[i.name for i in qs.batch]}")

    # Ricarica clip_a (che ha già clip_a_sam.mov e clip_a_mask.mov accanto) -> Alpha rifinito subito sbloccato!
    reload_res = app.ui_load(str(clip_a), "person", 0.5, None, progress=P)
    rsid = reload_res[0]
    rbtn, _, _ = reload_res[-3:]
    rs = app.SESSIONS[rsid]
    check("ricarica clip con _sam.mov e _mask.mov preesistenti: Alpha rifinito subito sbloccato",
          rbtn.get("interactive") is True and rs.active.sam_path and Path(rs.active.sam_path).exists() and
          rs.active.refine_path and Path(rs.active.refine_path).exists(),
          str(rbtn))
    app.ui_clear_queue(rsid)

    # Resilienza errori nel Batch: prompt impossibile su clip_a? No, usiamo un file corrotto + clip_b valido!
    app.ui_batch_clear(qsid)
    clip_bad = Q_IN / "clip_corrupt.mp4"
    # Crea clip con frame completamente nero (SAM 3 'person' non trova nessuno -> errore isolato!) + clip_b valida
    subprocess.run([
        FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=0.4:r=24",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip_bad),
    ], check=True)
    app.ui_batch_add_paths([str(clip_bad), str(clip_b)], qsid)
    run_all(app.ui_run_batch(
        "person", 0.5, 0, "vitmatte", "native", 4, 3, 3, 0, qsid, out_dir=str(Q_OUT / "err_test"), progress=P,
    ))
    check("Batch resilienza errori: clip senza soggetti fallisce isolata, clip_b completa",
          qs.batch[0].status == "errore" and qs.batch[1].status == "completata" and
          (Q_OUT / "err_test" / "clip_b_mask.mov").exists(),
          f"{[(i.name, i.status, i.detail[:40]) for i in qs.batch]}")

    app.ui_clear_queue(qsid)
    check("ui_clear_queue pulisce viewer e batch", len(qs.queue) == 0 and len(qs.batch) == 0)

    ok = sum(r[1] for r in results)
    print(f"\n{ok}/{len(results)} controlli superati", flush=True)
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
