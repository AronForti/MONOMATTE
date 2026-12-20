"""Verifica il range del matte ProRes 422 HQ: PNG 16 bit (0 / 50% / 100% / rampa) -> .mov -> decodifica.
Uso: .venv\\Scripts\\python.exe tests\\test_prores_range.py
"""
import subprocess
from pathlib import Path

import cv2
import numpy as np

OUT = Path(__file__).resolve().parent / "out" / "prores_range"
OUT.mkdir(parents=True, exist_ok=True)
W, H = 256, 64


def make_frames(tv_codes=False):
    """tv_codes=True: il PNG contiene gia' il codice 10 bit in range video (64..940) spostato di 6 bit."""
    vals = [0, 32768, 65535]
    for i, v in enumerate(vals):
        a = np.full((H, W), v / 65535.0)
        a[:, : W // 2] = np.linspace(0, 1, W // 2)[None, :]
        if tv_codes:
            img = (np.round(64 + a * 876).astype(np.uint16) << 6)
        else:
            img = np.round(a * 65535).astype(np.uint16)
        ok, buf = cv2.imencode(".png", img)
        assert ok
        (OUT / f"{i:06d}.png").write_bytes(buf.tobytes())
    return vals


def encode(vf, name, extra=None, codec="prores_ks"):
    out = OUT / name
    cmd = ["ffmpeg", "-v", "error", "-y", "-framerate", "25", "-start_number", "0", "-i", str(OUT / "%06d.png")]
    if vf:
        cmd += ["-vf", vf]
    cmd += ["-c:v", codec, "-profile:v", "3", "-vendor", "apl0", "-pix_fmt", "yuv422p10le"] + (extra or []) + [
            "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return out


def decode_y10(path):
    """Legge il canale Y grezzo (yuv422p10le) senza conversioni: valori codice 10 bit."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "yuv422p10le", "-"],
                       capture_output=True)
    assert r.returncode == 0, r.stderr
    frame_bytes = W * H * 2 * 2  # Y + U/2 + V/2, 2 byte
    data = np.frombuffer(r.stdout, np.uint16)
    ys = []
    for i in range(len(r.stdout) // frame_bytes):
        ys.append(data[i * frame_bytes // 2: i * frame_bytes // 2 + W * H].reshape(H, W))
    return ys


def decode_gray16(path):
    """Decodifica come farebbe un compositing (range TV -> pieno) in gray16."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray16le", "-"],
                       capture_output=True)
    assert r.returncode == 0, r.stderr
    data = np.frombuffer(r.stdout, np.uint16).reshape(-1, H, W)
    return data


def encode_pipe(name):
    """Frame passati gia' come yuv422p10le (Y = codice video 64..940, croma 512): nessuna conversione swscale."""
    out = OUT / name
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "yuv422p10le", "-s", f"{W}x{H}",
           "-framerate", "25", "-color_range", "tv", "-i", "-",
           "-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0", "-pix_fmt", "yuv422p10le",
           "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", str(out)]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    chroma = np.full((H, W // 2), 512, np.uint16).tobytes()
    for v in [0, 32768, 65535]:
        a = np.full((H, W), v / 65535.0)
        a[:, : W // 2] = np.linspace(0, 1, W // 2)[None, :]
        y = np.round(64 + a * 876).astype(np.uint16)
        p.stdin.write(y.tobytes() + chroma + chroma)
    p.stdin.close()
    assert p.wait() == 0, p.stderr.read()
    return out


def main():
    out = encode_pipe("pipe_yuv.mov")
    ys, g = decode_y10(out), decode_gray16(out)
    print("== pipe_yuv.mov (rawvideo yuv422p10le, codici calcolati in Python)")
    for i, v in enumerate([0, 32768, 65535]):
        print(f"  ingresso {v:5d}: Y10 piatto={int(np.median(ys[i][:, W // 2:])):4d} "
              f"rampa min/max={int(ys[i][:, :W // 2].min())}/{int(ys[i][:, :W // 2].max())} | "
              f"gray16 decodificato={int(np.median(g[i][:, W // 2:])):5d}")
    variants = [
        (False, None, "default.mov", None, "prores_ks"),
        (True, "scale=in_range=tv:out_range=tv", "tvcodes_scale.mov", None, "prores_ks"),
    ]
    for tv, vf, name, extra, codec in variants:
        vals = make_frames(tv_codes=tv)
        out = encode(vf, name, extra, codec)
        ys = decode_y10(out)
        g = decode_gray16(out)
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                "stream=codec_name,profile,pix_fmt,color_range,color_space", "-of", "csv=p=0", str(out)],
                               capture_output=True, text=True).stdout.strip()
        print(f"== {name} ({vf}) -> {probe}")
        for i, v in enumerate(vals):
            print(f"  ingresso {v:5d}: Y10 piatto={int(np.median(ys[i][:, W // 2:])):4d} "
                  f"rampa min/max={int(ys[i][:, :W // 2].min())}/{int(ys[i][:, :W // 2].max())} | "
                  f"gray16 decodificato={int(np.median(g[i][:, W // 2:])):5d}")


if __name__ == "__main__":
    main()
