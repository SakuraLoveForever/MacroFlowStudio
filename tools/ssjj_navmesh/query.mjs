import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { basename } from 'node:path';
import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';
import { loadDropGeometry, planDrop, RADIUS, STEP, WALK_CONNECTION_DISTANCE } from './drop.mjs';
import { buildWalkingGraph, shortestWalk } from './walking-graph.mjs';

const START_HORIZONTAL = 0.001;
const START_HEIGHT = 15;
const START_RECOVERY_INSET = 16;
const EXIT_SNAP = 45;
const MAX_LEG = 800;
const MAX_POLYS = 4096;
const DETAIL_SPACING = 45;
const DETAIL_ERROR = 5;
const MAX_DETAIL_SAMPLES = 16384;
const MAX_WORKER_REQUEST_BYTES = 16384;
const WALK_CHECK_DISTANCE = 180;
const WALK_PREFIX_DISTANCE = 120;
const NETWORK_LINK_DISTANCE = 4000;
const NETWORK_MESH_PRECISION = .02;
const NETWORK_REJOIN_DISTANCE = 120;
const COURSE_SWEEP_DISTANCE = 120;
const STAIR_HEIGHT_PROBES = [12, -12, 24, -24];

const yUp = ([x, y, z]) => ({ x: -y, y: z, z: x });
const ssjj = ({ x, y, z }) => [z, -x, y];
const validPosition = (point) => Array.isArray(point) && point.length === 3 &&
  point.every((value) => Number.isFinite(value) && Math.abs(value) < 1e8);
const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);

function complete(result, { Detour, statusDetail }) {
  return result.success && ![
    Detour.DT_PARTIAL_RESULT, Detour.DT_BUFFER_TOO_SMALL, Detour.DT_OUT_OF_NODES,
  ].some((flag) => statusDetail(result.status, flag));
}

function nearbyPoints(query, position, horizontal, height, recast) {
  const nearby = query.queryPolygons(position, { x: horizontal, y: height, z: horizontal });
  if (!complete(nearby, recast)) return [];

  // Detour's nearest-poly score discounts height differences within its climb limit.
  // Compare actual distances so stacked polygons cannot tie under that discount.
  const points = [];
  for (const ref of nearby.polyRefs) {
    const { success, closestPoint: point } = query.closestPointOnPoly(ref, position);
    if (!success || Math.hypot(point.x - position.x, point.z - position.z) > horizontal ||
        Math.abs(point.y - position.y) > height) continue;
    points.push({ ref, point, separation: distance(point, position) });
  }
  return points.sort((a, b) => a.separation - b.separation);
}

function snap(query, position, horizontal, height, recast) {
  return nearbyPoints(query, position, horizontal, height, recast)[0];
}

function* recoverStarts(query, start, geometry, recast, groundedStart) {
  for (const candidate of nearbyPoints(query, start, WALK_CONNECTION_DISTANCE, START_HEIGHT, recast)) {
    const { ref, point } = candidate;
    const dx = point.x - start.x;
    const dz = point.z - start.z;
    const gap = Math.hypot(dx, dz);
    // Aim inside the polygon so the walking controller cannot finish the
    // connector just outside the edge within its waypoint tolerance.
    if (gap > START_HORIZONTAL && gap + START_RECOVERY_INSET <= WALK_CONNECTION_DISTANCE) {
      const scale = START_RECOVERY_INSET / gap;
      const inset = { x: point.x + dx * scale, y: point.y, z: point.z + dz * scale };
      const { success, closestPoint, isPointOverPoly } = query.closestPointOnPoly(ref, inset);
      if (success && isPointOverPoly && geometry.walkConnection(start, closestPoint, groundedStart)) {
        yield { ref, point: closestPoint };
        continue;
      }
    }
    if (geometry.walkConnection(start, point, groundedStart)) yield candidate;
  }
  if (groundedStart) {
    // Look directly below the live hull. The wider search cannot authorize a
    // horizontal connector or a floor whose verified standing height disagrees.
    for (const candidate of nearbyPoints(query, start, START_HORIZONTAL, 90, recast)) {
      const height = geometry.rampStandingHeight(candidate.point);
      if (height !== null && Math.abs(start.y - height) <= DETAIL_ERROR) yield candidate;
    }
  }
}

function surfaceHeight(query, ref, position) {
  const { success, closestPoint: point } = query.closestPointOnPoly(ref, position);
  // Portal points can be microscopically outside a polygon after float rounding.
  if (!success || Math.hypot(point.x - position.x, point.z - position.z) > .01) return null;
  return Number.isFinite(point.y) ? point.y : null;
}

function appendSurfaceLeg(points, samples, first, last) {
  // Simplify height only. Every sample is on the original horizontal leg.
  const start = samples[first];
  const end = samples[last];
  const length = distance(start, end);
  let split = length > MAX_LEG;
  for (let i = first + 1; i < last && !split; i += 1) {
    const height = start.y + (end.y - start.y) * (i - first) / (last - first);
    split = Math.abs(samples[i].y - height) > DETAIL_ERROR;
  }
  if (split) {
    if (last - first === 1) return Infinity;
    const middle = Math.floor((first + last) / 2);
    return appendSurfaceLeg(points, samples, first, middle) + appendSurfaceLeg(points, samples, middle, last);
  }
  points.push(ssjj(end));
  return length;
}

function dijkstraCorridor(start, end, recast, graph) {
  const path = shortestWalk(graph, start.ref, end.ref);
  if (!path) return null;
  const polys = new recast.UnsignedIntArray();
  try {
    polys.copy(path);
    return { success: true, status: recast.Detour.DT_SUCCESS, polys };
  } catch (error) {
    polys.destroy();
    throw error;
  }
}

