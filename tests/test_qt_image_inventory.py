import unittest

from macroflow.services.module_library import image_inventory


class ImageInventoryTests(unittest.TestCase):
    def test_filters_by_adoption(self) -> None:
        rows = [{"path": "a.png", "module_keys": ["k1"]}, {"path": "b.png", "module_keys": []}]
        import macroflow.core.storage as storage
        from unittest import mock

        with mock.patch.object(storage, "module_image_inventory", lambda folder, objects: rows):
            self.assertEqual([r["path"] for r in image_inventory({}, directory="x")], ["a.png", "b.png"])
            self.assertEqual([r["path"] for r in image_inventory({}, directory="x", status="adopted")], ["a.png"])
            self.assertEqual([r["path"] for r in image_inventory({}, directory="x", status="unused")], ["b.png"])


if __name__ == "__main__":
    unittest.main()
