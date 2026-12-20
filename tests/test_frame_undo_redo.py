"""Test unitario dello stack undo/redo per frame (maschera + keyframe) e del payload timeline."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from monomatte.segment import Instance, MaskEditor  # noqa: E402


def make_session():
    h, w = 64, 64
    ed = MaskEditor((h, w), gap=0)
    m = np.zeros((h, w), bool)
    m[10:30, 10:30] = True
    inst = Instance(mask=m, box=(10, 10, 30, 30), score=0.9, points=[(20, 20, 1)], selected=True, manual=False)
    ed.set_instances([inst])
    it = app.QueueItem(
        id="t1",
        path=str(ROOT / "dummy.mp4"),
        info=SimpleNamespace(fps=24, width=w, height=h),
        editor=ed,
        editor_frame=0,
    )
    proxy = SimpleNamespace(count=20, height=h, width=w, frames=np.zeros((20, h, w, 3), np.uint8))
    sid = "test_undo_redo_sid"
    s = app.Session(sid)
    s.queue = [it]
    s.active_id = it.id
    s.proxy = proxy
    s.frame = 0
    s.view_mode = "mask"
    app.SESSIONS[sid] = s
    return sid, s, it


def parse_kf(html_str: str) -> dict:
    m = re.search(r"data-kf='([^']+)'", html_str)
    assert m, f"data-kf mancante in {html_str!r}"
    import html as _html
    return json.loads(_html.unescape(m.group(1)))


def main() -> int:
    sid, s, it = make_session()
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))
        print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f" -> {detail}" if detail else ""))

    try:
        # 1. Payload iniziale senza KF
        p0 = parse_kf(app._kf_dropdown(s))
        check("payload iniziale senza KF", p0["kfs"] == [] and p0["count"] == 20 and p0["fps"] == 24.0, str(p0))

        # 2. + KF aggiunge f0 e undo/redo lo rimuove/ripristina
        p_add = parse_kf(app.ui_kf_add(sid))
        check("+ KF salva f0", p_add["kfs"] == [0] and p_add["can_undo"] is True and p_add["can_redo"] is False, str(p_add))

        _, _, h_un = app.ui_undo(sid)
        p_un = parse_kf(h_un)
        check("undo dopo + KF rimuove f0", p_un["kfs"] == [] and p_un["can_redo"] is True, str(p_un))

        _, _, h_re = app.ui_redo(sid)
        p_re = parse_kf(h_re)
        check("redo dopo undo ripristina f0", p_re["kfs"] == [0] and p_re["can_undo"] is True, str(p_re))

        # 3. ✕ sul frame corrente rimuove f0 e undo/redo lo ripristina/rimuove
        p_del = parse_kf(app.ui_kf_del_current(sid))
        check("ui_kf_del_current rimuove f0", p_del["kfs"] == [] and p_del["can_undo"] is True, str(p_del))

        _, _, h_un2 = app.ui_undo(sid)
        p_un2 = parse_kf(h_un2)
        check("undo dopo ✕ ripristina f0", p_un2["kfs"] == [0], str(p_un2))

        # 4. Cancella tutto -> undo -> redo
        area0 = int(s.editor.final_mask().sum())
        _, _, h_rst = app.ui_reset(sid)
        area_rst = int(s.editor.final_mask().sum())
        p_rst = parse_kf(h_rst)
        check("Cancella tutto svuota maschera e KF f0", area_rst == 0 and p_rst["kfs"] == [], f"area={area_rst} {p_rst}")

        _, _, h_u3 = app.ui_undo(sid)
        area_u3 = int(s.editor.final_mask().sum())
        p_u3 = parse_kf(h_u3)
        check("undo dopo Cancella tutto ripristina maschera e KF f0", area_u3 == area0 and p_u3["kfs"] == [0], f"area={area_u3} {p_u3}")

        _, _, h_r3 = app.ui_redo(sid)
        area_r3 = int(s.editor.final_mask().sum())
        p_r3 = parse_kf(h_r3)
        check("redo dopo undo riapplica Cancella tutto", area_r3 == 0 and p_r3["kfs"] == [], f"area={area_r3} {p_r3}")

        # 5. Isolamento stack undo/redo tra frame diversi
        app.ui_undo(sid)  # ripristina f0
        s.frame = 5
        it.editor_frame = 5
        p_f5 = parse_kf(app._kf_dropdown(s))
        check("stack undo/redo isolato per frame", p_f5["can_undo"] is False and p_f5["can_redo"] is False, str(p_f5))

        # 6. Firma retrocompatibile ui_kf_del(kf_val, sid)
        s.frame = 0
        it.editor_frame = 0
        p_del_compat = parse_kf(app.ui_kf_del(0, sid))
        check("ui_kf_del(0, sid) retrocompatibile", p_del_compat["kfs"] == [], str(p_del_compat))

    finally:
        app.SESSIONS.pop(sid, None)

    ok = sum(r[1] for r in checks)
    print(f"\n{ok}/{len(checks)} controlli superati")
    return 0 if ok == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