function findRoute(query, start, end, recast, options = { algorithm: 'astar' }) {
  const { Detour } = recast;
  const corridor = options.algorithm === 'dijkstra' ? dijkstraCorridor(start, end, recast, options.walkingGraph) :
    query.findPath(start.ref, end.ref, start.point, end.point, { maxPathPolys: options.maxPolys ?? MAX_POLYS });
  if (!corridor) return null;
  try {
    if (!complete(corridor, recast) || !corridor.polys.size ||
        corridor.polys.get(corridor.polys.size - 1) !== end.ref) return null;

    const path = query.findStraightPath(start.point, end.point, corridor.polys, {
      maxStraightPathPoints: corridor.polys.size + 2,
      straightPathOptions: Detour.DT_STRAIGHTPATH_ALL_CROSSINGS,
    });
    const { straightPath, straightPathFlags: flags, straightPathRefs, straightPathCount: count } = path;
    try {
      if (!complete(path, recast) || !count || !(flags.get(count - 1) & Detour.DT_STRAIGHTPATH_END)) return null;

      const points = [];
      let length = 0;
      let previous = null;
      let previousRef = start.ref;
      let samplesLeft = Math.max(MAX_DETAIL_SAMPLES, corridor.polys.size * 2);
      for (let i = 0; i < count; i += 1) {
        // The movement executor can follow connected walking polygons only.
        if (flags.get(i) & Detour.DT_STRAIGHTPATH_OFFMESH_CONNECTION) return null;
        const point = { x: straightPath.get(3 * i), y: straightPath.get(3 * i + 1), z: straightPath.get(3 * i + 2) };
        if (i === count - 1 && !(distance(point, end.point) < .1)) return null;
        const ref = straightPathRefs.get(i);
        if (previous !== null) {
          // Each straight-path ref is the polygon entered at that portal. The
          // previous ref therefore owns the interior of this horizontal leg.
          const height = i === count - 1 ? end.point.y :
            surfaceHeight(query, previousRef, point) ?? surfaceHeight(query, ref, point);
          if (height === null) return null;
          point.y = height;
          const horizontal = Math.hypot(point.x - previous.x, point.z - previous.z);
          if (!Number.isFinite(horizontal)) return null;
          const segments = Math.max(1, Math.ceil(horizontal / DETAIL_SPACING));
          samplesLeft -= segments;
          if (samplesLeft < 0) return null;
          const samples = [previous];
          for (let j = 1; j < segments; j += 1) {
            const t = j / segments;
            const sample = {
              x: previous.x + (point.x - previous.x) * t,
              y: previous.y + (point.y - previous.y) * t,
              z: previous.z + (point.z - previous.z) * t,
            };
            const sampleHeight = surfaceHeight(query, previousRef, sample);
            if (sampleHeight === null) return null;
            sample.y = sampleHeight;
            samples.push(sample);
          }
          samples.push(point);
          length += appendSurfaceLeg(points, samples, 0, samples.length - 1);
          if (!Number.isFinite(length)) return null;
        } else {
          points.push(ssjj(point));
        }
        previous = point;
        previousRef = ref;
      }
      if (points.length === 1) points.push(points[0]);
      return { points, length, corridor: Array.from(corridor.polys.toTypedArray()) };
    } finally {
      straightPath.destroy();
      flags.destroy();
      straightPathRefs.destroy();
    }
  } finally {
    corridor.polys.destroy();
  }
}

function moveBlockedCorner(points, query, geometryFolder, recast) {
  for (let i = 1; i + 1 < points.length; i += 1) {
    const [before, corner, after] = points.slice(i - 1, i + 2).map(yUp);
    const inLength = Math.hypot(corner.x - before.x, corner.z - before.z);
    const outLength = Math.hypot(after.x - corner.x, after.z - corner.z);
    if (inLength < 15 || inLength > 60 || outLength < 60 ||
        Math.max(before.y, corner.y, after.y) - Math.min(before.y, corner.y, after.y) > DETAIL_ERROR) continue;
    const inX = (corner.x - before.x) / inLength;
    const inZ = (corner.z - before.z) / inLength;
    const outX = (after.x - corner.x) / outLength;
    const outZ = (after.z - corner.z) / outLength;
    const dot = inX * outX + inZ * outZ;
    if (dot < 0 || dot > Math.cos(Math.PI / 6)) continue;

    // Check only one short corner. Detour's polygon ray can miss a standing-hull collision.
    let geometry;
    try {
      geometry = loadDropGeometry(geometryFolder, corner);
    } catch {
      return points;
    }
    if (geometry.walkConnection(before, corner)) return points;
    const sign = Math.sign(inX * outZ - inZ * outX);
    const shift = sign * 24 / Math.hypot(inX + outX, inZ + outZ);
    const shifted = snap(query, {
      x: corner.x + (inZ + outZ) * shift,
      y: corner.y,
      z: corner.z - (inX + outX) * shift,
    }, START_HORIZONTAL, DETAIL_ERROR, recast);
    const resume = snap(query, {
      x: corner.x + 50 * outX,
      y: corner.y + 50 * (after.y - corner.y) / outLength,
      z: corner.z + 50 * outZ,
    }, START_HORIZONTAL, DETAIL_ERROR, recast);
    const start = snap(query, before, START_HORIZONTAL, DETAIL_ERROR, recast);
    if (!start || !shifted || !resume || !geometry.walkConnection(before, shifted.point) ||
        !geometry.walkConnection(shifted.point, resume.point)) return points;
    const clear = (from, to) => {
      const ray = query.raycast(from.ref, from.point, to);
      // The WASM raycast omits the optional polygon buffer. Its hit parameter
      // still covers the ray, while the standing-hull checks verify the floor.
      return ray.success && ray.t >= 1;
    };
    if (clear(start, shifted.point) && clear(shifted, resume.point) && clear(resume, after)) {
      return [...points.slice(0, i), ssjj(shifted.point), ssjj(resume.point), ...points.slice(i + 1)];
    }
    return points;
  }
  return points;
}

