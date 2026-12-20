"""Test dei metadati visualizzati nella card 01 // IMPORT (Durata, Codec ProRes, Container)."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from monomatte import video_io  # noqa: E402


def main() -> int:
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))
        print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f" -> {detail}" if detail else ""))

    # 1. format_duration senza parentesi
    d1, d2 = video_io.format_duration(4.0), video_io.format_duration(85.5)
    check("format_duration senza parentesi", d1 == "00:04.00" and d2 == "01:25.50", f"{d1!r}, {d2!r}")

    # 2. _container_label solo estensione
    c_cases = [
        (Path("clip.mov"), {"format_name": "mov,mp4,m4a,3gp,3g2,mj2"}, "MOV"),
        (Path("clip.mp4"), {"format_name": "mov,mp4,m4a,3gp,3g2,mj2"}, "MP4"),
        (Path("clip.mkv"), {"format_name": "matroska,webm"}, "MKV"),
        (Path("clip.mxf"), {"format_name": "mxf"}, "MXF"),
        (Path("clip.m2ts"), {"format_name": "mpegts"}, "M2TS"),
        (Path("clip_no_ext"), {"format_name": "matroska,webm"}, "MKV"),
        (Path("clip_no_ext"), {"format_name": "mpegts"}, "TS"),
    ]
    c_ok = all(video_io._container_label(p, f) == exp for p, f, exp in c_cases)
    check("_container_label solo estensione", c_ok, str([(p.name, video_io._container_label(p, f)) for p, f, _ in c_cases]))

    # 3. _codec_label ProRes e altri codec
    k_cases = [
        (("prores", "Proxy", "apco"), "ProRes 422 Proxy"),
        (("prores", "LT", "apcs"), "ProRes 422 LT"),
        (("prores", "Standard", "apcn"), "ProRes 422"),
        (("prores", "HQ", "apch"), "ProRes 422 HQ"),
        (("prores", "4444", "ap4h"), "ProRes 4444"),
        (("prores", "4444 XQ", "ap4x"), "ProRes 4444 XQ"),
        (("prores", "", "apch"), "ProRes 422 HQ"),
        (("prores", "", "apcn"), "ProRes 422"),
        (("prores", "unknown", ""), "ProRes"),
        (("h264", "High", "avc1"), "h264"),
        (("hevc", "Main 10", "hvc1"), "hevc"),
    ]
    k_ok = all(video_io._codec_label(*args) == exp for args, exp in k_cases)
    check("_codec_label profili ProRes e non-ProRes", k_ok,
          str([(a, video_io._codec_label(*a)) for a, e in k_cases if video_io._codec_label(*a) != e]))

    # 4. probe reale + _import_info_html su ProRes .mov
    from test_media import media_path
    mov_path = media_path("prores") or next(iter(sorted((ROOT / "output").glob("*_matte_MAE.mov"))),
                                           ROOT / "output" / "nessun_matte_prores.mov")
    if mov_path.is_file():
        info_mov = video_io.probe(mov_path)
        s_mov = SimpleNamespace(
            active=SimpleNamespace(path=str(mov_path), name=mov_path.name, info=info_mov),
            proxy=SimpleNamespace(count=info_mov.frames_est),
        )
        html_mov = app._import_info_html(s_mov)
        dur_mov = info_mov.duration_str(info_mov.frames_est)
        check("probe reale ProRes .mov",
              info_mov.codec_display == "ProRes 422 HQ" and info_mov.container == "MOV" and "(" not in dur_mov,
              f"codec={info_mov.codec_display!r} container={info_mov.container!r} dur={dur_mov!r}")
        check("HTML card 01 // IMPORT per ProRes .mov",
              "ProRes 422 HQ" in html_mov and ">MOV<" in html_mov and
              "yuv" not in html_mov.lower() and "QuickTime" not in html_mov and "(" not in html_mov,
              f"dur={dur_mov!r}")
    else:
        check("probe reale ProRes .mov", False, f"File mancante: {mov_path}")

    # 5. probe reale + _import_info_html su H.264 .mp4
    mp4_path = ROOT / "third_party" / "MatAnyone-E" / "inputs" / "video" / "test-sample2.mp4"
    if mp4_path.is_file():
        info_mp4 = video_io.probe(mp4_path)
        s_mp4 = SimpleNamespace(
            active=SimpleNamespace(path=str(mp4_path), name=mp4_path.name, info=info_mp4),
            proxy=SimpleNamespace(count=96),
        )
        html_mp4 = app._import_info_html(s_mp4)
        dur_mp4 = info_mp4.duration_str(96)
        check("probe reale H.264 .mp4",
              info_mp4.codec_display == "h264" and info_mp4.container == "MP4" and dur_mp4 == "00:04.00",
              f"codec={info_mp4.codec_display!r} container={info_mp4.container!r} dur={dur_mp4!r}")
        check("HTML card 01 // IMPORT per H.264 .mp4",
              ">h264<" in html_mp4 and ">MP4<" in html_mp4 and ">00:04.00<" in html_mp4 and
              "yuv" not in html_mp4.lower() and "(" not in html_mp4,
              f"dur={dur_mp4!r}")
    else:
        check("probe reale H.264 .mp4", False, f"File mancante: {mp4_path}")

    passed = sum(ok for _, ok, _ in checks)
    print(f"\n{passed}/{len(checks)} controlli superati")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
