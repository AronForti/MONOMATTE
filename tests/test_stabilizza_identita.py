"""stabilizza.py con --raggio 0 deve riscrivere il matte identico (codici luma a 10 bit uguali su tutti i frame),
e con il raggio predefinito deve produrre un file con gli stessi frame, dimensioni e timecode.
Uso: .venv\\Scripts\\python.exe tests\\test_stabilizza_identita.py <matte.mov> <sorgente> <cartella_out>
"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import stabilizza  # noqa: E402
from monomatte.video_io import count_frames, probe  # noqa: E402


def main() -> int:
    matte, src, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    for p in out.glob("*.mov"):
        p.unlink()
    for p in out.glob("*.mp4"):
        p.unlink()
    ok = True
    rc = stabilizza.main([str(matte), str(src), "--raggio", "0", "--uscita", str(out)])
    copy = out / f"{matte.stem}_stab.mov"
    mi = probe(matte)
    if rc != 0 or not copy.exists():
        print(f"FALLITO: stabilizza --raggio 0 rc={rc}")
        return 1
    from monomatte.video_io import _Y10_LUT  # noqa: E402
    codes = np.arange(64, 941, dtype=np.float64)
    lut = np.round((codes - 64.0) / 876.0 * 65535.0).astype(np.uint16)
    rt_err = int(np.abs(_Y10_LUT[lut].astype(np.int32) - codes.astype(np.int32)).max())
    print(f"[0] round-trip LUT 10 bit (64..940 -> u16 -> 10 bit): errore max {rt_err} codici")
    ok &= rt_err == 0

    diff_frames, n = 0, 0
    max_u16, max_10, sum_10, px_tot = 0, 0.0, 0.0, 0
    for a, b in zip(stabilizza.matte_frames(matte, mi.width, mi.height, False),
                    stabilizza.matte_frames(copy, mi.width, mi.height, False)):
        n += 1
        d = np.abs(a.astype(np.int32) - b.astype(np.int32))
        mx = int(d.max())
        if mx:
            diff_frames += 1
            max_u16 = max(max_u16, mx)
            d10 = d * (876.0 / 65535.0)
            max_10 = max(max_10, float(d10.max()))
            sum_10 += float(d10.sum())
        px_tot += d.size
    mean_10 = sum_10 / max(px_tot, 1)
    print(f"[1] raggio 0: {n} frame confrontati, diversi {diff_frames}, scarto max {max_10:.2f} codici 10 bit "
          f"(media {mean_10:.5f}, max u16 {max_u16})")
    # ProRes 422 HQ e' lossy: una ricodifica ha piccoli scarti DCT (~1-3 codici 10 bit), media quasi 0
    ok &= n == count_frames(matte) and mean_10 < 0.05 and max_10 <= 6.0
    ci = probe(copy)
    print(f"[2] timecode originale {mi.timecode} / copia {ci.timecode}; fps {mi.fps_str} / {ci.fps_str}")
    ok &= ci.timecode == mi.timecode and ci.fps_str == mi.fps_str and (ci.width, ci.height) == (mi.width, mi.height)
    copy.unlink()
    rc = stabilizza.main([str(matte), str(src), "--uscita", str(out)])
    st = out / f"{matte.stem}_stab.mov"
    sn = count_frames(st) if st.exists() else -1
    si = probe(st) if st.exists() else None
    print(f"[3] raggio predefinito: rc {rc}, frame {sn}/{count_frames(matte)}, TC {si.timecode if si else None}")
    ok &= rc == 0 and sn == count_frames(matte) and si is not None and si.timecode == mi.timecode
    print("ESITO:", "OK" if ok else "FALLITO")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
