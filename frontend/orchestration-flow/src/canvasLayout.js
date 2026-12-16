// View-only coordinates are separate from the compiled workflow and its execution digest.
export function layoutKey(run, level, lane) {
  return (level === "l2" ? "studio.layout.v3/" : "studio.layout.v2/") + JSON.stringify([run, level, level === "l3" ? lane : null]);
}
export function loadLayout(key) {
  try {
    const raw = JSON.parse(localStorage.getItem(key));
    return Object.fromEntries(
      Object.entries(raw).filter(([, p]) => Number.isFinite(p?.x) && Number.isFinite(p?.y)),
    );
  } catch {
    return {};
  }
}
export function applyLayout(nodes, edges, positions) {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  for (const n of nodes) {
    const parent = byId.get(n.data.owner);
    const origin = parent?.position || { x: 0, y: 0 };
    const point = (Object.hasOwn(positions, n.id) && positions[n.id]) || {
      x: n.position.x - (parent?.data.base.x || 0),
      y: n.position.y - (parent?.data.base.y || 0),
    };
    if (n.type === "lane") n.data.base = n.position;
    n.position = { x: origin.x + point.x, y: origin.y + point.y };
  }
  for (const e of edges) {
    const a = byId.get(e.source),
      b = byId.get(e.target);
    if (e.type === "bypass") e.data.left = Math.min(a.position.x, b.position.x) - 38;
    if (!positions[e.source] && !positions[e.target]) continue;
    if (e.type === "rail") {
      if (e.data.dependency) {
        e.data.exit = a.position.x + a.style.width + 26;
        e.data.enter = b.position.x - 26;
        if (e.data.rail != null || e.data.exit >= e.data.enter)
          e.data.rail = Math.min(a.position.y, b.position.y) - 40;
      } else e.type = "smoothstep";
    }
  }
}
export function dragLayout(nodes, positions, changes) {
  const next = { ...positions };
  for (const c of changes) {
    const n = nodes.find((n) => n.id === c.id);
    if (c.type !== "position" || !c.position || !n || n.draggable === false) continue;
    const parent = nodes.find((node) => node.id === n.data.owner);
    next[n.id] = {
      x: Math.round(c.position.x - (parent?.position.x || 0)),
      y: Math.round(c.position.y - (parent?.position.y || 0)),
    };
  }
  return next;
}