async function loadNavigation(meshPath) {
  const bytes = readFileSync(meshPath);
  if (bytes.length < 40 || bytes.toString('ascii', 0, 4) !== 'TESM' || bytes.readUInt32LE(4) !== 1) {
    throw new Error('地图 NavMesh 格式无效，请重新生成');
  }
  const require = createRequire(new URL('../../.deps/ssjj-navmesh/package.json', import.meta.url));
  const recast = await import(pathToFileURL(require.resolve('recast-navigation')));
  const { init, importNavMesh } = recast;
  await init();
  const { navMesh } = importNavMesh(bytes);
  let polygonCount = 0;
  for (let index = 0; index < navMesh.getMaxTiles(); index += 1) {
    polygonCount += navMesh.getTile(index).header()?.polyCount() ?? 0;
  }
  return { navMesh, recast, polygonCount,
    communications: basename(meshPath) === '126002.navmesh' };
}

function collisionGeometry(navigation, folder) {
  if (navigation.collision?.folder !== folder) {
    navigation.collision = { folder, data: loadDropGeometry(folder) };
  }
  return navigation.collision.data;
}

function standingMeshHeight(query, geometry, ref, point, anchor, low, high) {
  const clear = (height) => {
    const feet = { ...anchor, y: height };
    return height !== null && height >= low && height <= high && geometry.standingClear(feet, feet);
  };
  const direct = geometry.supportHeight(point);
  if (clear(direct)) return direct;
  // Only look for a higher footprint on an incline of this very polygon, not
  // on a nearby wall or another floor at the same minimap position.
  if (!meshIncline(query, ref, point)) return null;
  for (const offset of STAIR_HEIGHT_PROBES) {
    const y = geometry.supportHeight({ ...point, y: point.y + offset });
    if (clear(y) && Math.abs(y - point.y) <= STEP) return y;
  }
  return null;
}

function meshIncline(query, ref, point) {
  return [[-4, 0], [4, 0], [0, -4], [0, 4]].some(([dx, dz]) => {
    const height = surfaceHeight(query, ref, { ...point, x: point.x + dx, z: point.z + dz });
    return height !== null && Math.abs(height - point.y) > NETWORK_MESH_PRECISION;
  });
}

function standingPoint(query, geometry, recast, p, checkFootprint = false) {
  for (const { ref, point } of nearbyPoints(query, p, START_HORIZONTAL, 90, recast)) {
    const y = checkFootprint ? standingMeshHeight(query, geometry, ref, point, p, p.y - START_HEIGHT, p.y + START_HEIGHT) :
      geometry.supportHeight(point);
    if (y !== null && Math.abs(y - p.y) <= START_HEIGHT) return { ref, point, feet: { ...p, y } };
  }
  return null;
}

function rayReaches(query, recast, first, last) {
  return nearbyPoints(query, first.point, START_HORIZONTAL, DETAIL_ERROR, recast).some(({ ref, point }) => {
    const ray = query.raycast(ref, point, last.point);
    return ray.success && ray.t >= 1;
  });
}

function checkedLeg(query, geometry, recast, a, b, { margin = 0, flat = false } = {}) {
  const length = Math.hypot(b.x - a.x, b.z - a.z);
  if (length > WALK_CHECK_DISTANCE) return false;
  const standing = (point) => standingPoint(query, geometry, recast, point);
  const from = standing(a);
  const to = standing(b);
  if (!from || !to || (flat && Math.abs(to.feet.y - from.feet.y) > DETAIL_ERROR) ||
      !rayReaches(query, recast, from, to)) return false;
  // Detour's surface ray ignores the destination height. Check that the
  // selected polygon (not another floor at the same XY) is locally reachable.
  const corridor = query.findPath(from.ref, to.ref, from.point, to.point, { maxPathPolys: 32 });
  try {
    if (!complete(corridor, recast) || !corridor.polys.size ||
        corridor.polys.get(corridor.polys.size - 1) !== to.ref) return false;
  } finally {
    corridor.polys.destroy();
  }
  let previous = from.feet;
  const count = Math.max(1, Math.ceil(length / 5));
  for (let i = 1; i <= count; i += 1) {
    const ratio = i / count;
    const point = { x: a.x + (b.x - a.x) * ratio, y: a.y + (b.y - a.y) * ratio, z: a.z + (b.z - a.z) * ratio };
    const feet = (i === count ? to : standing(point))?.feet;
    if (!feet || Math.abs(feet.y - previous.y) > 12 || (flat && Math.abs(feet.y - from.feet.y) > DETAIL_ERROR) ||
        !geometry.standingClear(previous, feet, margin)) return false;
    if (flat && ![[-8, 0], [8, 0], [0, -8], [0, 8]].every(([dx, dz]) =>
      snap(query, { x: feet.x + dx, y: feet.y, z: feet.z + dz }, START_HORIZONTAL, DETAIL_ERROR, recast))) return false;
    previous = feet;
  }
  return true;
}

function linkSupportHeight(geometry, point, slope) {
  const direct = geometry.supportHeight(point);
  if (direct !== null || !slope) return direct;
  // The baked ramp smooths over physical stair treads. Probe either side of
  // that height, but never accept a surface more than one walkable step away.
  for (const offset of STAIR_HEIGHT_PROBES) {
    const y = geometry.supportHeight({ ...point, y: point.y + offset });
    if (y !== null && Math.abs(y - point.y) <= STEP) return y;
  }
  return null;
}

