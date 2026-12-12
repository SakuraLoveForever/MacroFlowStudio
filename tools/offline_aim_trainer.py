"""Standalone, deterministic simulation with no game or input integration."""

import argparse
from dataclasses import dataclass
from math import dist

Point = tuple[float, float]


@dataclass(frozen=True)
class Cover:
    left: float
    top: float
    right: float
    bottom: float

    def blocks(self, start: Point, end: Point) -> bool:
        """Check if the finite segment touches or crosses the rectangle."""
        enter, leave = 0.0, 1.0
        for origin, destination, lower, upper in zip(
            start, end, (self.left, self.top), (self.right, self.bottom)
        ):
            delta = destination - origin
            if delta == 0:
                if not lower <= origin <= upper:
                    return False
                continue
            first, last = sorted(((lower - origin) / delta, (upper - origin) / delta))
            enter, leave = max(enter, first), min(leave, last)
            if enter > leave:
                return False
        return True


@dataclass(frozen=True)
class Target:
    label: str
    center: Point


@dataclass(frozen=True)
class Scene:
    origin: Point
    targets: tuple[Target, ...]
    covers: tuple[Cover, ...]

    def is_obstructed(self, target: Target) -> bool:
        return any(cover.blocks(self.origin, target.center) for cover in self.covers)

    def choose_target(self, *, visible_only: bool = False) -> Target | None:
        """Choose the nearest eligible target; resolve ties in scene order."""
        eligible = (target for target in self.targets
                    if not visible_only or not self.is_obstructed(target))
        return min(eligible, key=lambda target: dist(self.origin, target.center), default=None)


DEMO_SCENE = Scene(
    origin=(96, 120),
    targets=(Target('A', (420, 120)), Target('B', (640, 45))),
    covers=(Cover(276, 103, 316, 193),),
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='独立离线训练场：模拟一次自动选靶与攻击。')
    parser.add_argument('--visible-only', action='store_true', help='仅攻击无遮挡目标')
    args = parser.parse_args(argv)
    target = DEMO_SCENE.choose_target(visible_only=args.visible_only)
    if target is None:
        print('无可攻击靶标，未触发模拟攻击。')
    else:
        visibility = '有掩体遮挡' if DEMO_SCENE.is_obstructed(target) else '无遮挡'
        print(f'模拟命中：靶标 {target.label}（{visibility}）')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
