// Zero-dependency client-side Graph Mathematics engine
// Works identically on live MongoDB graphs AND imported Arbitrary JSON / CSV graphs.

import type { GraphLink, GraphNode } from "./types";

export interface NodeGraphMetrics {
  id: string;
  title: string;
  degree: number;
  inDegree: number;
  outDegree: number;
  pageRank: number;
  betweenness: number;
  closeness: number;
  eigenvector: number;
  clustering: number;
  kCore: number;
  community: number;
  component: number;
}

export interface GraphGlobalMetrics {
  nodeCount: number;
  edgeCount: number;
  density: number;
  avgDegree: number;
  avgClustering: number;
  components: number;
  diameter: number;
  maxKCore: number;
  fiedlerApprox: number;
}

export interface ShortestPathResult {
  found: boolean;
  distance: number;
  pathIds: string[];
  pathTitles: string[];
}

export interface GraphMathBundle {
  byNodeId: Record<string, NodeGraphMetrics>;
  rows: NodeGraphMetrics[];
  global: GraphGlobalMetrics;
}

function round(n: number, digits = 4): number {
  const f = Math.pow(10, digits);
  return Math.round(n * f) / f;
}

function buildAdjacency(nodes: GraphNode[], links: GraphLink[]) {
  const ids = nodes.map((n) => n.id);
  const idxMap = new Map<string, number>();
  ids.forEach((id, i) => idxMap.set(id, i));

  const n = ids.length;
  const undir: number[][] = Array.from({ length: n }, () => []);
  const outAdj: number[][] = Array.from({ length: n }, () => []);
  const inAdj: number[][] = Array.from({ length: n }, () => []);
  const undirSets: Array<Set<number>> = Array.from({ length: n }, () => new Set());
  const dirSeen = new Set<string>();

  let uniqueUndirEdges = 0;
  for (const lk of links) {
    const u = idxMap.get(lk.source);
    const v = idxMap.get(lk.target);
    if (u === undefined || v === undefined || u === v) continue;

    const dk = `${u}->${v}`;
    if (!dirSeen.has(dk)) {
      dirSeen.add(dk);
      outAdj[u].push(v);
      inAdj[v].push(u);
    }

    if (!undirSets[u].has(v)) {
      undirSets[u].add(v);
      undirSets[v].add(u);
      undir[u].push(v);
      undir[v].push(u);
      uniqueUndirEdges += 1;
    }
  }

  return { n, ids, idxMap, undir, outAdj, inAdj, undirSets, uniqueUndirEdges };
}

