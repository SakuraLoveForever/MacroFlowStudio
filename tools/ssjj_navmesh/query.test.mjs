import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, rmdirSync, unlinkSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { after, test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadDropGeometry } from './drop.mjs';

const require = createRequire(new URL('../../.deps/ssjj-navmesh/package.json', import.meta.url));
const { exportNavMesh, init } = await import(pathToFileURL(require.resolve('recast-navigation')));
const { generateSoloNavMesh } = await import(pathToFileURL(require.resolve('recast-navigation/generators')));
await init();

const positions = [];
const indices = [];
function floor(x0, z0, x1, z1, y = 0) {
  const first = positions.length / 3;
  positions.push(x0, y, z0, x0, y, z1, x1, y, z1, x1, y, z0);
  indices.push(first, first + 1, first + 2, first, first + 2, first + 3);
}
// U-shaped main floor, a disconnected ground island, and a disconnected upper floor.
floor(0, 0, 400, 1200);
floor(400, 800, 800, 1200);
floor(800, 0, 1200, 1200);
floor(500, 0, 700, 300);
floor(0, 0, 400, 400, 240);
// A descent that needs two independently checked steps on disconnected floors.
floor(3000, 0, 3600, 700, 480);
floor(3300, 0, 4000, 700, 240);
floor(3700, 0, 4400, 700);
// Two separate mesh islands with a narrow grounded space between them.
floor(5000, 0, 5200, 400);
floor(5220, 0, 5420, 400);
// A separate hill with flat outer edges and a raised interior surface.
const hill = positions.length / 3;
positions.push(1600, 0, 0, 1600, 0, 1000, 2600, 0, 1000, 2600, 0, 0, 2100, 120, 500);
for (let i = 0; i < 4; i += 1) indices.push(hill + i, hill + (i + 1) % 4, hill + 4);
// On this slope a standing player's uphill hull corner is 29.25 above its center.
const ramp = positions.length / 3;
positions.push(7600, 0, 0, 7600, 0, 500, 8200, 390, 500, 8200, 390, 0);
indices.push(ramp, ramp + 1, ramp + 2, ramp, ramp + 2, ramp + 3);
floor(8500, 0, 8780, 1400);
floor(9000, 0, 9800, 600);
const bake = generateSoloNavMesh(positions, indices, {
  cs: 10, ch: 2, walkableHeight: 75, walkableClimb: 20, walkableRadius: 2,
  minRegionArea: 4, mergeRegionArea: 10, maxEdgeLen: 18,
});
assert.ok(bake.success, bake.error);
const fixtureRoot = new URL('../../.tmp/ssjj-navmesh-query/', import.meta.url);
mkdirSync(fixtureRoot, { recursive: true });
const fixture = mkdtempSync(fileURLToPath(new URL('fixture-', fixtureRoot)));
const mesh = `${fixture}/synthetic.navmesh`;
writeFileSync(mesh, exportNavMesh(bake.navMesh));
bake.navMesh.destroy();
floor(5200, 0, 5220, 400);  // Include the space only in the collision export.
floor(7000, 0, 7350, 600);
floor(7350, 0, 7440, 600);
floor(7440, 0, 7520, 600, 20);
floor(7520, 0, 7595, 600);
const step = positions.length / 3;
positions.push(7440, 0, 0, 7440, 20, 0, 7440, 20, 600, 7440, 0, 600);
indices.push(step, step + 1, step + 2, step, step + 2, step + 3);
const wall = positions.length / 3;
positions.push(7140, 0, -2000, 7140, 0, 2000, 7140, 300, 2000, 7140, 300, -2000);
indices.push(wall, wall + 1, wall + 2, wall, wall + 2, wall + 3);
// A raised lip in the collision export leaves the original path only one unit of margin.
floor(8430, 580, 8484, 820, 140);
const lip = positions.length / 3;
positions.push(8484, 0, 580, 8484, 140, 580, 8484, 140, 820, 8484, 0, 820);
indices.push(lip, lip + 1, lip + 2, lip, lip + 2, lip + 3);
const shortWall = positions.length / 3;
positions.push(9220, 0, 260, 9220, 180, 260, 9220, 180, 340, 9220, 0, 340);
indices.push(shortWall, shortWall + 1, shortWall + 2, shortWall, shortWall + 2, shortWall + 3);
const raw = (x, y, z) => [z, -x, y];
const arrays = {};
for (const [name, values, method] of [
  ['positions', Array.from({ length: positions.length / 3 }, (_, i) => raw(...positions.slice(3 * i, 3 * i + 3))).flat(), 'writeFloatLE'],
  ['triangles', indices, 'writeInt32LE'],
]) {
  const bytes = Buffer.alloc(values.length * 4);
  values.forEach((value, i) => bytes[method](value, i * 4));
  const file = `${name}.bin`;
  arrays[name] = { file, shape: [values.length / 3, 3], sha256: createHash('sha256').update(bytes).digest('hex') };
  writeFileSync(`${fixture}/${file}`, bytes);
}
writeFileSync(`${fixture}/geometry.json`, JSON.stringify({ format: 'SCE', version: 106,
  vertex_count: positions.length / 3, triangle_count: indices.length / 3, arrays }));