function linkSpanClear(geometry, a, b, slope) {
  if (Math.abs(a.y - b.y) > (slope ? STEP : 12)) return false;
  if (geometry.standingClear(a, b)) return true;
  if (!slope) return false;
  // On a verified incline, the hull can step onto a low riser. Continue to
  // check body and head clearance, without relaxing collision on flat ground.
  return [12, 24, 36, STEP].some((rise) => {
    const y = Math.min(a.y, b.y) + rise;
    return y >= Math.max(a.y, b.y) && geometry.standingClear({ ...a, y }, { ...b, y });
  });
}

function straightWalkingLink(query, geometry, recast, start, end, preview) {
  const a = yUp(start), b = yUp(end);
  const dx = b.x - a.x, dz = b.z - a.z;
  const distance = Math.hypot(dx, dz);
  if (!distance || distance > NETWORK_LINK_DISTANCE) return null;
  const from = standingPoint(query, geometry, recast, a, true);
  const to = standingPoint(query, geometry, recast, b, true);
  if (!from || !to || !rayReaches(query, recast, from, to) ||
      (preview && !rayReaches(query, recast, to, from))) return null;
  // Follow the selected floor via Detour's corridor. A straight XY line can
  // contain level sections and ramps; endpoint-to-endpoint Z interpolation
  // does not follow that surface.
  const route = findRoute(query, from, to, recast);
  if (!route) return null;
  let along = 0;
  const profile = [];
  for (const sample of route.points.map(yUp)) {
    const offset = ((sample.x - a.x) * dx + (sample.z - a.z) * dz) / distance;
    const next = Math.max(along, Math.min(distance, offset));
    const point = { x: a.x + dx * next / distance, y: sample.y, z: a.z + dz * next / distance };
    // Remove only floating-point jitter; any horizontal detour rejects the edge.
    if (Math.hypot(sample.x - point.x, sample.z - point.z) > NETWORK_MESH_PRECISION) return null;
    profile.push(point);
    along = next;
  }
  profile[0] = { ...from.point, x: a.x, z: a.z };
  profile[profile.length - 1] = { ...to.point, x: b.x, z: b.z };
  let previous = from.feet;
  for (let i = 1; i < profile.length; i += 1) {
    const p = profile[i - 1], q = profile[i];
    const slope = Math.abs(p.y - q.y) > NETWORK_MESH_PRECISION;
    // The overview is read-only. Flat spans can be sampled less frequently,
    // but every span still gets a swept collision check.
    const spacing = preview && !slope ? DETAIL_SPACING : 5;
    const count = Math.max(1, Math.ceil(Math.hypot(q.x - p.x, q.z - p.z) / spacing));
    for (let j = 1; j <= count; j += 1) {
      const t = j / count;
      const point = { x: p.x + (q.x - p.x) * t, y: p.y + (q.y - p.y) * t, z: p.z + (q.z - p.z) * t };
      const y = i === profile.length - 1 && j === count ? to.feet.y : linkSupportHeight(geometry, point, slope);
      if (y === null) return null;
      const feet = { ...point, y };
      if (!linkSpanClear(geometry, previous, feet, slope)) return null;
      previous = feet;
    }
  }
  // Preserve the selected nodes and the smooth NavMesh height profile, not
  // hundreds of short collision probes on the individual stair treads.
  profile[0] = a;
  profile[profile.length - 1] = b;
  const points = [start];
  const length = appendSurfaceLeg(points, profile, 0, profile.length - 1);
  return Number.isFinite(length) ? points : null;
}

function supportedStandingTrace(geometry, a, b, length) {
  const steps = Math.max(1, Math.ceil(length / 5));
  let previous;
  for (let i = 0; i <= steps; i += 1) {
    const t = i / steps;
    const p = { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t, z: a.z + (b.z - a.z) * t };
    let feet;
    for (const offset of [0, ...STAIR_HEIGHT_PROBES]) {
      const y = geometry.supportHeight({ ...p, y: p.y + offset });
      if (y === null || Math.abs(y - p.y) > START_HEIGHT) continue;
      // The live hull can clear a stair edge above its sampled support height.
      // Check both standing heights against the same support and swept hull.
      for (const height of [y, Math.max(p.y, y)]) {
        const candidate = { ...p, y: height };
        if (geometry.standingClear(candidate, candidate) &&
            (!previous || (Math.abs(candidate.y - previous.y) <= 12 && geometry.standingClear(previous, candidate)))) {
          feet = candidate;
          break;
        }
      }
      if (feet) break;
    }
    if (!feet) return null;
    previous = feet;
  }
  return previous;
}

function checkedNetworkRejoin(query, geometry, recast, a, b) {
  const length = Math.hypot(b.x - a.x, b.z - a.z);
  if (length > NETWORK_REJOIN_DISTANCE || Math.abs(a.y - b.y) > START_HEIGHT) return false;
  const end = standingPoint(query, geometry, recast, b, true);
  if (!end) return false;
  if (geometry.walkConnection(a, end.feet)) return true;
  // Some live stair poses stand outside the eroded NavMesh edge.
  if (!meshIncline(query, end.ref, end.point)) return false;
  const last = supportedStandingTrace(geometry, a, b, length);
  return !!last && Math.abs(last.y - end.feet.y) <= 12 && geometry.standingClear(last, end.feet);
}

