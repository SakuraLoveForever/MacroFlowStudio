import { readFileSync } from 'node:fs';
import { loadDropGeometry } from './drop.mjs';

const validPoint = (point) => Array.isArray(point) && point.length === 3 &&
  point.every((value) => Number.isFinite(value) && Math.abs(value) < 1e8);
const yUp = ([x, y, z]) => ({ x: -y, y: z, z: x });

try {
  const { start, candidates } = JSON.parse(readFileSync(0, 'utf8'));
  const geometryFolder = process.argv[2];
  if (!geometryFolder || !validPoint(start) || !Array.isArray(candidates) ||
      candidates.length < 1 || candidates.length > 64 || !candidates.every(validPoint)) {
    throw new Error('需要一个有效起点和 1 至 64 个有效接入点');
  }
  const origin = yUp(start);
  const geometry = loadDropGeometry(geometryFolder, origin);
  process.stdout.write(String(candidates.findIndex((point) => geometry.walkConnection(origin, yUp(point)))));
} catch (error) {
  process.stderr.write(String(error.message));
  process.exitCode = 1;
}