export function computeGraphMetrics(nodes: GraphNode[], links: GraphLink[]): GraphMathBundle {
  const { n, ids, undir, outAdj, inAdj, undirSets, uniqueUndirEdges } = buildAdjacency(nodes, links);

  if (n === 0) {
    return {
      byNodeId: {},
      rows: [],
      global: {
        nodeCount: 0,
        edgeCount: 0,
        density: 0,
        avgDegree: 0,
        avgClustering: 0,
        components: 0,
        diameter: 0,
        maxKCore: 0,
        fiedlerApprox: 0,
      },
    };
  }

  // 1. Degrees
  const degree = undir.map((adj) => adj.length);
  const inDegree = inAdj.map((adj) => adj.length);
  const outDegree = outAdj.map((adj) => adj.length);

  // 2. Iterative PageRank (d = 0.85, 25 iterations)
  const damping = 0.85;
  let pr = new Float64Array(n).fill(1 / n);
  for (let it = 0; it < 25; it++) {
    const next = new Float64Array(n);
    let dangling = 0;
    for (let i = 0; i < n; i++) {
      if (outAdj[i].length === 0) dangling += pr[i];
    }
    const base = (1 - damping) / n + (damping * dangling) / n;
    next.fill(base);
    for (let i = 0; i < n; i++) {
      const k = outAdj[i].length;
      if (k === 0) continue;
      const contrib = (damping * pr[i]) / k;
      for (const j of outAdj[i]) next[j] += contrib;
    }
    pr = next;
  }

  // 3. Principal Eigenvector Centrality (undirected power iteration, 25 iterations)
  let ev = new Float64Array(n).fill(1 / Math.sqrt(n));
  for (let it = 0; it < 25; it++) {
    const next = new Float64Array(n);
    let normSq = 0;
    for (let i = 0; i < n; i++) {
      let s = 0;
      for (const nb of undir[i]) s += ev[nb];
      // Add tiny self weight so bipartite/disconnected graphs converge smoothly
      next[i] = s + ev[i] * 0.05;
      normSq += next[i] * next[i];
    }
    const norm = Math.sqrt(normSq);
    if (norm > 0) {
      for (let i = 0; i < n; i++) next[i] /= norm;
      ev = next;
    }
  }

  // 4. Connected Components via BFS
  const component = new Int32Array(n);
  let compCount = 0;
  for (let i = 0; i < n; i++) {
    if (component[i] !== 0) continue;
    compCount += 1;
    const queue = [i];
    component[i] = compCount;
    for (let head = 0; head < queue.length; head++) {
      const u = queue[head];
      for (const v of undir[u]) {
        if (component[v] === 0) {
          component[v] = compCount;
          queue.push(v);
        }
      }
    }
  }

  // 5. Brandes Betweenness Centrality + Harmonic Closeness + Diameter
  // Cap pivots to top-degree nodes if |V| > 400 to keep browser responsive
  let pivots: number[];
  if (n <= 400) {
    pivots = Array.from({ length: n }, (_, i) => i);
  } else {
    pivots = Array.from({ length: n }, (_, i) => i)
      .sort((a, b) => degree[b] - degree[a])
      .slice(0, 120);
  }

  const betweenness = new Float64Array(n);
  const closeness = new Float64Array(n);
  let diameter = 0;
  const scaleBrandes = n > 2 ? (pivots.length < n ? n / pivots.length : 1) / ((n - 1) * (n - 2)) : 0;

  for (const s of pivots) {
    const stack: number[] = [];
    const pred: number[][] = Array.from({ length: n }, () => []);
    const sigma = new Float64Array(n);
    const dist = new Int32Array(n).fill(-1);
    sigma[s] = 1;
    dist[s] = 0;

    const queue = [s];
    for (let head = 0; head < queue.length; head++) {
      const v = queue[head];
      stack.push(v);
      const dv = dist[v];
      if (dv > diameter) diameter = dv;
      for (const w of undir[v]) {
        if (dist[w] < 0) {
          queue.push(w);
          dist[w] = dv + 1;
        }
        if (dist[w] === dv + 1) {
          sigma[w] += sigma[v];
          pred[w].push(v);
        }
      }
    }

    // Harmonic closeness for source s
    if (n > 1) {
      let hSum = 0;
      for (let t = 0; t < n; t++) {
        if (t !== s && dist[t] > 0) hSum += 1 / dist[t];
      }
      closeness[s] = hSum / (n - 1);
    }

    // Back-propagation of dependencies
    const delta = new Float64Array(n);
    for (let idx = stack.length - 1; idx >= 0; idx--) {
      const w = stack[idx];
      const sw = sigma[w];
      if (sw === 0) continue;
      const coeff = (1 + delta[w]) / sw;
      for (const v of pred[w]) {
        delta[v] += sigma[v] * coeff;
      }
      if (w !== s) betweenness[w] += delta[w];
    }
  }
  for (let i = 0; i < n; i++) {
    betweenness[i] *= scaleBrandes;
  }

  // 6. Local Clustering Coefficient
  const clustering = new Float64Array(n);
  let clusteringSum = 0;
  for (let i = 0; i < n; i++) {
    const k = undir[i].length;
    if (k < 2) continue;
    let triangles2 = 0;
    const nbs = undir[i];
    for (let a = 0; a < k; a++) {
      const na = nbs[a];
      for (let b = a + 1; b < k; b++) {
        if (undirSets[na].has(nbs[b])) triangles2 += 1;
      }
    }
    const c = (2 * triangles2) / (k * (k - 1));
    clustering[i] = c;
    clusteringSum += c;
  }

  // 7. k-Core Shell Decomposition (iterative degree peeling)
  const kCore = new Int32Array(n);
  const remDeg = degree.slice();
  const removed = new Uint8Array(n);
  let maxKCore = 0;
  let remaining = n;
  let curK = 0;
  while (remaining > 0) {
    let minDeg = Infinity;
    for (let i = 0; i < n; i++) {
      if (!removed[i] && remDeg[i] < minDeg) minDeg = remDeg[i];
    }
    curK = Math.max(curK, minDeg);
    if (curK > maxKCore) maxKCore = curK;
    const batch: number[] = [];
    for (let i = 0; i < n; i++) {
      if (!removed[i] && remDeg[i] <= curK) batch.push(i);
    }
    for (const u of batch) {
      removed[u] = 1;
      kCore[u] = curK;
      remaining -= 1;
      for (const v of undir[u]) {
        if (!removed[v]) remDeg[v] -= 1;
      }
    }
  }

  // 8. Label Propagation Community Detection (deterministic tie-breaking)
  const label = Array.from({ length: n }, (_, i) => i);
  for (let it = 0; it < 12; it++) {
    let changed = false;
    for (let i = 0; i < n; i++) {
      const nbs = undir[i];
      if (nbs.length === 0) continue;
      const counts = new Map<number, number>();
      for (const nb of nbs) {
        const l = label[nb];
        counts.set(l, (counts.get(l) || 0) + 1);
      }
      let bestLabel = label[i];
      let bestCount = -1;
      for (const [l, c] of counts.entries()) {
        if (c > bestCount || (c === bestCount && l < bestLabel)) {
          bestCount = c;
          bestLabel = l;
        }
      }
      if (bestLabel !== label[i]) {
        label[i] = bestLabel;
        changed = true;
      }
    }
    if (!changed) break;
  }
  const commRemap = new Map<number, number>();
  const community = new Int32Array(n);
  let nextComm = 1;
  for (let i = 0; i < n; i++) {
    const l = label[i];
    let mapped = commRemap.get(l);
    if (mapped === undefined) {
      mapped = nextComm++;
      commRemap.set(l, mapped);
    }
    community[i] = mapped;
  }

  // 9. Approximate normalized Laplacian Fiedler value (algebraic connectivity λ₂)
  // Using shifted power iteration on M = 2I - L_norm projected orthogonal to sqrt(d)
  let fiedlerApprox = 0;
  if (n >= 2 && uniqueUndirEdges > 0) {
    const invSqrtD = new Float64Array(n);
    const phi0 = new Float64Array(n);
    let phiNormSq = 0;
    for (let i = 0; i < n; i++) {
      invSqrtD[i] = degree[i] > 0 ? 1 / Math.sqrt(degree[i]) : 0;
      phi0[i] = Math.sqrt(Math.max(degree[i], 0.0001));
      phiNormSq += phi0[i] * phi0[i];
    }
    const phiNorm = Math.sqrt(phiNormSq);
    for (let i = 0; i < n; i++) phi0[i] /= phiNorm;

    const vec = new Float64Array(n);
    for (let i = 0; i < n; i++) vec[i] = Math.sin((i + 1) * 1.6180339);
    const projectOut = (arr: Float64Array) => {
      let dot = 0;
      for (let i = 0; i < n; i++) dot += arr[i] * phi0[i];
      for (let i = 0; i < n; i++) arr[i] -= dot * phi0[i];
    };
    projectOut(vec);
    let vn = Math.sqrt(vec.reduce((a, b) => a + b * b, 0));
    if (vn > 0) for (let i = 0; i < n; i++) vec[i] /= vn;

    let rayleighM = 0;
    for (let it = 0; it < 20; it++) {
      const next = new Float64Array(n);
      for (let i = 0; i < n; i++) {
        // L_norm x_i = x_i - sum_j (x_j / sqrt(d_i d_j))
        let adjSum = 0;
        if (degree[i] > 0) {
          for (const j of undir[i]) adjSum += vec[j] * invSqrtD[j];
          adjSum *= invSqrtD[i];
        }
        const lx = vec[i] - adjSum;
        next[i] = 2 * vec[i] - lx; // (2I - L_norm) x
      }
      projectOut(next);
      let dot = 0;
      let normSq = 0;
      for (let i = 0; i < n; i++) {
        dot += vec[i] * next[i];
        normSq += next[i] * next[i];
      }
      rayleighM = dot;
      const norm = Math.sqrt(normSq);
      if (norm > 1e-12) {
        for (let i = 0; i < n; i++) vec[i] = next[i] / norm;
      } else {
        break;
      }
    }
    fiedlerApprox = Math.max(0, Math.min(2, 2 - rayleighM));
  }

  const byNodeId: Record<string, NodeGraphMetrics> = {};
  const rows: NodeGraphMetrics[] = [];
  for (let i = 0; i < n; i++) {
    const m: NodeGraphMetrics = {
      id: ids[i],
      title: nodes[i].title || ids[i],
      degree: degree[i],
      inDegree: inDegree[i],
      outDegree: outDegree[i],
      pageRank: round(pr[i], 5),
      betweenness: round(betweenness[i], 5),
      closeness: round(closeness[i], 4),
      eigenvector: round(ev[i], 4),
      clustering: round(clustering[i], 4),
      kCore: kCore[i],
      community: community[i],
      component: component[i],
    };
    byNodeId[ids[i]] = m;
    rows.push(m);
  }

  const maxPossibleEdges = (n * (n - 1)) / 2;
  const density = maxPossibleEdges > 0 ? uniqueUndirEdges / maxPossibleEdges : 0;
  const avgDegree = n > 0 ? (2 * uniqueUndirEdges) / n : 0;

  return {
    byNodeId,
    rows,
    global: {
      nodeCount: n,
      edgeCount: uniqueUndirEdges,
      density: round(density, 4),
      avgDegree: round(avgDegree, 2),
      avgClustering: round(clusteringSum / n, 4),
      components: compCount,
      diameter,
      maxKCore,
      fiedlerApprox: round(fiedlerApprox, 4),
    },
  };
}

