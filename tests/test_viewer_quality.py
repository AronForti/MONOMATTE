"""Verifica il proxy UHD e i pixel inviati da Gradio al viewer, senza caricare SAM."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
from monomatte.config import DEFAULTS
from monomatte.video_io import FFMPEG, probe, proxy_size


class ViewerQuality(unittest.TestCase):
    def test_sizes(self):
        side = DEFAULTS["proxy_max_side"]
        self.assertEqual(proxy_size(2160, 3840, side), (1080, 1920))
        self.assertEqual(proxy_size(960, 540, side), (960, 540))
        self.assertEqual(proxy_size(3840, 2160, 1280), (1280, 720))

    def test_uhd_viewer(self):
        out = ROOT / "tests" / "out"
        out.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out) as tmp, patch.dict(
            app.CFG, work_dir=tmp, proxy_max_side=DEFAULTS["proxy_max_side"]
        ):
            video = Path(tmp) / "uhd.mkv"
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=3840x2160:rate=25", "-frames:v", "4",
                            "-c:v", "ffv1", str(video)], check=True)
            ui = app.build_ui()
            viewer = next(b for b in ui.blocks.values() if getattr(b, "elem_id", None) == "hm-frame")
            viewer.GRADIO_CACHE = tmp
            s = app.Session()
            item = app.QueueItem("uhd", str(video), probe(video))
            s.queue.append(item)
            s.active_id = item.id
            s.view_mode = "original"
            with patch.dict(app.SESSIONS, {s.sid: s}), patch.object(app, "_sync_frame_editor"):
                try:
                    s.proxy = app._open_proxy(s, item)
                    self.assertEqual(s.proxy.frames.shape, (4, 1080, 1920, 3))
                    for idx in (0, 3, 1, 2):
                        rgb = app.ui_frame(idx, "person", 0.5, s.sid)[0]
                        with Image.open(viewer.postprocess(rgb).path) as decoded:
                            self.assertEqual(decoded.format, "PNG")
                            np.testing.assert_array_equal(np.asarray(decoded), s.proxy.frames[idx])
                finally:
                    s.release()


if __name__ == "__main__":
    unittest.main()
