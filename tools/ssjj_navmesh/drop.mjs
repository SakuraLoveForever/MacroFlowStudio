import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const PLAYER_CLIP = 1 | 8 | 65536;
export const RADIUS = 45;
const HEIGHT = 170;
export const STEP = 45.72;
const CELL = 192;
const GROUND_MARGIN = 8;
export const WALK_CONNECTION_DISTANCE = 75;
const WALK_CONNECTION_HEIGHT = 15;
const SUPPORT_SPACING = 5;
const SUPPORT_MAX_STEP = 12;
const WALK_SUPPORT_PROBE = 35;
const EDGE_STEP = 50;
const TAKEOFF_INSETS = [25, 55, 85, 115, 145, 175, 205];
const LANDING_DISTANCES = [70, 100, 130, 160, 190, 220, 250, 280, 310];
const RUNUP = 100;
const SPEED_TOLERANCE = 20;
const INPUT_MARGIN = 7;
const MAX_DROP_COMPONENTS = 24;
const MAX_DROP_HOPS = 6;
const HINT_WIDTH = 125;
const HINT_HEIGHT = 60;

function readArray(folder, spec, count) {
  if (!spec || !/^[\w.-]+\.bin$/.test(spec.file) || spec.shape?.[0] !== count || spec.shape?.[1] !== 3) {
    throw new Error('地图碰撞数据格式无效');
  }
  const bytes = readFileSync(join(folder, spec.file));
  if (bytes.length !== count * 12 || createHash('sha256').update(bytes).digest('hex') !== spec.sha256) {
    throw new Error('地图碰撞数据校验失败');
  }
  return bytes;
}

const subtract = (a, b) => a.map((value, i) => value - b[i]);
const cross = ([x, y, z], [u, v, w]) => [y * w - z * v, z * u - x * w, x * v - y * u];
const dot = (a, b) => a.reduce((sum, value, i) => sum + value * b[i], 0);

function triangleIntersectsBox({ points, min, max }, low, high) {
  if (min.some((value, i) => value > high[i] || max[i] < low[i])) return false;
  const center = low.map((value, i) => (value + high[i]) / 2);
  const half = low.map((value, i) => (high[i] - value) / 2);
  const vertices = points.map((point) => subtract(point, center));
  const edges = vertices.map((point, i) => subtract(vertices[(i + 1) % 3], point));
  // The three box normals are covered by the bounding box check. Test the
  // triangle normal and all nine edge cross products for separation.
  const axes = [cross(edges[0], edges[1])];
  for (const [x, y, z] of edges) axes.push([0, z, -y], [-z, 0, x], [y, -x, 0]);
  return !axes.some((axis) => {
    const projection = vertices.map((point) => dot(point, axis));
    const radius = dot(half, axis.map(Math.abs));
    return Math.min(...projection) > radius || Math.max(...projection) < -radius;
  });
}

function floorAt({ points: [a, b, c], min, max }, point) {
  if (point.x < min[0] || point.x > max[0] || point.z < min[2] || point.z > max[2] ||
      max[1] < point.y - 20 || min[1] > point.y + 6) return null;
  const ab = subtract(b, a);
  const ac = subtract(c, a);
  const normal = cross(ab, ac);
  // Ignore walls, undersides and surfaces steeper than the baked walkable limit.
  if (normal[1] <= 0 || normal[1] < .7 * Math.hypot(...normal)) return null;
  const x = point.x - a[0];
  const z = point.z - a[2];
  const u = (x * ac[2] - z * ac[0]) / -normal[1];
  const v = (ab[0] * z - ab[2] * x) / -normal[1];
  if (u < -1e-6 || v < -1e-6 || u + v > 1 + 1e-6) return null;
  const floor = a[1] + u * ab[1] + v * ac[1];
  return floor >= point.y - 20 && floor <= point.y + 6 ? floor : null;
}