function checkedCourseSweep(geometry, a, b, mode) {
  const length = Math.hypot(b.x - a.x, b.z - a.z);
  if (length > COURSE_SWEEP_DISTANCE || Math.abs(a.y - b.y) > COURSE_SWEEP_DISTANCE) return false;
  // Airborne course samples still require swept clearance. Actual landing is
  // checked by the controller from live grounded telemetry.
  if (mode === 'air') return geometry.standingClear(a, b);
  if (supportedStandingTrace(geometry, a, b, length)) return true;

  // A small threshold needs a lift before the standing hull reaches its lip.
  // Require floor support throughout and bound the lift to one game step.
  if (!length) return false;
  const steps = Math.max(1, Math.ceil(length / 5));
  const along = t => ({ x: a.x + (b.x - a.x) * t,
    y: a.y + (b.y - a.y) * Math.max(0, Math.min(1, t)), z: a.z + (b.z - a.z) * t });
  function support(point) {
    const heights = [0, ...STAIR_HEIGHT_PROBES]
      .map(offset => geometry.supportHeight({ ...point, y: point.y + offset }))
      .filter(height => height !== null && Math.abs(height - a.y) <= STEP);
    return Math.max(...heights);
  }
  let high = a.y;
  let floor;
  for (let i = 0; i <= steps; i += 1) {
    floor = support(along(i / steps));
    if (!Number.isFinite(floor)) return false;
    high = Math.max(high, floor);
  }
  // At the edge of the lip the hull can still have contact ahead of or behind its center.
  const edge = Math.max(support(along(1 + RADIUS / length)), support(along(1 - RADIUS / length)));
  high = Math.max(high, edge);
  if (high - floor > STEP) return false;
  const from = { ...a, y: high }, to = { ...b, y: high };
  return geometry.standingClear(a, from) && geometry.standingClear(from, to) &&
    (Math.abs(edge - high) <= 1 || geometry.standingClear(to, { ...b, y: floor }));
}

function startsAlongFailedLeg(a, b, blocked) {
  const dx = b.x - a.x, dz = b.z - a.z;
  const length = Math.hypot(dx, dz);
  if (!length) return false;
  return blocked.some(([from, to]) => {
    const x = to.x - from.x, z = to.z - from.z;
    if (dx * x + dz * z <= .7 * length * Math.hypot(x, z)) return false;
    const t = Math.max(0, Math.min(1, ((from.x - a.x) * dx + (from.z - a.z) * dz) / (length * length)));
    return Math.abs(a.y + (b.y - a.y) * t - from.y) <= 25 &&
      Math.hypot(a.x + dx * t - from.x, a.z + dz * t - from.z) <= 35;
  });
}

function checkedPrefix(points, start, query, geometry, recast, blocked, maxDistance = WALK_PREFIX_DISTANCE) {
  let a = start;
  let remaining = maxDistance;
  for (let i = 1; i < points.length; i += 1) {
    const b = yUp(points[i]);
    if (startsAlongFailedLeg(a, b, blocked)) return false;
    if (geometry && remaining > 0) {
      const length = Math.hypot(b.x - a.x, b.z - a.z);
      const t = length > remaining ? remaining / length : 1;
      const end = { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t, z: a.z + (b.z - a.z) * t };
      if (!checkedLeg(query, geometry, recast, a, end)) return false;
      remaining -= length;
    } else if (!blocked.length) break;
    a = b;
  }
  return true;
}

function sidewaysApproach(query, geometry, recast, start, end, points, adjust, blocked, routeOptions) {
  const next = points.slice(1).map(yUp).find((point) => Math.hypot(point.x - start.x, point.z - start.z) > 5);
  if (!next) return null;
  const dx = next.x - start.x, dz = next.z - start.z;
  const length = Math.hypot(dx, dz);
  for (const offset of [55, -55, 100, -100, 140, -140]) {
    const entry = snap(query, { x: start.x - dz * offset / length, y: start.y, z: start.z + dx * offset / length },
      START_HORIZONTAL, START_HEIGHT, recast);
    if (!entry || startsAlongFailedLeg(start, entry.point, blocked) ||
        !checkedLeg(query, geometry, recast, start, entry.point)) continue;
    const route = findRoute(query, entry, end, recast, routeOptions);
    if (!route) continue;
    const tail = adjust(route.points);
    if (checkedPrefix(tail, yUp(tail[0]), query, geometry, recast, blocked)) return [ssjj(start), ...tail];
  }
  return null;
}

function insetSupportedEdge(points, query, geometry, recast) {
  const base = points.map(yUp);
  const distance = (a, b) => Math.hypot(b.x - a.x, b.z - a.z);
  const exact = (p) => snap(query, p, START_HORIZONTAL, START_HEIGHT, recast);
  const offset = (p, x, z, width) => ({ ...p, x: p.x + x * width, z: p.z + z * width });
  const standing = (p) => {
    const height = geometry.supportHeight(p);
    return height === null ? null : { ...p, y: height };
  };
  const clearance = 12;
  const strips = (a, b) => Math.ceil(distance(a, b) / 5);
  let stripBudget = 512;
  function verified(a, b, margin) {
    const from = exact(a), end = exact(b);
    if (!from || !end) return false;
    const ray = query.raycast(from.ref, from.point, end.point);
    if (!ray.success || ray.t < 1) return false;
    let previous = standing(from.point);
    const count = strips(a, b);
    if (!previous || !count) return false;
    for (let i = 1; i <= count; i += 1) {
      if (!stripBudget) return false;
      stripBudget -= 1;
      const ratio = i / count;
      const sample = standing({ x: a.x + ratio * (b.x - a.x), y: a.y + ratio * (b.y - a.y), z: a.z + ratio * (b.z - a.z) });
      if (!sample || Math.abs(sample.y - previous.y) > 12 || !geometry.standingClear(previous, sample, margin)) return false;
      previous = sample;
    }
    return true;
  }
  for (const width of [16, 24]) {
    const shifted = base.map((p, index) => {
      if (!index || index + 1 === base.length) return null;
      const a = base[index - 1], b = base[index + 1], before = distance(a, p), after = distance(p, b);
      if (Math.min(before, after) < 60) return null;
      const dot = ((p.x - a.x) * (b.x - p.x) + (p.z - a.z) * (b.z - p.z)) / (before * after);
      if (dot < .995) return null;
      const length = distance(a, b), x = (b.z - a.z) / length, z = (a.x - b.x) / length;
      const left = exact(offset(p, x, z, 12)), right = exact(offset(p, x, z, -12));
      if (Boolean(left) === Boolean(right)) return null;
      const feet = standing(p);
      if (!feet || !geometry.standingClear(feet, feet) || geometry.standingClear(feet, feet, clearance)) return null;
      const candidate = exact(offset(p, x, z, left ? width : -width));
      const newFeet = candidate && standing(candidate.point);
      return newFeet && geometry.standingClear(newFeet, newFeet, clearance) ? candidate.point : null;
    });
    let last = 0;
    for (let first = 1; first + 1 < base.length; first += 1) {
      if (!shifted[first]) continue;
      if (first > last) {
        last = first;
        while (shifted[last + 1]) last += 1;
        first = Math.max(first, last - 40);  // Every accepted candidate leg spans at least 60 units.
      }
      if (last === first) continue;
      const span = [base[first - 1], ...shifted.slice(first, last + 1), base[last + 1]];
      const count = span.slice(1).reduce((sum, point, i) => sum + strips(span[i], point), 0);
      if (count > stripBudget) continue;
      if (span.slice(1).every((point, i) =>
        verified(span[i], point, i > 0 && i + 2 < span.length ? clearance : 0))) {
        return [...points.slice(0, first), ...shifted.slice(first, last + 1).map(ssjj), ...points.slice(last + 1)];
      }
    }
  }
  return points;
}

