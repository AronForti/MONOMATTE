"""Collaudo headless del tasto "Traccia Roto SAM": tracking in cache -> sblocca Alpha rifinito ->
export _sam.mov per copia (senza ricalcolo) -> modifica maschera invalida la cache.
Uso: .venv\\Scripts\\python.exe tests\\test_track_sam.py
"""
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app  # noqa: E402
from monomatte.config import CFG  # noqa: E402
from monomatte.video_io import count_frames  # noqa: E402

VIDEO = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
OUT = ROOT / "tests" / "out" / "track_sam"
P = lambda *a, **k: None  # noqa: E731
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(f"[{'OK ' if cond else 'KO '}] {name} {detail}", flush=True)


def run_all(gen):
    last = None
    for x in gen:
        last = x
    return last


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    tracks = Path(CFG["work_dir"]) / "tracks"
    beside_before = set(VIDEO.parent.glob(f"{VIDEO.stem}_sam*.mov"))

    demo = app.build_ui()
    ids = {getattr(b, "elem_id", None) for b in demo.blocks.values()}
    check("UI: tasto hm-track-btn e hm-sam-btn presenti", {"hm-track-btn", "hm-sam-btn"} <= ids)

    def ancestors(eid):
        b = next(b for b in demo.blocks.values() if getattr(b, "elem_id", None) == eid)
        out = []
        while getattr(b, "parent", None) is not None:
            b = b.parent
            out.append(getattr(b, "elem_id", None))
        return out
    check("UI: Traccia Roto SAM sta in 02 // MASK, Esporta Roto SAM in 04 // EXPORT",
          "hm-sec-mask" in ancestors("hm-track-btn") and "hm-sec-export" not in ancestors("hm-track-btn") and
          "hm-sec-export" in ancestors("hm-sam-btn"),
          f"track={ancestors('hm-track-btn')[:2]} sam={ancestors('hm-sam-btn')[:2]}")

    res = app.ui_load(str(VIDEO), "person", 0.5, None, progress=P)
    sid = res[0]
    s = app.SESSIONS[sid]
    check("load: Alpha rifinito bloccato", res[-3].get("interactive") is False, str(res[-3]))

    t0 = time.time()
    _, btn, _, vm, _ = run_all(app.ui_track_sam(sid, progress=P))
    t_track = time.time() - t0
    it = s.active
    sp = Path(it.sam_path) if it.sam_path else None
    check("Traccia: _sam in cache tracks, 96 frame, Alpha rifinito sbloccato, vista Mask",
          sp is not None and sp.parent == tracks and sp.exists() and count_frames(sp) == 96 and
          btn.get("interactive") is True and vm.get("value") == "mask" and it.sam_tracked and not it.sam_dirty,
          f"{sp} {t_track:.1f}s | {it.detail}")
    beside_after = set(VIDEO.parent.glob(f"{VIDEO.stem}_sam*.mov"))
    check("Traccia: nessun file scritto accanto al sorgente", beside_after == beside_before)

    t0 = time.time()
    run_all(app.ui_run_sam(sid, out_dir=str(OUT), progress=P))
    t_exp = time.time() - t0
    ep = Path(it.sam_path)
    check("Esporta dopo Traccia: copia senza ricalcolo, cache rimossa",
          ep.parent == OUT and ep.exists() and count_frames(ep) == 96 and not sp.exists() and
          not it.sam_tracked and "senza ricalcolo" in it.detail and t_exp < 5,
          f"{ep.name} {t_exp:.2f}s | {it.detail}")

    # Ritraccia, poi modifica (mark edited) -> l'export deve ricalcolare
    run_all(app.ui_track_sam(sid, progress=P))
    sp2 = Path(it.sam_path)
    app._mark_edited(s)
    run_all(app.ui_run_sam(sid, out_dir=str(OUT), progress=P))
    ep2 = Path(it.sam_path)
    check("Modifica dopo Traccia: export ricalcola (non copia) e scrive _v002",
          ep2.parent == OUT and ep2.exists() and "senza ricalcolo" not in it.detail and "_v002" in ep2.stem,
          f"{ep2.name} | {it.detail}")
    sp2.unlink(missing_ok=True)

    # Alpha rifinito partendo dal solo tracking (nuova clip, nessun export SAM)
    res = app.ui_load(str(VIDEO), "person", 0.5, None, progress=P)
    sid2 = res[0]
    s2 = app.SESSIONS[sid2]
    run_all(app.ui_track_sam(sid2, progress=P))
    run_all(app.ui_run_refine("vitmatte", "native", 10, 3, 3, sid2, out_dir=str(OUT), progress=P))
    rp = Path(s2.active.refine_path) if s2.active.refine_path else None
    check("Alpha rifinito ViTMatte dal solo tracking: _mask.mov 96 frame",
          rp is not None and rp.exists() and count_frames(rp) == 96, f"{rp}")

    ok = sum(1 for _, c in results if c)
    print(f"\n{ok}/{len(results)} OK")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
