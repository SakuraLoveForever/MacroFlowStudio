import { createHash, randomUUID } from 'node:crypto';
import { readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { basename, dirname, extname, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const CAMERA_CLIP = 64;
const CELL_SIZE = 15;
const CELL_HEIGHT = 5;
const CONFIG = {
  cs: CELL_SIZE,
  ch: CELL_HEIGHT,
  walkableSlopeAngle: Math.acos(0.7) * 180 / Math.PI,
  // SSJJ standing bounds are 90 by 90 by 170 with a 45.72 step limit.
  // Recast expects height, climb and radius in voxels.
  walkableHeight: Math.ceil(170 / CELL_HEIGHT),
  walkableClimb: Math.floor(45.72 / CELL_HEIGHT),
  walkableRadius: Math.ceil(45 / CELL_SIZE),
  maxEdgeLen: 16,
  maxSimplificationError: 1.3,
  minRegionArea: 8,
  mergeRegionArea: 20,
  maxVertsPerPoly: 6,
  detailSampleDist: 6,
  detailSampleMaxError: 1,
};

function readArray(folder, spec, rows) {
  if (!spec || !/^[\w.-]+\.bin$/.test(spec.file) || spec.shape?.[0] !== rows || spec.shape?.[1] !== 3) {
    throw new Error('Invalid SSJJ geometry array descriptor');
  }
  const bytes = readFileSync(join(folder, spec.file));
  if (bytes.length !== rows * 3 * 4 || createHash('sha256').update(bytes).digest('hex') !== spec.sha256) {
    throw new Error(`SSJJ geometry size or digest mismatch: ${spec.file}`);
  }
  return bytes;
}

function loadGeometry(folder, mapId) {
  const source = JSON.parse(readFileSync(join(folder, 'metadata.json'), 'utf8'));
  if (source.bundle !== `maps/map${mapId}`) {
    throw new Error(`SSJJ source map ${source.bundle} does not match destination ${mapId}.navmesh`);
  }
  const geometry = JSON.parse(readFileSync(join(folder, 'geometry.json'), 'utf8'));
  const meshes = JSON.parse(readFileSync(join(folder, 'meshes.json'), 'utf8'));
  const { vertex_count: vertexCount, triangle_count: triangleCount, bounds } = geometry;
  const brushSurfaces = geometry.format === 'IBSP_BRUSH_SURFACES' && geometry.version === 1 &&
    geometry.triangle_winding === 'outward_ccw';
  if (!(geometry.format === 'SCE' && [104, 105, 106].includes(geometry.version) || brushSurfaces) ||
      !Number.isSafeInteger(vertexCount) || vertexCount < 3 ||
      !Number.isSafeInteger(triangleCount) || triangleCount < 1 ||
      !Array.isArray(meshes) || meshes.length !== geometry.mesh_count) {
    throw new Error('Expected complete SCE104/105/106 or IBSP_BRUSH_SURFACES geometry');
  }
  if (!Array.isArray(bounds?.min) || !Array.isArray(bounds?.max) ||
      bounds.min.length !== 3 || bounds.max.length !== 3 ||
      !bounds.min.every((value, index) => Number.isFinite(value) &&
        Number.isFinite(bounds.max[index]) && value < bounds.max[index])) {
    throw new Error('Invalid SSJJ geometry bounds');
  }

  const positions = readArray(folder, geometry.arrays?.positions, vertexCount);
  const triangles = readArray(folder, geometry.arrays?.triangles, triangleCount);
  const vertices = new Float32Array(vertexCount * 3);
  for (let vertex = 0; vertex < vertexCount; vertex += 1) {
    const offset = vertex * 12;
    const x = positions.readFloatLE(offset);
    const y = positions.readFloatLE(offset + 4);
    const z = positions.readFloatLE(offset + 8);
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(z)) {
      throw new Error('Non-finite SSJJ geometry coordinate');
    }
    // SSJJ is Z-up. This reflection makes the exported floor winding face +Y.
    vertices.set([-y, z, x], vertex * 3);
  }

  const indices = [];
  const seen = new Uint8Array(triangleCount);
  let cameraTriangles = 0;
  for (const mesh of meshes) {
    const first = mesh.first_polygon;
    const count = mesh.polygon_count;
    if (!Number.isSafeInteger(first) || !Number.isSafeInteger(count) ||
        first < 0 || count < 0 || first + count > triangleCount ||
        !Number.isInteger(mesh.contents)) {
      throw new Error('Invalid SSJJ mesh triangle range or contents');
    }
    for (let triangle = first; triangle < first + count; triangle += 1) {
      if (seen[triangle]) throw new Error('SSJJ mesh triangle ranges overlap');
      seen[triangle] = 1;
      if (mesh.contents & CAMERA_CLIP) {
        cameraTriangles += 1;
        continue;
      }
      for (let corner = 0; corner < 3; corner += 1) {
        const index = triangles.readInt32LE(triangle * 12 + (brushSurfaces && corner ? 3 - corner : corner) * 4);
        if (index < 0 || index >= vertexCount) throw new Error('Invalid SSJJ triangle index');
        indices.push(index);
      }
    }
  }
  if (seen.includes(0) || indices.length === 0) throw new Error('Incomplete SSJJ geometry export');
  return {
    vertices, indices, cameraTriangles,
    navBounds: [
      [-bounds.max[1], bounds.min[2], bounds.min[0]],
      [-bounds.min[1], bounds.max[2], bounds.max[0]],
    ],
  };
}

async function bake(folder, destination, mapId) {
  const { vertices, indices, cameraTriangles, navBounds } = loadGeometry(folder, mapId);
  const require = createRequire(new URL('../../.deps/ssjj-navmesh/package.json', import.meta.url));
  const { init, exportNavMesh } = await import(pathToFileURL(require.resolve('recast-navigation')));
  const { generateSoloNavMesh, generateTiledNavMesh } = await import(pathToFileURL(require.resolve('recast-navigation/generators')));
  await init();
  let result = generateSoloNavMesh(vertices, indices, { ...CONFIG, bounds: navBounds });
  let tiled = false;
  if (!result.success && result.error === 'Failed to create Detour navmesh data') {
    result = generateTiledNavMesh(vertices, indices, { ...CONFIG, tileSize: 64, bounds: navBounds });
    tiled = true;
  }
  if (!result.success) throw new Error(result.error);
  let bytes;
  let polygons;
  try {
    polygons = 0;
    for (let index = 0; index < result.navMesh.getMaxTiles(); index += 1) {
      polygons += result.navMesh.getTile(index).header()?.polyCount() ?? 0;
    }
    if (polygons === 0) throw new Error('Baked navigation mesh has no polygons');
    bytes = exportNavMesh(result.navMesh);
  } finally {
    result.navMesh.destroy();
  }
  if (bytes.length === 0) throw new Error('Baked navigation mesh is empty');

  const temporary = join(dirname(destination), `.${randomUUID()}.navmesh.tmp`);
  try {
    writeFileSync(temporary, bytes, { flag: 'wx' });
    renameSync(temporary, destination);
  } finally {
    rmSync(temporary, { force: true });
  }
  console.log(JSON.stringify({ polygons, bytes: bytes.length, cameraTriangles, tiled }));
}

const [, , folder, destination, extra] = process.argv;
const mapId = destination && basename(destination, '.navmesh');
if (!folder || !destination || extra || extname(destination) !== '.navmesh' || !/^[1-9]\d*$/.test(mapId)) {
  console.error('Usage: node tools/ssjj_navmesh/bake.mjs <SSJJ geometry export folder> <map-id.navmesh>');
  process.exitCode = 2;
} else {
  try {
    await bake(resolve(folder), resolve(destination), mapId);
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