function communicationsEastApproach(query, origin, goal, collision, recast, adjust, routeOptions) {
  // The east spawn's direct corridor takes the near side of the ramp and can
  // overshoot onto its raised lip. The lower approach from the west spawn was
  // traversed in-game to this exit. Check the new flat legs and the turn into it.
  const anchor = snap(query, yUp([4859, 5506, 105.66]), START_HORIZONTAL, START_HEIGHT, recast);
  const prefix = anchor && findRoute(query, origin, anchor, recast, routeOptions);
  const continuation = prefix && prefix.length <= 1150 && findRoute(query, anchor, goal, recast, routeOptions);
  if (!continuation) return null;
  const tail = adjust(continuation.points);
  const approach = [...prefix.points.slice(0, -1), ...tail.slice(0, 2)].map(yUp);
  for (let i = 1; i < approach.length; i += 1) {
    const a = approach[i - 1], b = approach[i];
    // A portal can belong to either polygon. A ray must enter the outgoing
    // polygon and reach the next waypoint on the same layer.
    if (!nearbyPoints(query, a, START_HORIZONTAL, DETAIL_ERROR, recast).some(({ ref, point }) => {
      const ray = query.raycast(ref, point, b);
      return ray.success && ray.t >= 1;
    })) return null;
    const count = Math.max(1, Math.ceil(Math.hypot(b.x - a.x, b.z - a.z) / 5));
    let previous;
    for (let j = 0; j <= count; j += 1) {
      const t = j / count;
      const point = { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t, z: a.z + (b.z - a.z) * t };
      const height = collision.supportHeight(point);
      if (height === null || Math.abs(height - origin.point.y) > 6) return null;
      point.y = height;
      if (previous && !collision.standingClear(previous, point, 24)) return null;
      previous = point;
    }
  }
  return [...prefix.points.slice(0, -1), ...tail];
}

function resolveRoutePoint(navigation, xy, heightRange, geometryFolder) {
  if (!Array.isArray(xy) || xy.length !== 2 || !xy.every(Number.isFinite) ||
      !Array.isArray(heightRange) || heightRange.length !== 2 || !heightRange.every(Number.isFinite) ||
      heightRange[0] >= heightRange[1] || heightRange[1] - heightRange[0] > 1e5 ||
      typeof geometryFolder !== 'string' || !geometryFolder) {
    throw new Error('路线点查询参数无效');
  }
  const { navMesh, recast } = navigation;
  const { NavMeshQuery, Raw } = recast;
  const query = new NavMeshQuery(navMesh);
  try {
    const geometry = collisionGeometry(navigation, geometryFolder);
    const [low, high] = heightRange;
    const center = yUp([...xy, (high + low) / 2]);
    const candidates = [];
    for (const { ref, point } of nearbyPoints(query, center, .01, (high - low) / 2, recast)) {
      const height = standingMeshHeight(query, geometry, ref, point, center, low, high);
      if (height !== null && !candidates.some((candidate) => Math.abs(candidate[2] - height) < 8)) {
        candidates.push(ssjj({ ...center, y: height }));
      }
    }
    return { candidates: candidates.sort((a, b) => a[2] - b[2]) };
  } finally {
    query.destroy();
    Raw.destroy(query.defaultFilter.raw);
  }
}