export function loadDropGeometry(folder, rejoinStart = null) {
  const { format, version, vertex_count: vertexCount, triangle_count: triangleCount, arrays, triangle_winding: winding } =
    JSON.parse(readFileSync(join(folder, 'geometry.json'), 'utf8'));
  const brushSurfaces = format === 'IBSP_BRUSH_SURFACES' && version === 1 && winding === 'outward_ccw';
  if (!(format === 'SCE' && [104, 105, 106].includes(version) || brushSurfaces) || !Number.isSafeInteger(vertexCount) || vertexCount < 3 ||
      !Number.isSafeInteger(triangleCount) || triangleCount < 1) {
    throw new Error('需要完整 SCE104/105/106 或 IBSP_BRUSH_SURFACES 地图碰撞数据');
  }
  const positions = readArray(folder, arrays.positions, vertexCount);
  const triangles = readArray(folder, arrays.triangles, triangleCount);
  const meshes = JSON.parse(readFileSync(join(folder, 'meshes.json'), 'utf8'));
  const vertices = Array.from({ length: vertexCount }, (_, i) => [
    -positions.readFloatLE(i * 12 + 4), positions.readFloatLE(i * 12 + 8), positions.readFloatLE(i * 12),
  ]);
  if (vertices.some((vertex) => !vertex.every(Number.isFinite))) throw new Error('地图碰撞坐标无效');
  const seen = new Uint8Array(triangleCount);
  const cells = new Map();
  const wide = [];
  // Rejoining from the live pose only tests a short connector, its support
  // probes and swept standing hull. Keep every triangle intersecting that area.
  const reach = WALK_CONNECTION_DISTANCE + Math.max(RADIUS, WALK_SUPPORT_PROBE) + 1;
  const area = rejoinStart && { left: rejoinStart.x - reach, right: rejoinStart.x + reach,
    near: rejoinStart.z - reach, far: rejoinStart.z + reach };
  for (const { first_polygon: first, polygon_count: count, contents } of meshes) {
    if (!Number.isSafeInteger(first) || !Number.isSafeInteger(count) ||
        first < 0 || count < 0 || first + count > triangleCount || !Number.isInteger(contents)) {
      throw new Error('地图碰撞三角形范围无效');
    }
    for (let i = first; i < first + count; i += 1) {
      if (seen[i]) throw new Error('地图碰撞三角形范围重复');
      seen[i] = 1;
      if (!(contents & PLAYER_CLIP) || (contents & 64)) continue;
      const offset = i * 12;
      const a = vertices[triangles.readInt32LE(offset)];
      const b = vertices[triangles.readInt32LE(offset + (brushSurfaces ? 8 : 4))];
      const c = vertices[triangles.readInt32LE(offset + (brushSurfaces ? 4 : 8))];
      if (!a || !b || !c) throw new Error('地图碰撞三角形索引无效');
      const left = Math.min(a[0], b[0], c[0]);
      const right = Math.max(a[0], b[0], c[0]);
      const near = Math.min(a[2], b[2], c[2]);
      const far = Math.max(a[2], b[2], c[2]);
      if (area && (right < area.left || left > area.right || far < area.near || near > area.far)) continue;
      const min = [left, Math.min(a[1], b[1], c[1]), near];
      const max = [right, Math.max(a[1], b[1], c[1]), far];
      const triangle = { points: [a, b, c], min, max };
      const [x0, x1, z0, z1] = [min[0], max[0], min[2], max[2]].map((value) => Math.floor(value / CELL));
      if ((x1 - x0 + 1) * (z1 - z0 + 1) > 64) {
        wide.push(triangle);
        continue;
      }
      for (let x = x0; x <= x1; x += 1) {
        for (let z = z0; z <= z1; z += 1) {
          const key = `${x},${z}`;
          if (!cells.has(key)) cells.set(key, []);
          cells.get(key).push(triangle);
        }
      }
    }
  }
  if (seen.includes(0) || (!area && !cells.size && !wide.length)) throw new Error('地图碰撞数据不完整');
  function* floors(point) {
    const nearby = cells.get(`${Math.floor(point.x / CELL)},${Math.floor(point.z / CELL)}`) ?? [];
    for (const triangles of [nearby, wide]) {
      for (const triangle of triangles) {
        const height = floorAt(triangle, point);
        if (height !== null) yield { height, triangle };
      }
    }
  }

  const geometry = {
    clear(low, high) {
      if (area && (low[0] < area.left || high[0] > area.right || low[2] < area.near || high[2] > area.far)) {
        return false;
      }
      const hits = (triangle) => triangleIntersectsBox(triangle, low, high);
      if (wide.some(hits)) return false;
      for (let x = Math.floor(low[0] / CELL); x <= Math.floor(high[0] / CELL); x += 1) {
        for (let z = Math.floor(low[2] / CELL); z <= Math.floor(high[2] / CELL); z += 1) {
          if (cells.get(`${x},${z}`)?.some(hits)) return false;
        }
      }
      return true;
    },
    supportHeight(point) {
      const heights = [...floors(point)].map(({ height }) => height)
        .sort((a, b) => Math.abs(a - point.y) - Math.abs(b - point.y));
      const center = heights[0], separation = Math.abs(center - point.y);
      if (!Number.isFinite(center) || separation > WALK_CONNECTION_HEIGHT || heights.some((other) =>
        Math.abs(other - center) > 1 && Math.abs(other - point.y) - separation <= 1)) return null;
      const ramp = geometry.rampStandingHeight(point, 0, center);
      // Adjacent facets can support a corner of the hull above the center.
      // Restrict those contacts to the same layer as the center floor.
      let foot = Math.max(center, ramp ?? center);
      for (const x of [-RADIUS, RADIUS]) for (const z of [-RADIUS, RADIUS]) {
        const probe = { x: point.x + x, y: center + WALK_CONNECTION_HEIGHT - 6, z: point.z + z };
        for (const { height } of floors(probe)) foot = Math.max(foot, height);
      }
      return foot;
    },
    standingClear(a, b, margin = 0) {
      return clearStandingHull(geometry, a, b, Math.min(a.y, b.y) + GROUND_MARGIN,
        Math.max(a.y, b.y) + HEIGHT, RADIUS + margin);
    },
    rampStandingHeight(point, minimumRise = WALK_CONNECTION_HEIGHT, center = null) {
      let closest = Infinity;
      let standing = null;
      for (const { height, triangle } of floors(point)) {
        const [a, b, c] = triangle.points;
        const [nx, ny, nz] = cross(subtract(b, a), subtract(c, a));
        const rise = RADIUS * (Math.abs(nx) + Math.abs(nz)) / ny;
        const difference = Math.abs(height - point.y);
        if (rise <= minimumRise || difference >= closest || (center !== null && Math.abs(height - center) > 1)) continue;
        // On a slope the standing box rests on its uphill corner. Require
        // collision there at the height predicted by the floor under its center.
        const foot = height + rise;
        const uphill = { x: point.x - RADIUS * Math.sign(nx), y: foot, z: point.z - RADIUS * Math.sign(nz) };
        if (![...floors(uphill)].some((sample) => Math.abs(sample.height - foot) <= 1) ||
            !clearStandingHull(geometry, point, point, foot + GROUND_MARGIN, foot + HEIGHT)) continue;
        closest = difference;
        standing = foot;
      }
      return standing;
    },
    walkConnection(a, b, groundedStart = false) {
      const length = horizontal(a, b);
      if ((rejoinStart && [a, b].some((point) =>
        Math.abs(point.x - rejoinStart.x) > WALK_CONNECTION_DISTANCE ||
        Math.abs(point.z - rejoinStart.z) > WALK_CONNECTION_DISTANCE)) ||
          !Number.isFinite(length) || !Number.isFinite(a.y) || !Number.isFinite(b.y) ||
          length > WALK_CONNECTION_DISTANCE || Math.abs(a.y - b.y) > WALK_CONNECTION_HEIGHT) return false;
      const steps = Math.max(1, Math.ceil(length / SUPPORT_SPACING));
      // A grounded character can rest on the edge of its footprint even when
      // its center is outside the floor. Keep one support line throughout the
      // move, and still require centered support at the mesh entry.
      for (const offset of groundedStart && length ? [0, WALK_SUPPORT_PROBE / length] : [0]) {
        let previousPoint;
        let previousFloor;
        let supported = true;
        for (let i = 0; i <= steps; i += 1) {
          const point = {
            x: a.x + (b.x - a.x) * i / steps,
            y: a.y + (b.y - a.y) * i / steps,
            z: a.z + (b.z - a.z) * i / steps,
          };
          const probe = offset && i < steps ? {
            x: point.x + (b.x - a.x) * offset, y: point.y, z: point.z + (b.z - a.z) * offset,
          } : point;
          let floor = -Infinity;
          for (const { height } of floors(probe)) floor = Math.max(floor, height);
          if (!Number.isFinite(floor) || (previousPoint && (Math.abs(floor - previousFloor) > SUPPORT_MAX_STEP ||
              !clearStandingHull(geometry, previousPoint, point,
                Math.min(previousPoint.y, point.y) + GROUND_MARGIN,
                Math.max(previousPoint.y, point.y) + HEIGHT)))) {
            supported = false;
            break;
          }
          previousPoint = point;
          previousFloor = floor;
        }
        if (supported) return true;
      }
      return false;
    },
  };
  return geometry;
}