writeFileSync(`${fixture}/meshes.json`, JSON.stringify([{ first_polygon: 0, polygon_count: indices.length / 3, contents: 1 }]));
const legacy = `${fixture}/sce105`;
mkdirSync(legacy);
for (const file of ['positions.bin', 'triangles.bin', 'meshes.json']) {
  copyFileSync(`${fixture}/${file}`, `${legacy}/${file}`);
}
writeFileSync(`${legacy}/metadata.json`, JSON.stringify({ bundle: 'maps/map47' }));
writeFileSync(`${legacy}/geometry.json`, JSON.stringify({ format: 'SCE', version: 105,
  vertex_count: positions.length / 3, triangle_count: indices.length / 3, mesh_count: 1,
  bounds: { min: [-2100, -9500, -10], max: [1500, 10, 500] }, arrays }));
after(() => {
  for (const file of readdirSync(legacy)) unlinkSync(`${legacy}/${file}`);
  rmdirSync(legacy);
  for (const file of ['synthetic.navmesh', 'geometry.json', 'meshes.json', 'positions.bin', 'triangles.bin']) {
    unlinkSync(`${fixture}/${file}`);
  }
  rmdirSync(fixture);
});

const cli = fileURLToPath(new URL('query.mjs', import.meta.url));
function runQuery(start, exits, drop, geometryFolder = drop ? fixture : undefined, groundedStart = false, meshPath = mesh,
  blockedWalk, algorithm) {
  const result = spawnSync(process.execPath, [cli, meshPath], {
    input: JSON.stringify({ start, exits, drop, geometryFolder, groundedStart, blockedWalk, algorithm }), encoding: 'utf8',
    timeout: 10_000,
  });
  assert.ifError(result.error);
  return result;
}
function success(start, ...exits) {
  const result = runQuery(start, exits);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.stderr, '');
  return JSON.parse(result.stdout);
}
function failure(start, ...exits) {
  const result = runQuery(start, exits);
  assert.equal(result.status, 1);
  assert.equal(result.stdout, '');
  return result.stderr;
}

test('exports editable world-XYZ landmarks on both floors without cross-floor links', () => {
  const result = spawnSync(process.execPath, [cli, mesh], {
    input: JSON.stringify({ walkingNetwork: true }), encoding: 'utf8', timeout: 10_000,
  });
  assert.ifError(result.error);
  assert.equal(result.status, 0, result.stderr);
  const { nodes, links } = JSON.parse(result.stdout);
  assert.ok(links.length > 0);
  assert.ok(nodes.every(node => node.length === 3 && node.every(Number.isFinite)));
  const left = nodes.filter(([x, y]) => x > 0 && x < 400 && y < 0 && y > -400);
  assert.ok(left.some(node => Math.abs(node[2]) < 8));
  assert.ok(left.some(node => Math.abs(node[2] - 240) < 8));
  assert.ok(links.every(([a, b]) => a !== b && Math.abs(nodes[a][2] - nodes[b][2]) < 200));
});

