import unittest
from unittest import mock

from macroflow.services import interval_plugins


class ConditionScalingTests(unittest.TestCase):
    def test_the_region_is_scaled_to_this_pc(self):
        module = {
            "recognize": "image", "template": "images/a.png", "region": [100, 50, 200, 100],
        }
        source = {"left": 0, "top": 0, "width": 1920, "height": 1080}
        target = {"left": 0, "top": 0, "width": 3840, "height": 2160}
        with mock.patch("macroflow.core.image_match.find_template", return_value=None) as find, \
                mock.patch.object(interval_plugins, "resolve_path", lambda path: path):
            interval_plugins.module_condition_matches(module, source, target)
        region = find.call_args.args[2]
        self.assertEqual(region, (200, 100, 400, 200))
        self.assertEqual(find.call_args.kwargs["scale"], 2.0)

    def test_a_plain_screen_keeps_the_region_as_recorded(self):
        module = {"recognize": "image", "template": "images/a.png", "region": [10, 20, 30, 40]}
        screen = {"left": 0, "top": 0, "width": 1920, "height": 1080}
        with mock.patch("macroflow.core.image_match.find_template", return_value=None) as find, \
                mock.patch.object(interval_plugins, "resolve_path", lambda path: path):
            interval_plugins.module_condition_matches(module, screen, screen)
        self.assertEqual(find.call_args.args[2], (10, 20, 30, 40))
        self.assertEqual(find.call_args.kwargs["scale"], 1.0)


if __name__ == "__main__":
    unittest.main()