function connectedPolygons(navMesh, ref, recast, boundaries = null) {
  const { tile } = navMesh.getTileAndPolyByRefUnsafe(ref);
  const base = navMesh.getPolyRefBase(tile);
  const seen = new Set([ref]);
  const pending = [ref];
  while (pending.length) {
    const current = pending.pop();
    const polygon = tile.polys(current - base);
    const vertices = Array.from({ length: polygon.vertCount() }, (_, i) => {
      const index = 3 * polygon.verts(i);
      return { x: tile.verts(index), y: tile.verts(index + 1), z: tile.verts(index + 2) };
    });
    const center = vertices.reduce((sum, point) => ({
      x: sum.x + point.x / vertices.length, z: sum.z + point.z / vertices.length,
    }), { x: 0, z: 0 });
    for (let i = 0; i < vertices.length; i += 1) {
      const neighbor = polygon.neis(i);
      if (!neighbor) {
        if (boundaries) boundaries.push({ a: vertices[i], b: vertices[(i + 1) % vertices.length], center });
      } else if (!(neighbor & recast.Detour.DT_EXT_LINK)) {
        const next = base + neighbor - 1;
        if (!seen.has(next)) {
          seen.add(next);
          pending.push(next);
        }
      }
    }
  }
  return seen;
}