function planRoute(navigation, options) {
  const { navMesh, recast } = navigation;
  const { NavMeshQuery, Raw } = recast;
  if (options.walkingNetwork === true) {
    const { nodes, indices } = navigation.walkingGraph ??= buildWalkingGraph(navMesh, recast.Detour.DT_NULL_LINK);
    const query = new NavMeshQuery(navMesh);
    try {
      return {
        nodes: nodes.map(({ ref, x, y, z }) => {
          const center = { x, y, z };
          const height = surfaceHeight(query, ref, center);
          if (height === null) throw new Error('可走多边形的中心没有有效高度');
          return ssjj({ ...center, y: height }).map(axis => Math.round(axis * 100) / 100);
        }),
        links: nodes.flatMap((node, from) => [...new Set(node.links.map(ref => indices.get(ref)))].flatMap(
          to => to === undefined || to === from ? [] : [[from, to]],
        )),
      };
    } finally {
      query.destroy();
      Raw.destroy(query.defaultFilter.raw);
    }
  }
  const { start, exits, drop, geometryFolder, groundedStart = false, shortcut, blockedWalk = [],
    routePoint, heightRange, walkingLink, walkingRejoin, courseSweep, courseMode,
    linkPreview = false, algorithm = 'astar' } = options;
  if (!['astar', 'dijkstra'].includes(algorithm)) throw new Error('寻路算法无效');
  if (routePoint !== undefined) return resolveRoutePoint(navigation, routePoint, heightRange, geometryFolder);
  const validPair = (pair) => Array.isArray(pair) && pair.length === 2 && pair.every(validPosition);
  if (courseSweep !== undefined) {
    if (!validPair(courseSweep) || !['walk', 'air'].includes(courseMode) ||
        typeof geometryFolder !== 'string' || !geometryFolder) {
      throw new Error('挑战路线短段需要有效坐标、移动方式和地图碰撞数据');
    }
    const [a, b] = courseSweep.map(yUp);
    return { clear: checkedCourseSweep(collisionGeometry(navigation, geometryFolder), a, b, courseMode) };
  }
  if (!Array.isArray(blockedWalk) || blockedWalk.length > 8 || !blockedWalk.every(validPair)) {
    throw new Error('本局不可走路段格式无效');
  }
  const blocked = blockedWalk.map((pair) => pair.map(yUp));
  if (walkingLink !== undefined) {
    if (!validPair(walkingLink) || typeof linkPreview !== 'boolean' ||
        typeof geometryFolder !== 'string' || !geometryFolder) {
      throw new Error('寻路网连线需要两个节点和地图碰撞数据');
    }
    const query = new NavMeshQuery(navMesh);
    try {
      return { points: straightWalkingLink(query, collisionGeometry(navigation, geometryFolder), recast,
        ...walkingLink, linkPreview) };
    } finally {
      query.destroy();
      Raw.destroy(query.defaultFilter.raw);
    }
  }
  if (walkingRejoin !== undefined) {
    if (!validPair(walkingRejoin) || typeof geometryFolder !== 'string' || !geometryFolder) {
      throw new Error('接回寻路网需要两个同层坐标和地图碰撞数据');
    }
    const query = new NavMeshQuery(navMesh);
    try {
      const [a, b] = walkingRejoin.map(yUp);
      return { clear: !startsAlongFailedLeg(a, b, blocked) &&
        checkedNetworkRejoin(query, collisionGeometry(navigation, geometryFolder), recast, a, b) };
    } finally {
      query.destroy();
      Raw.destroy(query.defaultFilter.raw);
    }
  }
  if (shortcut !== undefined) {
    if (!validPair(shortcut) || typeof geometryFolder !== 'string' || !geometryFolder) {
      throw new Error('需要有效的短路段和地图碰撞导出');
    }
    const query = new NavMeshQuery(navMesh);
    try {
      const [a, b] = shortcut.map(yUp);
      return { clear: !startsAlongFailedLeg(a, b, blocked) &&
        checkedLeg(query, collisionGeometry(navigation, geometryFolder), recast, a, b, { margin: 12, flat: true }) };
    } finally {
      query.destroy();
      Raw.destroy(query.defaultFilter.raw);
    }
  }
  if (!validPosition(start) || !Array.isArray(exits) || !exits.length || exits.length > 64 ||
      !exits.every(validPosition) || typeof groundedStart !== 'boolean') {
    throw new Error('需要有效的起点状态和 1 至 64 个撤离点坐标');
  }
  const query = new NavMeshQuery(navMesh, { maxNodes: Math.max(16384, Math.min(65535, navigation.polygonCount + 1)) });
  try {
    const actual = yUp(start);
    let geometry;
    let origin = snap(query, actual, START_HORIZONTAL, START_HEIGHT, recast);
    const offMesh = !origin;
    let remainingStarts;
    if (offMesh && typeof geometryFolder === 'string' && geometryFolder) {
      geometry = loadDropGeometry(geometryFolder, drop ? null : actual);
      remainingStarts = recoverStarts(query, actual, geometry, recast, groundedStart);
      origin = remainingStarts.next().value;
    }
    if (!origin) throw new Error('角色起点不在当前楼层的可走区域内');
    const routeOptions = { algorithm, maxPolys: navigation.polygonCount };
    if (algorithm === 'dijkstra') {
      navigation.walkingGraph ??= buildWalkingGraph(navMesh, recast.Detour.DT_NULL_LINK);
      routeOptions.walkingGraph = navigation.walkingGraph;
    }
    const withStart = (points) => {
      if (!offMesh) return points;
      const first = points[0];
      const coincident = Math.hypot(first[0] - start[0], first[1] - start[1]) <= START_HORIZONTAL;
      return [start, ...(coincident ? points.slice(1) : points)];
    };

    let best = null;
    const goals = [];
    for (const target of exits) {
      const end = snap(query, yUp(target), EXIT_SNAP, EXIT_SNAP, recast);
      if (end) goals.push({ target, end });
    }
    // A safe entry can be on an isolated polygon. Try nearby entries until
    // a complete walking route exists, keeping the closest one for drop search.
    for (let entry = origin; !drop && entry && goals.length; entry = remainingStarts?.next().value) {
      const candidates = [];
      for (const { target, end } of goals) {
        const route = findRoute(query, entry, end, recast, routeOptions);
        if (route) candidates.push({ ...route, target, end });
      }
      candidates.sort((a, b) => a.length - b.length);
      for (const best of candidates) {
        const collision = groundedStart && geometryFolder ? collisionGeometry(navigation, geometryFolder) : null;
        if (blocked.length && !collision) continue;
        const adjust = (points) => {
          if (geometryFolder) points = moveBlockedCorner(points, query, geometryFolder, recast);
          if (!collision) return points;
          points = insetSupportedEdge(points, query, collision, recast);
          return points.map((point) => {
            const standing = collision.rampStandingHeight(yUp(point));
            return standing === null ? point : [point[0], point[1], standing];
          });
        };
        if (navigation.communications && collision && !offMesh &&
            Math.hypot(start[0] - 5900, start[1] - 5506) <= 40 && Math.abs(start[2] - 105.66) <= 6 &&
            Math.hypot(best.target[0] + 4121, best.target[1] - 3735) <= 40 && Math.abs(best.target[2] - 97.1) <= 6) {
          const staged = communicationsEastApproach(query, entry, best.end, collision, recast, adjust, routeOptions);
          if (staged && checkedPrefix(staged, actual, query, collision, recast, blocked)) {
            return { points: staged, target: best.target, algorithm, corridor: best.corridor };
          }
        }
        const points = adjust(best.points);
        const prefixStart = offMesh ? yUp(points[0]) : actual;
        // recoverStarts already certified the ingress using the live footprint
        // and permits support at the edge, where a center-only sample can fail.
        if (offMesh && !startsAlongFailedLeg(actual, prefixStart, blocked) &&
            checkedPrefix(points, prefixStart, query, collision, recast, blocked, 10)) {
          return { points: withStart(points), target: best.target, algorithm, corridor: best.corridor };
        }
        if (!offMesh && checkedPrefix(points, prefixStart, query, collision, recast, blocked)) {
          return { points: withStart(points), target: best.target, algorithm, corridor: best.corridor };
        }
        if (!offMesh) {
          const approach = sidewaysApproach(query, collision, recast, actual, best.end, points, adjust, blocked, routeOptions);
          if (approach) return { points: approach, target: best.target, algorithm, corridor: best.corridor };
        }
      }
    }
    if (drop && goals.length) {
      const { physics, verifiedWalk, avoid = [], routeHints = [] } = drop;
      if (typeof geometryFolder !== 'string' || !geometryFolder || !Array.isArray(avoid) || avoid.length > 32 ||
          !avoid.every(validPair) || !Array.isArray(routeHints) || routeHints.length > 8 ||
          !routeHints.every(validPair) ||
          (verifiedWalk !== undefined && (!validPosition(verifiedWalk?.center) ||
            !Number.isFinite(verifiedWalk.radius) || verifiedWalk.radius <= 0 ||
            !Number.isFinite(verifiedWalk.maxDrop) || verifiedWalk.maxDrop <= 0))) {
        throw new Error('跨层寻路参数无效');
      }
      geometry ??= loadDropGeometry(geometryFolder);
      const avoidPairs = avoid.map(([launch, landing]) => ({ launch: yUp(launch), landing: yUp(landing) }));
      const hints = routeHints.map(([from, to]) => ({ from: yUp(from), to: yUp(to) }));
      const walk = verifiedWalk && { ...verifiedWalk, center: yUp(verifiedWalk.center) };
      for (const { target, end } of goals) {
        const routeFinder = (currentQuery, first, last, api) => findRoute(currentQuery, first, last, api, routeOptions);
        const path = planDrop({ query, navMesh, origin, end, recast, findRoute: routeFinder, geometry, physics,
          verifiedWalk: walk, avoid: avoidPairs, hints });
        if (path && blocked.length && !checkedPrefix(withStart(path.approach.points), actual, query, null, recast, blocked)) {
          continue;
        }
        if (path && (!best || path.length < best.length)) best = { ...path, target };
      }
      if (best) {
        const { approach, target, kind, launch, crossing, landing, speed, speedTolerance, airAcceleration, dropCount } = best;
        return { points: withStart(approach.points), target, transition: {
          kind, launch: ssjj(launch), crossing: ssjj(crossing), landing: ssjj(landing),
          speed, speedTolerance, acceleration: speed * airAcceleration, verifiedWalk: best.verifiedWalk, dropCount,
          handoff: best.handoff,
        } };
      }
    }
    throw new Error('没有通往当前撤离点的完整路径');
  } finally {
    query.destroy();
    Raw.destroy(query.defaultFilter.raw);
  }
}