test('network links connect only the specified endpoints, never a detour or a blocked straight line', () => {
  const start = raw(200, 0, 150), end = raw(200, 0, 700);
  const reachableByDetour = raw(1000, 0, 150);
  assert.ok(success(start, reachableByDetour).points.length > 3);

  function link(a, b, linkPreview) {
    const result = spawnSync(process.execPath, [cli, mesh], {
      input: JSON.stringify({ walkingLink: [a, b], geometryFolder: fixture, linkPreview }),
      encoding: 'utf8', timeout: 10_000,
    });
    assert.ifError(result.error);
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout).points;
  }

  for (const preview of [false, true]) {
    assert.deepEqual(link(start, end, preview), [start, end]);
    assert.deepEqual(link(end, start, preview), [end, start]);
    assert.equal(link(start, reachableByDetour, preview), null);
    assert.equal(link(start, raw(200, 240, 300), preview), null);
    // This wall was exported for collision but is not part of the baked mesh.
    assert.equal(link(raw(9100, 0, 300), raw(9500, 0, 300), preview), null);
  }
});

test('checks a grounded route against a normalized SCE105 geometry export', () => {
  const start = raw(200, 0, 150);
  const exit = raw(200, 0, 350);
  const result = runQuery(start, [exit], undefined, legacy, true);
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(JSON.parse(result.stdout).target, exit);
});

test('bakes a navigation mesh from a normalized SCE105 geometry export', () => {
  const baker = fileURLToPath(new URL('bake.mjs', import.meta.url));
  const result = spawnSync(process.execPath, [baker, legacy, `${legacy}/47.navmesh`], {
    encoding: 'utf8', timeout: 10_000,
  });
  assert.ifError(result.error);
  assert.equal(result.status, 0, result.stderr);
  assert.ok(JSON.parse(result.stdout).polygons > 0);
  assert.ok(existsSync(`${legacy}/47.navmesh`));
});

test('worker returns the same answers and continues after an unreachable request', () => {
  const start = raw(200, 0, 150);
  const requests = [
    { start, exits: [raw(1000, 0, 150)] },
    { start, exits: [raw(600, 0, 150)] },
    { start: raw(2100, 24, 100), exits: [raw(2100, 24, 900)] },
  ];
  const result = spawnSync(process.execPath, [cli, mesh, '--worker'], {
    input: requests.map((request, i) => JSON.stringify({ id: i + 1, request })).join('\n') + '\n',
    encoding: 'utf8', timeout: 10_000,
  });
  assert.ifError(result.error);
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(result.stdout.trim().split('\n').map(JSON.parse), [
    { id: 1, result: success(start, ...requests[0].exits) },
    { id: 2, error: '没有通往当前撤离点的完整路径' },
    { id: 3, result: success(requests[2].start, ...requests[2].exits) },
  ]);
});

test('routes around the blocked center and selects the nearest reachable exit by route length', () => {
  const start = raw(200, 0, 150);
  const acrossGap = raw(1000, 0, 150);
  const alongArm = raw(200, 0, 1050);
  const island = raw(600, 0, 150);
  const result = success(start, acrossGap, island, alongArm);
  assert.deepEqual(result.target, alongArm);
  const detour = success(start, acrossGap);
  assert.deepEqual(detour.target, acrossGap);
  assert.ok(detour.points.some(point => point[0] > 800), 'the route must pass above the blocked center');
  assert.deepEqual(detour.points[0].slice(0, 2), start.slice(0, 2));
  assert.deepEqual(detour.points.at(-1).slice(0, 2), acrossGap.slice(0, 2));
  assert.ok(detour.points.slice(1).every((point, index) =>
    Math.hypot(...point.map((axis, i) => axis - detour.points[index][i])) <= 800.01));
});