const horizontal = (a, b) => Math.hypot(a.x - b.x, a.z - b.z);
const stepToward = (point, dx, dz, distance) => ({
  x: point.x + dx * distance, y: point.y, z: point.z + dz * distance,
});

function onPolygon(query, ref, position) {
  const { success, closestPoint: point } = query.closestPointOnPoly(ref, position);
  return success && horizontal(point, position) < .01 ? { ref, point } : null;
}

function onComponent(query, position, component, height) {
  const nearby = query.queryPolygons(position, { x: .01, y: height, z: .01 });
  if (!nearby.success) return null;
  let best = null;
  for (const ref of nearby.polyRefs) {
    if (!component.has(ref)) continue;
    const candidate = onPolygon(query, ref, position);
    if (!candidate) continue;
    const difference = Math.abs(candidate.point.y - position.y);
    if (difference <= height && (!best || difference < best.difference)) best = { ...candidate, difference };
  }
  return best;
}

function findLanding(query, target, launch, maxDrop, accepts, recast, verifiedWalk) {
  if (maxDrop <= STEP || (verifiedWalk && horizontal(target, verifiedWalk.center) > verifiedWalk.radius)) {
    return null;
  }
  const nearby = query.queryPolygons(
    { ...target, y: launch.y - (maxDrop + STEP) / 2 },
    { x: .01, y: (maxDrop - STEP) / 2, z: .01 },
  );
  if (!nearby.success || recast.statusDetail(nearby.status, recast.Detour.DT_BUFFER_TOO_SMALL)) return null;
  let highest = null;
  for (const ref of nearby.polyRefs) {
    if (!accepts(ref)) continue;
    const candidate = onPolygon(query, ref, target);
    if (!candidate) continue;
    if (verifiedWalk && Math.hypot(horizontal(candidate.point, verifiedWalk.center),
      candidate.point.y - verifiedWalk.center.y) > verifiedWalk.radius) continue;
    const fall = launch.y - candidate.point.y;
    if (fall > STEP && fall <= maxDrop && (!highest || candidate.point.y > highest.point.y)) highest = candidate;
  }
  return highest;
}

function clearStandingHull(geometry, a, b, low, high, radius = RADIUS) {
  const sections = Math.max(1, Math.ceil(horizontal(a, b) / 25));
  for (let i = 0; i < sections; i += 1) {
    const x0 = a.x + (b.x - a.x) * i / sections;
    const z0 = a.z + (b.z - a.z) * i / sections;
    const x1 = a.x + (b.x - a.x) * (i + 1) / sections;
    const z1 = a.z + (b.z - a.z) * (i + 1) / sections;
    if (!geometry.clear(
      [Math.min(x0, x1) - radius, low, Math.min(z0, z1) - radius],
      [Math.max(x0, x1) + radius, high, Math.max(z0, z1) + radius],
    )) return false;
  }
  return true;
}