async function main() {
  const [meshPath, mode, ...extra] = process.argv.slice(2);
  if (!meshPath || extra.length || (mode !== undefined && mode !== '--worker')) {
    throw new Error('用法：node query.mjs <地图 NavMesh 文件>');
  }
  const worker = mode === '--worker';
  const request = worker ? null : JSON.parse(readFileSync(0, 'utf8'));
  let navigation;
  let loadError;
  try {
    try {
      navigation = await loadNavigation(meshPath);
    } catch (error) {
      if (!worker) throw error;
      loadError = error;
    }
    if (!worker) {
      process.stdout.write(`${JSON.stringify(planRoute(navigation, request))}\n`);
      return;
    }
    for await (const line of createInterface({ input: process.stdin, crlfDelay: Infinity })) {
      let id = null;
      let reply;
      try {
        if (Buffer.byteLength(line, 'utf8') > MAX_WORKER_REQUEST_BYTES) throw new Error('本地导航请求过长');
        const message = JSON.parse(line);
        id = message.id;
        if (!Number.isSafeInteger(id) || id <= 0) throw new Error('本地导航请求编号无效');
        if (loadError) throw loadError;
        reply = { id, result: planRoute(navigation, message.request) };
      } catch (error) {
        reply = { id, error: error.message };
      }
      process.stdout.write(`${JSON.stringify(reply)}\n`);
    }
  } finally {
    navigation?.navMesh.destroy();
  }
}

try {
  await main();
} catch (error) {
  process.stderr.write(`撤离寻路失败：${error.message}\n`);
  process.exitCode = 1;
}