test('Dijkstra walks the mesh around a gap without calling the native route searches', () => {
  const module = pathToFileURL(require.resolve('recast-navigation')).href;
  const disableSearch = `
    import { NavMeshQuery } from ${JSON.stringify(module)};
    for (const method of ['findPolysAroundCircle', 'findPath']) {
      NavMeshQuery.prototype[method] = () => { throw new Error(method + ' must not plan Dijkstra corridors'); };
    }
  `;
  const start = raw(200, 0, 150);
  const exit = raw(1000, 0, 150);
  const result = spawnSync(process.execPath, ['--import', `data:text/javascript,${encodeURIComponent(disableSearch)}`, cli, mesh], {
    input: JSON.stringify({ start, exits: [exit], algorithm: 'dijkstra' }), encoding: 'utf8', timeout: 10_000,
  });
  assert.ifError(result.error);
  assert.equal(result.status, 0, result.stderr);
  const { points, target, corridor, algorithm } = JSON.parse(result.stdout);
  assert.equal(algorithm, 'dijkstra');
  assert.deepEqual(target, exit);
  assert.deepEqual(points[0].slice(0, 2), start.slice(0, 2));
  assert.deepEqual(points.at(-1).slice(0, 2), exit.slice(0, 2));
  assert.ok(points.some(point => point[0] > 800));
  assert.ok(corridor.length > 1);
});

test('chooses a different exit from a different player start', () => {
  const leftExit = raw(200, 0, 150);
  const rightExit = raw(1000, 0, 150);
  const result = success(raw(1000, 0, 330), leftExit, rightExit);
  assert.deepEqual(result.target, rightExit);
});

test('rejects partial corridors and an exit on another floor', () => {
  assert.match(failure(raw(200, 0, 150), raw(600, 0, 150)), /完整路径/);
  assert.match(failure(raw(200, 0, 150), raw(200, 240, 150)), /完整路径/);
  assert.match(failure(raw(200, 0, 150), raw(200, 350, 150)), /完整路径/);
  const upstairs = success(raw(200, 240, 150), raw(200, 240, 250));
  assert.ok(upstairs.points.every((point) => Math.abs(point[2] - 240) <= 15));
});

test('plans a geometry-checked descent and refuses to reverse it or exceed the drop limit', () => {
  const upper = raw(200, 240, 200);
  const lower = raw(200, 0, 800);
  const physics = { gravity: 2032, jumpVelocity: 681, maxDrop: 350, maxJumpDrop: 350, groundSpeed: 400, airAcceleration: 4 };
  const drop = { physics };
  const down = runQuery(upper, [lower], drop);
  assert.equal(down.status, 0, down.stderr);
  const plan = JSON.parse(down.stdout);
  assert.deepEqual(plan.target, lower);
  assert.equal(plan.transition.kind, 'drop');
  assert.ok(plan.points.every(point => Math.abs(point[2] - 240) <= 15));
  assert.ok(Math.abs(plan.transition.landing[2]) <= 15);
  assert.match(runQuery(lower, [upper], drop).stderr, /完整路径/);
  assert.match(runQuery(upper, [lower], { ...drop, physics: { ...physics, maxDrop: 200, maxJumpDrop: 200 } }).stderr, /完整路径/);
});