function findRunup(query, launch, dx, dz, source) {
  const target = stepToward(launch.point, dx, dz, -RUNUP);
  const runup = onComponent(query, target, source, 15);
  if (!runup) return null;
  const ray = query.raycast(runup.ref, runup.point, launch.point);
  return ray.success && ray.t >= 1 ? runup : null;
}

function jumpClear(geometry, launch, crossing, { gravity, jumpVelocity }, minSpeed, maxSpeed) {
  const length = horizontal(launch, crossing);
  const sections = Math.max(1, Math.ceil(length / 15));
  const heightAt = (time) => launch.y + time * (jumpVelocity - gravity * time / 2);
  const apex = jumpVelocity / gravity;
  for (let i = 0; i < sections; i += 1) {
    const first = i / sections;
    const last = (i + 1) / sections;
    const from = Math.max(0, length * first - INPUT_MARGIN) / maxSpeed;
    const to = (length * last + INPUT_MARGIN) / minSpeed;
    const low = Math.min(heightAt(from), heightAt(to));
    if (low < launch.y - GROUND_MARGIN) return false;
    const high = from <= apex && apex <= to ? heightAt(apex) : Math.max(heightAt(from), heightAt(to));
    const point = (ratio) => ({
      x: launch.x + (crossing.x - launch.x) * ratio, z: launch.z + (crossing.z - launch.z) * ratio,
    });
    if (!clearStandingHull(geometry, point(first), point(last),
      Math.max(low, launch.y + GROUND_MARGIN), high + HEIGHT)) {
      return false;
    }
  }
  return true;
}

function crossingPlan(query, launch, landing, dx, dz, destination, geometry, physics, recast, allowJump, verifiedWalk) {
  const speed = physics.groundSpeed;
  const minSpeed = speed - SPEED_TOLERANCE;
  const maxSpeed = speed + SPEED_TOLERANCE;
  const braking = physics.airAcceleration * speed;
  const shortBrake = minSpeed ** 2 / (2 * braking);
  const longBrake = maxSpeed ** 2 / (2 * braking) + maxSpeed * .02;
  const crossing = stepToward({ ...landing, y: launch.y }, dx, dz, -(shortBrake + longBrake) / 2);
  const uncertainty = (longBrake - shortBrake) / 2 + INPUT_MARGIN;
  const early = stepToward(crossing, dx, dz, -INPUT_MARGIN);
  const late = stepToward(landing, dx, dz, uncertainty);
  const earlyLanding = stepToward(landing, dx, dz, -uncertainty);
  const landingClear = (limit) => [earlyLanding, late].every((point) => {
    const floor = findLanding(query, point, launch, limit, (ref) => destination.has(ref), recast, verifiedWalk);
    return floor && Math.abs(floor.point.y - landing.y) <= 15;
  });
  if ((early.x - launch.x) * dx + (early.z - launch.z) * dz <= 0 ||
      !landingClear(verifiedWalk?.maxDrop ?? physics.maxDrop)) return null;
  const bottom = landing.y + GROUND_MARGIN;
  if (clearStandingHull(geometry, launch, crossing, launch.y + GROUND_MARGIN, launch.y + HEIGHT) &&
      clearStandingHull(geometry, early, late, bottom, launch.y + HEIGHT)) {
    let handoff;
    const from = 40;
    const to = Math.min(60, horizontal(launch, crossing) - 45);
    if (verifiedWalk && to > from) {
      // A wider suffix can accept a grounded overshoot without steering back to launch.
      const entry = stepToward(launch, dx, dz, from);
      const top = launch.y + 20 + HEIGHT;
      if (clearStandingHull(geometry, entry, crossing, launch.y + GROUND_MARGIN, top, RADIUS + 8) &&
          clearStandingHull(geometry, early, late, bottom, top, RADIUS + 8)) {
        handoff = [from, to];
      }
    }
    return { crossing, kind: 'drop', handoff };
  }
  const jumpHeight = physics.jumpVelocity ** 2 / (2 * physics.gravity);
  if (allowJump && jumpHeight > GROUND_MARGIN && launch.y - landing.y <= physics.maxJumpDrop &&
      (physics.maxJumpDrop === physics.maxDrop || landingClear(physics.maxJumpDrop)) &&
      clearStandingHull(geometry, early, late, bottom, launch.y + jumpHeight + HEIGHT) &&
      jumpClear(geometry, launch, crossing, physics, minSpeed, maxSpeed)) {
    const time = horizontal(launch, crossing) / speed;
    crossing.y = launch.y + time * (physics.jumpVelocity - physics.gravity * time / 2);
    return { crossing, kind: 'jump' };
  }
  return null;
}

