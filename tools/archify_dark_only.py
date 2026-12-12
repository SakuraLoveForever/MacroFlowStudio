"""Lock verified Archify HTML viewers to the requested dark-only presentation.

Run Archify validate/deliver first. Keep its raw artifact and receipt, then use
this exact-shape transform and validate the final output separately.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re


def replace_once(text: str, pattern: str, replacement: str, label: str) -> str:
    result, count = re.subn(pattern, lambda match: replacement, text, flags=re.S)
    if count != 1:
        raise ValueError(f"Expected one {label}; found {count}")
    return result


def transform(source: str) -> str:
    source = replace_once(
        source,
        r"<script>\s*// Resolve the theme before first paint.*?</script>",
        '''<meta name="color-scheme" content="dark">
  <script>
    // Project presentation requirement: dark on the first paint, regardless
    // of query parameters, stored preferences, or operating-system theme.
    (function () {
      var html = document.documentElement;
      html.setAttribute('data-theme', 'dark');
      var params = new URLSearchParams(window.location.search);
      if (params.get('embed') === '1') html.setAttribute('data-embed', 'true');
      if (params.get('present') === '1') html.setAttribute('data-present', 'true');
    })();
  </script>''',
        "first-paint theme initializer",
    )
    source = replace_once(
        source,
        r'    <button id="btn-theme".*?</button>\s*',
        "",
        "theme toolbar button",
    )
    source = replace_once(
        source,
        r"    Archify\.theme = \(function \(\) \{.*?return \{ toggle: toggle \};\s*\}\)\(\);",
        '''    // Dark-only adapter. Keep the viewer API stable for internal callers.
    Archify.theme = {
      toggle: function () { document.documentElement.setAttribute('data-theme', 'dark'); }
    };''',
        "theme runtime",
    )
    source = replace_once(source, r'<span><kbd>T</kbd> 主题</span>', "", "theme help shortcut")
    source = replace_once(source, r"        if \(action === 'theme'\) return Archify\.theme\.toggle\(\);\n", "", "theme action dispatcher")
    source = replace_once(source, r"          t: 'theme',\n", "", "theme shortcut mapping")
    source = replace_once(
        source,
        r"      \} else if \(e\.key === 't' \|\| e\.key === 'T'\) \{\s*e\.preventDefault\(\);\s*Archify\.theme\.toggle\(\);",
        "",
        "theme keyboard handler",
    )
    source = replace_once(
        source,
        r"serializeSvg\(1, \{ autoTheme: true \}\)",
        "serializeSvg(1, { autoTheme: false })",
        "automatic dual-theme SVG export",
    )
    source = replace_once(
        source,
        r'(<meta name="generator" content="archify [^"]+">)',
        '<meta name="generator" content="Archify 2.17.0-dev.1; project dark-only presentation">',
        "generator attribution",
    )
    return source


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    raw = args.source.read_bytes()
    result = transform(raw.decode("utf-8")).encode("utf-8")
    args.output.write_bytes(result)
    receipt = {
        "transformation": "archify-project-dark-only-v1",
        "source": {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)},
        "artifact": {"sha256": hashlib.sha256(result).hexdigest(), "bytes": len(result)},
        "note": "Final artifact is a dark-only adaptation, not the byte-identical native Archify deliver output.",
    }
    args.receipt.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()