test('directed hints prioritize a descent without overriding direction or physics', () => {
  const upper = raw(200, 240, 200);
  const lower = raw(200, 0, 800);
  const physics = { gravity: 2032, jumpVelocity: 681, maxDrop: 350, maxJumpDrop: 350, groundSpeed: 400, airAcceleration: 4 };
  const from = raw(342, 240, 200);
  const to = raw(342, 0, 800);
  const hinted = runQuery(upper, [lower], { physics, routeHints: [[from, to]] });
  assert.equal(hinted.status, 0, hinted.stderr);
  const { target, transition } = JSON.parse(hinted.stdout);
  assert.deepEqual(target, lower);
  assert.equal(transition.kind, 'drop');
  assert.equal(transition.verifiedWalk, false);
  assert.ok(Math.abs(transition.landing[2]) <= 15);

  const reversed = runQuery(lower, [upper], { physics, routeHints: [[to, from]] });
  assert.equal(reversed.status, 1);
  assert.match(reversed.stderr, /完整路径/);
  const unsafe = runQuery(upper, [lower], { physics: { ...physics, maxDrop: 200, maxJumpDrop: 200 },
    routeHints: [[from, to]] });
  assert.equal(unsafe.status, 1);
  assert.match(unsafe.stderr, /完整路径/);

  const unrelated = runQuery(upper, [lower], { physics, routeHints: [[raw(3150, 480, 350), raw(4250, 0, 350)]] });
  assert.equal(unrelated.status, 0, unrelated.stderr);
  const generic = runQuery(upper, [lower], { physics });
  assert.equal(generic.status, 0, generic.stderr);
  const genericPlan = JSON.parse(generic.stdout);
  assert.deepEqual(JSON.parse(unrelated.stdout), genericPlan);
  assert.ok(Math.abs(transition.launch[1] - from[1]) < Math.abs(genericPlan.transition.launch[1] - from[1]));
});

test('a verified opening permits a walk-off only within its landing area', () => {
  const upper = raw(200, 240, 200);
  const lower = raw(200, 0, 800);
  const drop = {
    physics: { gravity: 2032, jumpVelocity: 681, maxDrop: 200, maxJumpDrop: 200, groundSpeed: 400, airAcceleration: 4 },
    verifiedWalk: { center: raw(200, 0, 500), radius: 125, maxDrop: 250 },
  };
  const down = runQuery(upper, [lower], drop);
  assert.equal(down.status, 0, down.stderr);
  const { transition } = JSON.parse(down.stdout);
  assert.equal(transition.kind, 'drop');
  assert.equal(transition.verifiedWalk, true);
  assert.ok(Math.hypot(...transition.landing.map((axis, i) => axis - drop.verifiedWalk.center[i])) <= 125);

  const elsewhere = { ...drop, verifiedWalk: { ...drop.verifiedWalk, center: raw(950, 0, 500) } };
  assert.match(runQuery(upper, [lower], elsewhere).stderr, /完整路径/);
  assert.match(runQuery(lower, [upper], drop).stderr, /完整路径/);
});

test('plans the first descent only when a checked chain connects all the way to the exit', () => {
  const upper = raw(3150, 480, 350);
  const lower = raw(4250, 0, 350);
  const drop = { physics: { gravity: 2032, jumpVelocity: 681, maxDrop: 300, maxJumpDrop: 180,
    groundSpeed: 400, airAcceleration: 4 } };
  const down = runQuery(upper, [lower], drop);
  assert.equal(down.status, 0, down.stderr);
  const { transition } = JSON.parse(down.stdout);
  assert.equal(transition.kind, 'drop');
  assert.equal(transition.dropCount, 2);
  assert.ok(Math.abs(transition.landing[2] - 240) <= 15);
  const second = runQuery(transition.landing, [lower], drop);
  assert.equal(second.status, 0, second.stderr);
  assert.equal(JSON.parse(second.stdout).transition.dropCount, 1);

  const island = raw(600, 0, 150);
  assert.match(runQuery(upper, [island], drop).stderr, /完整路径/);
  assert.match(runQuery(lower, [upper], drop).stderr, /完整路径/);
});

