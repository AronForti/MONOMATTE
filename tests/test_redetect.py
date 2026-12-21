"""Identità stabili tra rilevamenti e correzioni vincolate a un numero, senza GPU."""
import unittest
from unittest.mock import patch

import numpy as np

from test_frame_undo_redo import app, make_session, Instance
from monomatte.segment import match_detections, separate_tracks


def obj(x, oid=0, selected=True):
    mask = np.zeros((64, 64), bool)
    mask[10:40, x:x+12] = True
    return Instance(mask, np.array([x, 10, x+12, 40]), 0.9, selected=selected, obj_id=oid)


class Redetect(unittest.TestCase):
    def setUp(self):
        self.sid, self.s, self.it = make_session()
        self.it.info.path = self.it.path
        self.it.prompt = "oggetto"
        self.s.editor.set_instances([obj(2, 1), obj(20, 2, False), obj(39, 3)])
        app._auto_save_keyframe(self.s)
        self.addCleanup(app.SESSIONS.pop, self.sid)

    def detect(self, candidates, prompt=" OGGETTO "):
        with patch.object(app.SEG, "detect", return_value=candidates):
            app.ui_detect(prompt, 0.45, self.sid, progress=lambda *a, **k: None)

    def action(self, op, **kwargs):
        return app.ui_viewer_action(dict(op=op, **kwargs), self.sid)

    def test_repeat_and_undo(self):
        self.s.frame = self.it.editor_frame = 6
        self.s.editor.set_instances([obj(5, 1), obj(42, 3)])
        for i in self.s.editor.instances:
            i.authored = False
        self.detect([obj(22), obj(43), obj(6)])
        self.assertEqual([(i.obj_id, i.box[0]) for i in self.s.editor.instances], [(1, 6), (3, 43)])
        self.assertEqual({k: sorted(v) for k, v in app._conditioning_by_object(self.it).items()},
                         {1: [0, 6], 3: [0, 6]})
        app.ui_undo(self.sid)
        self.assertNotIn(6, self.it.keyframes)
        app.ui_redo(self.sid)
        self.detect([obj(44), obj(7), obj(23)])
        self.assertEqual(self.it.next_obj_id, 4)
        self.assertEqual(self.s.editor.instances[1].box[0], 44)

    def test_partial_and_empty(self):
        self.detect([obj(40)])
        self.detect([obj(20)])
        self.detect([])
        self.assertEqual([(i.selected, i.box[0]) for i in self.s.editor.instances],
                         [(True, 2), (False, 20), (True, 40)])

    def test_explicit_detection_saves_first_frame(self):
        self.it.keyframes.clear()
        self.detect([obj(10), obj(40)], "altro")
        self.assertEqual(list(self.it.keyframes), [0])
        self.assertEqual(set(app._conditioning_by_object(self.it)), {1, 2})

    def test_no_badge_for_outside_object(self):
        absent = obj(30, 7, False)
        absent.mask.fill(False)
        self.s.editor.set_instances([absent, obj(3, 5)])
        badges = app.extract_overlay_vectors(self.s.editor)["instances"]
        self.assertEqual([(i["idx"], i["n"]) for i in badges], [(1, 5)])

    def test_collision_at_edge(self):
        old = {i.obj_id: i.mask for i in (obj(1, 1), obj(28, 2), obj(51, 3))}
        live = {1: obj(15).mask, 2: obj(42).mask, 3: obj(42).mask}
        refs = separate_tracks(live, old)
        self.assertFalse(refs[3].any())
        np.testing.assert_array_equal(refs[2], live[2])

    def test_disjoint_best_candidate(self):
        self.assertEqual(match_detections({4: obj(1).mask}, [obj(47), obj(23)])[4].box[0], 23)

    def test_only_target_changes(self):
        self.action("target", oid=3)
        self.assertFalse(self.it.frame_undo)
        self.assertEqual(self.it.point_target, 3)
        first, _, third = self.s.editor.instances
        predicted = first.mask | third.mask
        with patch.object(app.SEG, "predict", return_value=predicted):
            self.action("add", x=8, y=20)
        self.assertTrue(third.mask[20, 8])
        self.assertEqual(third.points, [(8, 20, 1)])
        with patch.object(app.SEG, "predict", return_value=third.base_mask):
            self.action("remove", x=10, y=29)
        self.assertTrue(first.mask[29, 10])
        self.assertFalse(third.mask[29, 10])
        self.assertFalse(first.points)
        self.action("target", oid=3)
        self.assertEqual(self.it.point_target, 0)

    def test_missing_target_never_creates_an_object(self):
        self.action("target", oid=3)
        self.s.editor.instances.pop()
        with patch.object(app.SEG, "predict") as predict:
            self.action("add", x=60, y=60)
            predict.assert_not_called()
        self.assertEqual(self.it.next_obj_id, 4)


if __name__ == "__main__":
    unittest.main()
