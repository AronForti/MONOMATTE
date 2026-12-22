"""Verifica che il pulsante vista «Trimap» compaia solo con i motori che usano un trimap."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app  # noqa: E402

fails = 0


def check(name, ok):
    global fails
    print(("OK   " if ok else "FAIL ") + name)
    fails += 0 if ok else 1


for eng, _ in [(v, l) for l, v in app.ENGINE_CHOICES]:
    box, vm = app.ui_trimap_visibility(eng, None)
    vals = [v for _, v in vm["choices"]]
    want = eng in app._TRIMAP_ENGINES
    check(f"{eng}: banda adattiva visibile={want}", box["visible"] == want)
    check(f"{eng}: pulsante Trimap presente={want}", ("trimap" in vals) == want)
    check(f"{eng}: nessun reset vista senza sessione", "value" not in vm)


class _S:
    view_mode = "trimap"


app.SESSIONS["__t"] = _S()
_, vm = app.ui_trimap_visibility("matanyone_e", "__t")
check("vista Trimap attiva + motore senza trimap -> Mask", vm.get("value") == "mask"
      and app.SESSIONS["__t"].view_mode == "mask")
app.SESSIONS["__t"].view_mode = "trimap"
_, vm = app.ui_trimap_visibility("vitmatte", "__t")
check("vista Trimap mantenuta con ViTMatte", "value" not in vm and app.SESSIONS["__t"].view_mode == "trimap")
del app.SESSIONS["__t"]

print(f"\n{'FALLITI ' + str(fails) if fails else 'TUTTI OK'}")
sys.exit(1 if fails else 0)