test('rejects off-mesh and wrong-height player positions instead of moving to another surface', () => {
  assert.match(failure(raw(402, 0, 160), raw(200, 0, 250)), /起点/);
  assert.match(failure(raw(200, 100, 150), raw(200, 0, 250)), /起点/);
});

test('walks from an eroded start back to the mesh only when the real floor connects', () => {
  const start = raw(10, 0, 600);
  const exit = raw(200, 0, 1050);
  const recovered = runQuery(start, [exit], undefined, fixture);
  assert.equal(recovered.status, 0, recovered.stderr);
  const { points } = JSON.parse(recovered.stdout);
  assert.deepEqual(points[0], start);
  assert.ok(-points[1][1] >= 20);
  assert.match(runQuery(raw(402, 0, 160), [exit], undefined, fixture).stderr, /起点/);
  assert.match(runQuery(raw(200, 100, 600), [exit], undefined, fixture).stderr, /起点/);
});

test('rejoins from a live grounded footprint at the edge but refuses an unsupported gap', () => {
  const start = raw(405, 0, 600);
  const exit = raw(200, 0, 1050);
  assert.match(runQuery(start, [exit], undefined, fixture).stderr, /起点/);
  const result = runQuery(start, [exit], undefined, fixture, true);
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(JSON.parse(result.stdout).points[0], start);
  assert.match(runQuery(raw(440, 0, 600), [exit], undefined, fixture, true).stderr, /起点/);
});

test('uses the actual standing height on a collision-verified steep ramp', () => {
  const start = raw(8000, 289.55, 250);
  const exit = raw(7700, 65, 250);
  const result = runQuery(start, [exit], undefined, fixture, true);
  assert.equal(result.status, 0, result.stderr);
  const { points, target } = JSON.parse(result.stdout);
  assert.deepEqual(points[0], start);
  assert.deepEqual(target, exit);
  assert.ok(points.length >= 2);
  for (const [x, negativeZ, height] of points.slice(1)) {
    assert.ok(Math.abs(height - (-negativeZ - 7600 + 45) * .65) < 1, `incorrect standing height at ${x},${negativeZ}`);
  }
  assert.match(runQuery(start, [exit], undefined, fixture).stderr, /起点/);
  assert.match(runQuery(raw(8000, 305, 250), [exit], undefined, fixture, true).stderr, /起点/);
});

test('saved-network rejoin checks a short lateral deviation while preserving floor and distance limits', () => {
  const start = raw(8000, 289.55, 152);
  function rejoin(end) {
    const result = spawnSync(process.execPath, [cli, mesh], {
      input: JSON.stringify({ walkingRejoin: [start, end], geometryFolder: fixture }),
      encoding: 'utf8', timeout: 10_000,
    });
    assert.ifError(result.error);
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout).clear;
  }
  assert.equal(rejoin(raw(8000, 289.25, 250)), true);
  assert.equal(rejoin(raw(8000, 289.25, 273)), false);
  assert.equal(rejoin(raw(8000, 240, 250)), false);
});

test('challenge traces use raw support and swept collision on short authored legs', () => {
  function sweep(start, end, courseMode) {
    const result = spawnSync(process.execPath, [cli, mesh], {
      input: JSON.stringify({ courseSweep: [start, end], courseMode, geometryFolder: fixture }),
      encoding: 'utf8', timeout: 10_000,
    });
    assert.ifError(result.error);
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout).clear;
  }
  assert.equal(sweep(raw(7050, 0, 300), raw(7080, 0, 300), 'walk'), true);
  assert.equal(sweep(raw(7392, 0, 300), raw(7462, 0, 300), 'walk'), true);
  assert.equal(sweep(raw(7392, 0, 300), raw(7462, 0, 300), 'air'), false);
  assert.equal(sweep(raw(8000, 289.55, 250), raw(7940, 250.55, 250), 'walk'), true);
  assert.equal(sweep(raw(100, 0, 600), raw(221, 0, 600), 'walk'), false);
  assert.equal(sweep(raw(7090, 0, 300), raw(7190, 0, 300), 'walk'), false);
  assert.equal(sweep(raw(7090, 50, 300), raw(7190, 50, 300), 'air'), false);
  assert.equal(sweep(raw(420, 60, 600), raw(460, 65, 600), 'walk'), false);
  assert.equal(sweep(raw(420, 60, 600), raw(460, 65, 600), 'air'), true);
});

