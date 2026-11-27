import { useMemo } from "react";
import type { Incident, Lineage } from "./api";

const COL = 230;
const ROW = 34;
const PAD = 20;

// Layered layout: a node's column is its longest path from a source; infra is drawn apart.
function layout(lineage: Lineage) {
  const preds = new Map<string, string[]>();
  for (const n of lineage.nodes) preds.set(n.id, []);
  for (const e of lineage.edges) if (e.source !== "infra:compute") preds.get(e.target)?.push(e.source);
  const depth = new Map<string, number>();
  const visit = (id: string, stack: Set<string>): number => {
    if (depth.has(id)) return depth.get(id)!;
    if (stack.has(id)) return 0;
    stack.add(id);
    const d = Math.max(-1, ...(preds.get(id) ?? []).map((p) => visit(p, stack))) + 1;
    stack.delete(id);
    depth.set(id, d);
    return d;
  };
  for (const n of lineage.nodes) if (n.id !== "infra:compute") visit(n.id, new Set());
  const columns = new Map<number, string[]>();
  for (const [id, d] of depth) columns.set(d, [...(columns.get(d) ?? []), id]);
  const pos = new Map<string, { x: number; y: number }>();
  for (const [d, ids] of columns) ids.sort().forEach((id, i) => pos.set(id, { x: PAD + d * COL, y: PAD + i * ROW }));
  const height = Math.max(...[...columns.values()].map((c) => c.length)) * ROW + 2 * PAD;
  const width = (Math.max(...columns.keys()) + 1) * COL + PAD;
  return { pos, width, height };
}

export function LineageGraph({ lineage, incident }: { lineage: Lineage; incident: Incident | null }) {
  const { pos, width, height } = useMemo(() => layout(lineage), [lineage]);
  const alerted = new Set(incident?.entities ?? []);
  const suspect = incident?.hypotheses[0]?.node;
  const kinds = new Map(lineage.nodes.map((n) => [n.id, n.kind]));
  return (
    <section>
      <p className="muted">
        Observed lineage from recorded task runs (solid) and declared consumers (dashed).
        {incident
          ? ` Highlighting incident ${incident.start.slice(0, 16).replace("T", " ")}: alerting nodes in red, top hypothesis outlined.`
          : " Select an incident to highlight its blast radius."}{" "}
        Every task also runs on infra:compute (not drawn).
      </p>
      <div className="graph">
        <svg width={width} height={height} role="img" aria-label="Lineage graph">
          {lineage.edges
            .filter((e) => pos.has(e.source) && pos.has(e.target))
            .map((e) => {
              const a = pos.get(e.source)!;
              const b = pos.get(e.target)!;
              const x1 = a.x + 180;
              const y1 = a.y + 11;
              const x2 = b.x;
              const y2 = b.y + 11;
              const mid = (x1 + x2) / 2;
              return (
                <path
                  key={`${e.source}->${e.target}`}
                  d={`M${x1},${y1} C${mid},${y1} ${mid},${y2} ${x2},${y2}`}
                  className={`edge ${e.provenance === "declared" ? "declared" : ""}`}
                />
              );
            })}
          {[...pos.entries()].map(([id, p]) => (
            <g key={id} transform={`translate(${p.x},${p.y})`}>
              <rect
                width={180}
                height={22}
                rx={4}
                className={`node ${kinds.get(id) ?? ""} ${alerted.has(id) ? "alerted" : ""} ${suspect === id ? "suspect" : ""}`}
              />
              <text x={8} y={15}>
                {id.length > 26 ? `${id.slice(0, 25)}…` : id}
              </text>
              <title>{id}</title>
            </g>
          ))}
        </svg>
      </div>
    </section>
  );
}
