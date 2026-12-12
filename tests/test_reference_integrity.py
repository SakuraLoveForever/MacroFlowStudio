"""Runtime JSON references resolve against the current project data."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from macroflow.core.storage import resolve_path


ROOT = Path(__file__).resolve().parents[1]


def _strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


class ReferenceIntegrityTests(unittest.TestCase):
    def test_runtime_json_references_have_files(self):
        candidates = [ROOT / "app_settings.json", ROOT / "template_regions.json"]
        candidates.extend((ROOT / "workflows").glob("*.json"))
        candidates.extend((ROOT / "scripts").rglob("*.json"))
        documents = [path for path in candidates if path.is_file()]
        if not documents:
            self.skipTest("runtime data is not present in this checkout")
        missing = []
        for document in documents:
            data = json.loads(document.read_text(encoding="utf-8"))
            for raw in _strings(data):
                normalized = raw.replace("\\", "/")
                if not normalized.lower().endswith((".json", ".png", ".jpg", ".jpeg", ".bmp")):
                    continue
                if normalized.startswith(("module:", "image:", "http:")):
                    continue
                path = resolve_path(raw)
                if not path.is_file():
                    missing.append(f"{document.relative_to(ROOT)} -> {raw}")
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
