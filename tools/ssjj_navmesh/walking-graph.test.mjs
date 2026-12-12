import assert from 'node:assert/strict';
import { test } from 'node:test';
import { buildWalkingGraph, shortestWalk } from './walking-graph.mjs';

const NULL_LINK = 0xffffffff;

function makeTile(base, rows) {
  const links = [];
  const polygons = rows.map(({ point, outgoing, flags = 1, type = 0 }, index) => {
    const first = links.length;
    outgoing.forEach((ref, i) => links.push({
      ref: () => ref,
      next: () => i + 1 === outgoing.length ? NULL_LINK : first + i + 1,
    }));
    return {
      flags: () => flags,
      getType: () => type,
      firstLink: () => outgoing.length ? first : NULL_LINK,
      vertCount: () => 3,
      verts: (offset) => index * 3 + offset,
    };
  });
  const vertices = rows.flatMap(({ point: [x, y, z] }) => [x - 1, y, z - 1, x + 1, y, z - 1, x, y, z + 2]);
  return { base, header: () => ({ polyCount: () => polygons.length }),
    polys: (index) => polygons[index], verts: (index) => vertices[index], links: (index) => links[index] };
}

test('uses directed linked polygons, planar weights and the first source-order minimum', () => {
  const start = 0x100;
  const equalFirst = 0x80000200;
  const equalSecond = equalFirst + 1;
  const detour = equalFirst + 2;
  const end = equalFirst + 3;
  const disabled = start + 1;
  const offMesh = start + 2;
  const tiles = [
    makeTile(start, [
      { point: [0, 0, 0], outgoing: [offMesh, disabled, detour, equalSecond, equalFirst] },
      { point: [4, 0, 0], outgoing: [end], flags: 0 },
      { point: [4, 0, 0], outgoing: [end], type: 1 },
    ]),
    makeTile(equalFirst, [
      { point: [4, 800, 0], outgoing: [end] },
      { point: [4, 0, 0], outgoing: [end] },
      { point: [4, 0, 3], outgoing: [end] },
      { point: [8, 0, 0], outgoing: [] },
    ]),
  ];
  const mesh = { getMaxTiles: () => tiles.length, getTile: (index) => tiles[index],
    getPolyRefBase: (tile) => tile.base };
  const graph = buildWalkingGraph(mesh, NULL_LINK);

  assert.deepEqual(shortestWalk(graph, start, end), [start, equalFirst, end]);
  assert.deepEqual(shortestWalk(graph, start, start), [start]);
  assert.equal(shortestWalk(graph, end, start), null);
  assert.equal(shortestWalk(graph, start, disabled), null);
  assert.equal(shortestWalk(graph, start, offMesh), null);
});
