import unittest
from contextlib import redirect_stdout
from io import StringIO

from tools.offline_aim_trainer import DEMO_SCENE, Cover, Scene, Target, main


class OfflineAimTrainerTests(unittest.TestCase):
    def test_default_can_hit_target_behind_cover(self):
        target = DEMO_SCENE.choose_target()
        self.assertEqual(target, DEMO_SCENE.targets[0])
        self.assertTrue(DEMO_SCENE.is_obstructed(target))

    def test_visible_only_skips_blocked_nearest_target(self):
        target = DEMO_SCENE.choose_target(visible_only=True)
        self.assertEqual(target, DEMO_SCENE.targets[1])
        self.assertFalse(DEMO_SCENE.is_obstructed(target))

    def test_visible_only_with_all_targets_blocked_does_not_attack(self):
        scene = Scene((0, 0), (Target('A', (10, 0)),), (Cover(4, -1, 6, 1),))
        self.assertIsNone(scene.choose_target(visible_only=True))

    def test_empty_scene_does_not_attack_in_either_mode(self):
        scene = Scene((0, 0), (), ())
        for visible_only in (False, True):
            with self.subTest(visible_only=visible_only):
                self.assertIsNone(scene.choose_target(visible_only=visible_only))

    def test_cover_behind_origin_or_target_does_not_block(self):
        scene = Scene(
            (0, 0),
            (Target('A', (10, 0)),),
            (Cover(-6, -1, -4, 1), Cover(11, -1, 12, 1)),
        )
        self.assertEqual(scene.choose_target(visible_only=True), scene.targets[0])

    def test_nearest_target_wins_even_if_listed_later(self):
        scene = Scene((0, 0), (Target('A', (8, 0)), Target('B', (3, 0))), ())
        self.assertEqual(scene.choose_target(visible_only=True), scene.targets[1])

    def test_edge_and_corner_are_blocked_but_near_miss_is_not(self):
        cover = Cover(4, 4, 6, 6)
        self.assertTrue(cover.blocks((0, 4), (10, 4)))
        self.assertTrue(cover.blocks((0, 8), (8, 0)))
        self.assertFalse(cover.blocks((0, 7.9), (7.9, 0)))
        self.assertFalse(cover.blocks((0, 3.9), (10, 3.9)))

    def test_cli_uses_the_requested_mode(self):
        for argv, label in (([], 'A（有掩体遮挡）'), (['--visible-only'], 'B（无遮挡）')):
            with self.subTest(argv=argv), redirect_stdout(StringIO()) as output:
                self.assertEqual(main(argv), 0)
                self.assertIn(label, output.getvalue())