function nearHint(edge, { from, to }) {
  if (Math.abs(edge.y - from.y) > HINT_HEIGHT) return false;
  const dx = to.x - from.x;
  const dz = to.z - from.z;
  const span = dx * dx + dz * dz;
  if (!span) return horizontal(edge, from) <= HINT_WIDTH;
  const t = Math.max(0, Math.min(1, ((edge.x - from.x) * dx + (edge.z - from.z) * dz) / span));
  return Math.hypot(edge.x - from.x - t * dx, edge.z - from.z - t * dz) <= HINT_WIDTH;
}

function* boundarySamples(boundaries) {
  for (const { a, b, center } of boundaries) {
    const length = horizontal(a, b);
    if (length < 1) continue;
    let dx = (b.z - a.z) / length;
    let dz = (a.x - b.x) / length;
    if ((center.x - a.x) * dx + (center.z - a.z) * dz > 0) {
      dx = -dx;
      dz = -dz;
    }
    const sections = Math.ceil(length / EDGE_STEP);
    for (let i = 0; i < sections; i += 1) {
      const fraction = (i + .5) / sections;
      const edge = {
        x: a.x + (b.x - a.x) * fraction,
        y: a.y + (b.y - a.y) * fraction,
        z: a.z + (b.z - a.z) * fraction,
      };
      yield { edge, dx, dz };
    }
  }
}

function* prioritizeSamples(samples, hints, start, goal) {
  const preferred = [];
  const remaining = [];
  for (const sample of samples) {
    if (hints.some(hint => nearHint(sample.edge, hint))) {
      const bound = horizontal(start, sample.edge) + horizontal(sample.edge, goal);
      preferred.push({ ...sample, bound });
    } else {
      remaining.push(sample);
    }
  }
  yield* preferred.sort((a, b) => a.bound - b.bound);
  yield* remaining;
}

function collectDrops({ query, origin, end, source, destination, componentFor, excluded,
  recast, findRoute, geometry, physics, verifiedWalk, avoid, hints = [] }) {
  const { maxDrop, groundSpeed, airAcceleration } = physics;
  const best = new Map();
  const accepts = destination ? (ref) => destination.polygons.has(ref) :
    (ref) => !source.polygons.has(ref) && !excluded.has(componentFor(ref));
  const samples = boundarySamples(source.boundaries);
  const ordered = hints.length ? prioritizeSamples(samples, hints, origin.point, end.point) : samples;
  for (const { edge, dx, dz, bound } of ordered) {
    // Every direct candidate must pass through the sampled boundary.
    if (destination && (bound ?? (horizontal(origin.point, edge) + horizontal(edge, end.point))) >=
        (best.get(destination)?.length ?? Infinity)) continue;
    for (const inset of TAKEOFF_INSETS) {
      const launch = onComponent(query, stepToward(edge, dx, dz, -inset), source.polygons, 60);
      if (!launch) continue;
      const runup = findRunup(query, launch, dx, dz, source.polygons);
      if (!runup && inset !== TAKEOFF_INSETS[0]) continue;
      const approachStart = runup ?? launch;
      const runupLength = runup ? RUNUP : 0;
      let approach = null;
      for (const distance of LANDING_DISTANCES) {
        const target = stepToward(edge, dx, dz, distance);
        const minimum = horizontal(origin.point, approachStart.point) + runupLength +
          horizontal(launch.point, target) + (end ? horizontal(target, end.point) : 0);
        if (destination && minimum >= (best.get(destination)?.length ?? Infinity)) continue;
        let landing = findLanding(query, target, launch.point, maxDrop, accepts, recast);
        let walk = null;
        if (!landing && verifiedWalk && verifiedWalk.maxDrop > maxDrop) {
          landing = findLanding(query, target, launch.point, verifiedWalk.maxDrop, accepts, recast, verifiedWalk);
          walk = verifiedWalk;
        }
        if (!landing) continue;
        const arrival = destination ?? componentFor(landing.ref);
        if (minimum >= (best.get(arrival)?.length ?? Infinity)) continue;
        if (avoid.some((pair) => [
          [pair.launch, launch.point], [pair.landing, landing.point],
        ].every(([previous, candidate]) => horizontal(previous, candidate) < 45 &&
          Math.abs(previous.y - candidate.y) < 35))) continue;
        const maneuver = crossingPlan(query, launch.point, landing.point, dx, dz, arrival.polygons,
          geometry, physics, recast, Boolean(runup) && !walk, walk);
        if (!maneuver) continue;
        approach ??= findRoute(query, origin, approachStart, recast);
        if (!approach) break;
        const route = end ? findRoute(query, landing, end, recast) : null;
        if (end && !route) continue;
        const length = approach.length + runupLength + horizontal(launch.point, landing.point) + (route?.length ?? 0);
        if (length < (best.get(arrival)?.length ?? Infinity)) {
          best.set(arrival, {
            ...maneuver, approach, launch: launch.point, landing: landing.point,
            entry: landing, speed: groundSpeed, speedTolerance: SPEED_TOLERANCE, airAcceleration, length,
            verifiedWalk: Boolean(walk),
          });
        }
      }
    }
  }
  return best;
}