test('gives a collision-verified walking route room to drift away from a raised lip', () => {
  const start = raw(8530, 0, 100);
  const exit = raw(8530, 0, 1300);
  const result = runQuery(start, [exit], undefined, fixture, true);
  assert.equal(result.status, 0, result.stderr);
  const { points, target } = JSON.parse(result.stdout);
  assert.deepEqual(target, exit);
  assert.deepEqual(points[0].slice(0, 2), start.slice(0, 2));
  assert.deepEqual(points.at(-1).slice(0, 2), exit.slice(0, 2));
  assert.ok(points.slice(1, -1).some(([z, negativeX]) => z >= 580 && z <= 820 && negativeX <= -8546));
});

test('uses a checked sideways approach when a short start leg hits a collision-only wall', () => {
  const start = raw(9150, 0, 300);
  const exit = raw(9700, 0, 300);
  const result = runQuery(start, [exit], undefined, fixture, true);
  assert.equal(result.status, 0, result.stderr);
  const { points, target } = JSON.parse(result.stdout);
  assert.deepEqual(target, exit);
  assert.ok(points.slice(1, 4).some(([z]) => Math.abs(z - 300) > 85));
  const geometry = loadDropGeometry(fixture);
  const nav = ([z, minusX, y]) => ({ x: -minusX, y, z });
  assert.ok(points.slice(1, 4).every((point, index) =>
    geometry.standingClear(nav(points[index]), nav(point))));
});

test('takes a different first leg when fresh game input proved the direct leg stalled', () => {
  const start = raw(9500, 0, 430);
  const exit = raw(9730, 0, 430);
  for (const algorithm of ['astar', 'dijkstra']) {
    const result = runQuery(start, [exit], undefined, fixture, true, mesh,
      [[start, raw(9560, 0, 430)]], algorithm);
    assert.equal(result.status, 0, result.stderr);
    const { points, target, algorithm: planned } = JSON.parse(result.stdout);
    assert.equal(planned, algorithm);
    assert.deepEqual(target, exit);
    assert.ok(Math.abs(points[1][0] - 430) >= 40);
  }
});

test('a short lookahead requires open collision geometry and the same supported surface', () => {
  const clear = (a, b) => {
    const result = spawnSync(process.execPath, [cli, mesh], {
      input: JSON.stringify({ shortcut: [a, b], geometryFolder: fixture }), encoding: 'utf8', timeout: 10_000,
    });
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout).clear;
  };
  assert.equal(clear(raw(9500, 0, 430), raw(9600, 0, 430)), true);
  assert.equal(clear(raw(9150, 0, 300), raw(9290, 0, 300)), false);
  assert.equal(clear(raw(150, 0, 150), raw(210, 240, 150)), false);
  assert.equal(clear(raw(8510, 0, 200), raw(8510, 0, 300)), false);
});

const communicationsMesh = fileURLToPath(new URL('../../.deps/ssjj-navmesh/126002.navmesh', import.meta.url));
const communicationsGeometryRoot = new URL('../../研究/SSJJ-map-analysis/output/maps/maps_map126002/', import.meta.url);
const communicationsExports = existsSync(communicationsGeometryRoot) ?
  readdirSync(communicationsGeometryRoot, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && existsSync(new URL(`${entry.name}/geometry.json`, communicationsGeometryRoot))) : [];

