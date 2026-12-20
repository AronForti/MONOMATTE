"""Controlla un matte esportato: formato, numero di frame, livelli (0 / 65535) e contact sheet visivo.
Uso: .venv\\Scripts\\python.exe tests\\check_output.py <matte.mov> [video_sorgente]
"""
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np


def ffprobe(path):
    # nb_read_frames = frame realmente decodificati (le edit list possono scartare pacchetti)
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                        "stream=codec_name,profile,pix_fmt,width,height,r_frame_rate,color_range,color_space,"
                        "color_primaries,color_transfer,nb_read_frames:stream_tags=timecode",
                        "-of", "json", str(path)], capture_output=True, text=True, check=True)
    return json.loads(r.stdout)["streams"][0]


def decode_gray16(path, w, h):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray16le", "-"],
                       capture_output=True, check=True)
    return np.frombuffer(r.stdout, np.uint16).reshape(-1, h, w)


def main():
    mov = Path(sys.argv[1])
    s = ffprobe(mov)
    print("[probe]", {k: s.get(k) for k in ("codec_name", "profile", "pix_fmt", "width", "height", "r_frame_rate",
                                            "color_range", "color_space", "nb_read_frames")},
          "TC", (s.get("tags") or {}).get("timecode"))
    if len(sys.argv) > 2:
        src = ffprobe(Path(sys.argv[2]))
        same = (src["width"], src["height"], src["r_frame_rate"], src["nb_read_frames"]) == \
               (s["width"], s["height"], s["r_frame_rate"], s["nb_read_frames"])
        print(f"[confronto] sorgente {src['width']}x{src['height']} {src['r_frame_rate']} {src['nb_read_frames']} frame"
              f" -> {'IDENTICI' if same else 'DIVERSI'}")
    w, h = int(s["width"]), int(s["height"])
    a = decode_gray16(mov, w, h)
    n = len(a)
    soft = ((a > 655) & (a < 64880)).mean()
    print(f"[livelli] {n} frame decodificati, min {a.min()} max {a.max()}, "
          f"pixel a 0: {(a == 0).mean():.3f}, a 65535: {(a == 65535).mean():.3f}, semitrasparenti: {soft:.4f}")
    idx = [0, n // 3, 2 * n // 3, n - 1]
    tiles = [cv2.resize((a[i] >> 8).astype(np.uint8), (480, int(480 * h / w))) for i in idx]
    sheet = np.hstack(tiles)
    out = mov.with_name(mov.stem + "_check.png")
    ok, buf = cv2.imencode(".png", sheet)
    buf.tofile(str(out))
    print(f"[sheet] frame {idx} -> {out}")


if __name__ == "__main__":
    main()
