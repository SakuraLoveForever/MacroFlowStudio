"""Compile archived autoroutes offline; install luaparser only in the compiler environment."""
import argparse
import json
from pathlib import Path

from macroflow.services.zeustool_native_compile import compile_archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    destination = args.output or args.root / 'scripts/自动跑图/原生'
    manifest = compile_archive(args.root, destination)
    (destination / '生成清单.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    print(f'Compiled {len(manifest["scripts"])} native Python programs into {destination}')


if __name__ == '__main__':
    main()
