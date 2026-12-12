const GROUND_POLYGON = 0;

export function buildWalkingGraph(navMesh, nullLink) {
  const nodes = [];
  const indices = new Map();
  for (let tileIndex = 0; tileIndex < navMesh.getMaxTiles(); tileIndex += 1) {
    const tile = navMesh.getTile(tileIndex);
    const count = tile.header()?.polyCount();
    if (!count) continue;
    const baseRef = navMesh.getPolyRefBase(tile);
    for (let index = 0; index < count; index += 1) {
      const polygon = tile.polys(index);
      if (!polygon.flags() || polygon.getType() !== GROUND_POLYGON) continue;
      const ref = (baseRef | index) >>> 0;
      const vertexCount = polygon.vertCount();
      let x = 0;
      let y = 0;
      let z = 0;
      for (let vertex = 0; vertex < vertexCount; vertex += 1) {
        const offset = polygon.verts(vertex) * 3;
        x += tile.verts(offset);
        y += tile.verts(offset + 1);
        z += tile.verts(offset + 2);
      }
      const links = [];
      for (let linkIndex = polygon.firstLink(); linkIndex !== nullLink;) {
        const link = tile.links(linkIndex);
        links.push(link.ref());
        linkIndex = link.next();
      }
      indices.set(ref, nodes.length);
      nodes.push({ ref, x: x / vertexCount, y: y / vertexCount, z: z / vertexCount, links });
    }
  }
  return { nodes, indices };
}

const before = (a, b) => a.cost < b.cost || (a.cost === b.cost && a.index < b.index);

class PendingNodes {
  entries = [];

  push(entry) {
    const { entries } = this;
    let index = entries.length;
    entries.push(entry);
    while (index > 0) {
      const parent = (index - 1) >> 1;
      if (!before(entry, entries[parent])) break;
      entries[index] = entries[parent];
      index = parent;
    }
    entries[index] = entry;
  }

  pop() {
    const { entries } = this;
    const first = entries[0];
    const last = entries.pop();
    if (!entries.length) return first;
    let index = 0;
    while (2 * index + 1 < entries.length) {
      let child = 2 * index + 1;
      if (child + 1 < entries.length && before(entries[child + 1], entries[child])) child += 1;
      if (!before(entries[child], last)) break;
      entries[index] = entries[child];
      index = child;
    }
    entries[index] = last;
    return first;
  }
}

export function shortestWalk({ nodes, indices }, startRef, endRef) {
  const start = indices.get(startRef);
  const end = indices.get(endRef);
  if (start === undefined || end === undefined) return null;
  if (start === end) return [startRef];

  const costs = new Float64Array(nodes.length).fill(Infinity);
  const previous = new Int32Array(nodes.length).fill(-1);
  const pending = new PendingNodes();
  costs[start] = 0;
  pending.push({ index: start, cost: 0 });
  // The heap returns the same cost and input-order minimum as ZeusTool's scan.
  for (let item; (item = pending.pop());) {
    const { index, cost } = item;
    if (cost !== costs[index]) continue;
    if (index === end) {
      const path = [];
      for (let step = end; step !== -1; step = previous[step]) path.push(nodes[step].ref);
      return path.reverse();
    }
    const node = nodes[index];
    for (const ref of node.links) {
      const neighbor = indices.get(ref);
      if (neighbor === undefined) continue;
      const next = nodes[neighbor];
      const total = cost + Math.hypot(node.x - next.x, node.z - next.z);
      if (total >= costs[neighbor]) continue;
      costs[neighbor] = total;
      previous[neighbor] = index;
      pending.push({ index: neighbor, cost: total });
    }
  }
  return null;
}