test('replays the communications east spawn through the proven lower approach', {
  skip: !existsSync(communicationsMesh) || communicationsExports.length !== 1 ? 'requires local 126002 map data' : false,
}, () => {
  const geometry = fileURLToPath(new URL(`${communicationsExports[0].name}/`, communicationsGeometryRoot));
  const east = [5900, 5506, 105.66];
  const anchor = [4859, 5506, 105.66];
  const exit = [-4121, 3735, 97.10001373291016];
  const route = (start, geometryFolder, groundedStart = true) => {
    const result = runQuery(start, [exit], undefined, geometryFolder, groundedStart, communicationsMesh);
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout);
  };
  const expectedTail = route(anchor, geometry);
  const actual = route(east, geometry);
  const turn = actual.points.findIndex(([x, y]) => x === anchor[0] && y === anchor[1]);
  assert.ok(turn > 0, 'east spawn must turn from the verified anchor before entering the ramp');
  assert.deepEqual(actual.target, exit);
  assert.deepEqual(actual.points.slice(turn), expectedTail.points);
  assert.ok(actual.points.slice(0, turn + 1).every(([, y, z]) => y === east[1] && Math.abs(z - east[2]) < 6));

  const unchecked = route(east, undefined);
  assert.match(runQuery(east, [exit], undefined, fixture, true, communicationsMesh).stderr, /完整路径/,
    'must refuse a route without a supported first leg in the supplied collision data');
  assert.deepEqual(route(east, geometry, false), unchecked, 'must wait for a grounded spawn before applying the hint');
  const ledge = runQuery([4893.2, 5754.38, 152.48], [exit], undefined, geometry, true, communicationsMesh);
  assert.equal(ledge.status, 1);
  assert.match(ledge.stderr, /起点不在当前楼层/);
});

test('bounded rejoin collision keeps a wall crossing the local area and rejects unchecked space', () => {
  const start = { x: 7090, y: 0, z: 300 };
  const local = loadDropGeometry(fixture, start);
  assert.equal(local.walkConnection(start, { ...start, x: 7050 }), true);
  assert.equal(local.walkConnection(start, { ...start, x: 7150 }), false);
  assert.equal(local.clear([7080, 20, 500], [7100, 50, 520]), false);
});

test('tries the next safe mesh entry when the closest cannot reach the exit', () => {
  const start = raw(5205, 0, 200);
  const nearestIsland = raw(5100, 0, 200);
  const otherIsland = raw(5330, 0, 200);
  assert.equal(runQuery(start, [nearestIsland], undefined, fixture).status, 0);
  const result = runQuery(start, [otherIsland], undefined, fixture);
  assert.equal(result.status, 0, result.stderr);
  const { points, target } = JSON.parse(result.stdout);
  assert.deepEqual(target, otherIsland);
  assert.deepEqual(points[0], start);
  assert.ok(-points[1][1] > 5220);
});

test('returns a valid route shape when the player is already at the marker', () => {
  const marker = raw(200, 0, 150);
  const result = success(marker, marker);
  assert.deepEqual(result.target, marker);
  assert.equal(result.points.length, 2);
  assert.deepEqual(result.points[0], result.points[1]);
});

test('follows the baked walking surface between horizontal portal crossings', () => {
  const { points } = success(raw(2100, 24, 100), raw(2100, 24, 900));
  assert.ok(points.every((point, i) => Math.abs(point[1] + 2100) < .01 &&
    (i === 0 || points[i - 1][0] < point[0])));
  for (const z of [350, 400, 450, 500, 550, 600, 650]) {
    const index = points.findIndex(point => point[0] >= z);
    assert.ok(index > 0);
    const [before, after] = points.slice(index - 1, index + 1);
    const height = before[2] + (after[2] - before[2]) * (z - before[0]) / (after[0] - before[0]);
    const floorHeight = Math.min(z, 1000 - z) * .24;
    assert.ok(Math.abs(height - floorHeight) <= 12,
      `at ${z}, route ${height.toFixed(2)} should follow floor ${floorHeight}`);
  }
});