export function computeShortestPath(
  nodes: GraphNode[],
  links: GraphLink[],
  sourceId: string,
  targetId: string
): ShortestPathResult {
  const { idxMap, undir } = buildAdjacency(nodes, links);
  const s = idxMap.get(sourceId);
  const t = idxMap.get(targetId);
  if (s === undefined || t === undefined) {
    return { found: false, distance: -1, pathIds: [], pathTitles: [] };
  }
  if (s === t) {
    return {
      found: true,
      distance: 0,
      pathIds: [nodes[s].id],
      pathTitles: [nodes[s].title || nodes[s].id],
    };
  }

  const prev = new Int32Array(nodes.length).fill(-1);
  const visited = new Uint8Array(nodes.length);
  visited[s] = 1;
  const queue = [s];
  let found = false;

  for (let head = 0; head < queue.length; head++) {
    const u = queue[head];
    if (u === t) {
      found = true;
      break;
    }
    for (const v of undir[u]) {
      if (!visited[v]) {
        visited[v] = 1;
        prev[v] = u;
        queue.push(v);
      }
    }
  }

  if (!found) {
    return { found: false, distance: -1, pathIds: [], pathTitles: [] };
  }

  const pathIdx: number[] = [];
  for (let cur = t; cur !== -1; cur = prev[cur]) {
    pathIdx.push(cur);
  }
  pathIdx.reverse();

  return {
    found: true,
    distance: pathIdx.length - 1,
    pathIds: pathIdx.map((i) => nodes[i].id),
    pathTitles: pathIdx.map((i) => nodes[i].title || nodes[i].id),
  };
}