export function planDrop({ query, navMesh, origin, end, recast, findRoute, geometry, physics, verifiedWalk,
  avoid = [], hints = [] }) {
  const { gravity, jumpVelocity, maxDrop, maxJumpDrop, groundSpeed, airAcceleration } = physics ?? {};
  if (!geometry || ![gravity, jumpVelocity, maxDrop, maxJumpDrop, groundSpeed, airAcceleration].every(Number.isFinite) ||
      gravity <= 0 || jumpVelocity < 0 || maxJumpDrop < 0 || maxJumpDrop > maxDrop ||
      Math.max(maxDrop, verifiedWalk?.maxDrop ?? 0) <= STEP ||
      groundSpeed <= SPEED_TOLERANCE || airAcceleration <= 0) return null;
  // The baked meshes are single-tile; neighboring polygon indices are local.
  if (navMesh.getMaxTiles() !== 1) return null;
  const components = new Map();
  function componentFor(ref) {
    if (!components.has(ref)) {
      const boundaries = [];
      const polygons = connectedPolygons(navMesh, ref, recast, boundaries);
      const component = { polygons, boundaries };
      for (const polygon of polygons) components.set(polygon, component);
    }
    return components.get(ref);
  }
  const source = componentFor(origin.ref);
  const destination = componentFor(end.ref);
  if (source === destination) return null;
  const args = { query, recast, findRoute, geometry, physics, verifiedWalk, avoid, componentFor };
  const matchingHints = hints.filter(({ from, to }) => from.y > to.y &&
    onComponent(query, from, source.polygons, HINT_HEIGHT) && onComponent(query, to, destination.polygons, HINT_HEIGHT));
  const direct = collectDrops({ ...args, origin, end, source, destination, hints: matchingHints }).get(destination);
  if (direct) return { ...direct, dropCount: 1 };

  // A lower floor may be a landing stage. Search only collision-checked,
  // directed links and visit floors in hop order, so a cheaper long chain
  // cannot consume the hop budget for a floor reachable in fewer descents.
  const settled = new Set();
  const queue = new Map([[source, { origin, length: 0, dropCount: 0, first: null }]]);
  const preferred = (a, b) => a.dropCount < b.dropCount || (a.dropCount === b.dropCount && a.length < b.length);
  while (queue.size && settled.size < MAX_DROP_COMPONENTS) {
    const [component, current] = [...queue].reduce((a, b) => preferred(b[1], a[1]) ? b : a);
    queue.delete(component);
    settled.add(component);
    if (component === destination) {
      const route = findRoute(query, current.origin, end, recast);
      if (route) return { ...current.first, length: current.length + route.length, dropCount: current.dropCount };
      continue;
    }
    if (current.dropCount >= MAX_DROP_HOPS) continue;
    const next = collectDrops({ ...args, origin: current.origin, source: component, excluded: settled });
    for (const [arrival, transition] of next) {
      const candidate = { origin: transition.entry, length: current.length + transition.length,
        dropCount: current.dropCount + 1, first: current.first ?? transition };
      const queued = queue.get(arrival);
      if (!queued || preferred(candidate, queued)) queue.set(arrival, candidate);
    }
  }
  return null;
}
