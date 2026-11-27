import { useCallback, useEffect, useMemo, useState } from "react";
import type { AuditEntry, Incident, Lineage, NodeHealth, Operation } from "./api";
import { ApiError, get } from "./api";
import { LineageGraph } from "./LineageGraph";

type View = "command" | "incidents" | "lineage" | "recovery";

function useApi<T>(path: string | null, key: string, refreshMs = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const load = useCallback(async () => {
    if (!path || !key) return;
    setLoading(true);
    try {
      setData(await get<T>(path, key));
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? `${e.status}: ${e.message}` : String(e));
    } finally {
      setLoading(false);
    }
  }, [path, key]);
  useEffect(() => {
    void load();
    if (!refreshMs) return;
    const timer = setInterval(() => void load(), refreshMs);
    return () => clearInterval(timer);
  }, [load, refreshMs]);
  return { data, error, loading, reload: load };
}

const fmt = (v: number | null | undefined) =>
  v === null || v === undefined ? "–" : Math.abs(v) >= 1000 ? v.toFixed(0) : Number(v.toPrecision(3)).toString();

function StatusDot({ status }: { status: string }) {
  return <span className={`dot ${status}`} aria-label={status} title={status} />;
}

function CommandCentre({ apiKey }: { apiKey: string }) {
  const health = useApi<NodeHealth[]>("/api/health", apiKey, 30_000);
  const counts = useMemo(() => {
    const c = { ok: 0, warn: 0, fail: 0, unknown: 0 };
    for (const n of health.data ?? []) c[n.status] += 1;
    return c;
  }, [health.data]);
  if (health.error) return <p className="error">{health.error}</p>;
  if (!health.data) return <p className="muted">Loading health…</p>;
  return (
    <section>
      <div className="tiles">
        {(["fail", "warn", "ok", "unknown"] as const).map((s) => (
          <div key={s} className={`tile ${s}`}>
            <span className="tile-value">{counts[s]}</span>
            <span className="tile-label">{s === "ok" ? "healthy" : s} nodes</span>
          </div>
        ))}
      </div>
      <p className="muted">
        Measured at {health.data[0]?.measured_at ?? "–"}. Each row shows measured values with their thresholds;
        the score is derived from the statuses.
      </p>
      <table>
        <thead>
          <tr>
            <th>Node</th>
            <th>Status</th>
            <th>Derived score</th>
            <th>Signals (measured · warn / fail)</th>
          </tr>
        </thead>
        <tbody>
          {health.data.map((n) => (
            <tr key={n.entity}>
              <td className="mono">{n.entity}</td>
              <td>
                <StatusDot status={n.status} /> {n.status}
              </td>
              <td>{n.derived_score === null ? "–" : n.derived_score.toFixed(2)}</td>
              <td>
                {n.signals.map((s) => (
                  <span key={s.metric} className={`chip ${s.status}`} title={s.metric}>
                    {s.label}: {fmt(s.measured)} · {fmt(s.warn)} / {fmt(s.fail)}
                  </span>
                ))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Incidents({ apiKey, onSelect, selected }: { apiKey: string; onSelect: (i: Incident) => void; selected: Incident | null }) {
  const incidents = useApi<Incident[]>("/api/incidents", apiKey);
  if (incidents.error) return <p className="error">{incidents.error}</p>;
  if (!incidents.data) return <p className="muted">Running detection over stored metrics…</p>;
  const list = [...incidents.data].reverse();
  return (
    <section className="split">
      <div className="list">
        <p className="muted">{list.length} detected incidents, newest first</p>
        {list.map((i) => (
          <button
            key={i.incident_id}
            className={`incident ${selected?.incident_id === i.incident_id ? "active" : ""}`}
            onClick={() => onSelect(i)}
          >
            <span className="mono">{i.start.slice(0, 16).replace("T", " ")}</span>
            <span>{i.alerts.length} alerts · {i.entities.length} nodes</span>
            <span className="muted">{i.hypotheses[0]?.node ?? "no hypothesis"}</span>
          </button>
        ))}
      </div>
      <div className="detail">
        {!selected ? (
          <p className="muted">Select an incident.</p>
        ) : (
          <>
            <h3>Root-cause hypotheses</h3>
            <p className="muted">Ranked by the evidence-weighted graph method; confidence is relative, not a probability of truth.</p>
            <ol>
              {selected.hypotheses.map((h) => (
                <li key={h.node}>
                  <span className="mono">{h.node}</span> — {(h.confidence * 100).toFixed(0)}%
                  <ul>
                    {h.evidence.map((e) => (
                      <li key={e} className="muted">{e}</li>
                    ))}
                  </ul>
                </li>
              ))}
            </ol>
            <h3>Alerts</h3>
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Node</th>
                  <th>Metric</th>
                  <th>Value</th>
                  <th>Typical</th>
                  <th>Strength</th>
                </tr>
              </thead>
              <tbody>
                {selected.alerts.map((a) => (
                  <tr key={a.alert_id}>
                    <td className="mono">{a.ts.slice(5, 16).replace("T", " ")}</td>
                    <td className="mono">{a.entity}</td>
                    <td className="mono">{a.metric}</td>
                    <td>{fmt(a.value)}</td>
                    <td>{fmt(a.expected)}</td>
                    <td>{a.score.toFixed(1)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </div>
    </section>
  );
}

function Recovery({ apiKey }: { apiKey: string }) {
  const ops = useApi<Operation[]>("/api/recovery/operations", apiKey);
  const audit = useApi<AuditEntry[]>("/api/audit", apiKey, 30_000);
  return (
    <section className="split">
      <div>
        <h3>Allowlisted operations</h3>
        {ops.error && <p className="error">{ops.error}</p>}
        <table>
          <thead>
            <tr>
              <th>Operation</th>
              <th>Default level</th>
              <th>What it does</th>
            </tr>
          </thead>
          <tbody>
            {(ops.data ?? []).map((o) => (
              <tr key={o.name}>
                <td className="mono">{o.name}</td>
                <td>{o.default_level}</td>
                <td>{o.description}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div>
        <h3>Audit log</h3>
        {audit.error && <p className="error">{audit.error}</p>}
        {audit.data?.length === 0 && <p className="muted">No recovery activity recorded.</p>}
        <table>
          <tbody>
            {[...(audit.data ?? [])].reverse().slice(0, 200).map((e) => (
              <tr key={e.id}>
                <td className="mono">{e.ts.slice(0, 19).replace("T", " ")}</td>
                <td>{e.actor}</td>
                <td>{e.action}</td>
                <td className="mono">{e.plan_id ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function App() {
  const [apiKey, setApiKey] = useState(() => sessionStorage.getItem("ds-key") ?? "");
  const [draft, setDraft] = useState(apiKey);
  const [view, setView] = useState<View>("command");
  const [selected, setSelected] = useState<Incident | null>(null);
  const lineage = useApi<Lineage>(view === "lineage" ? "/api/lineage" : null, apiKey);

  const save = () => {
    sessionStorage.setItem("ds-key", draft);
    setApiKey(draft);
  };

  return (
    <div className="app">
      <header>
        <h1>DataSentinel</h1>
        <nav>
          {(
            [
              ["command", "Command centre"],
              ["incidents", "Incidents"],
              ["lineage", "Lineage"],
              ["recovery", "Recovery"],
            ] as const
          ).map(([id, label]) => (
            <button key={id} className={view === id ? "active" : ""} onClick={() => setView(id)}>
              {label}
            </button>
          ))}
        </nav>
        <form
          className="key"
          onSubmit={(e) => {
            e.preventDefault();
            save();
          }}
        >
          <input
            type="password"
            placeholder="API key"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            aria-label="API key"
          />
          <button type="submit">Use key</button>
        </form>
      </header>
      <main>
        {!apiKey ? (
          <p className="muted">Enter an API key (viewer role or higher) to load platform data.</p>
        ) : view === "command" ? (
          <CommandCentre apiKey={apiKey} />
        ) : view === "incidents" ? (
          <Incidents apiKey={apiKey} onSelect={setSelected} selected={selected} />
        ) : view === "lineage" ? (
          lineage.error ? (
            <p className="error">{lineage.error}</p>
          ) : lineage.data ? (
            <LineageGraph lineage={lineage.data} incident={selected} />
          ) : (
            <p className="muted">Loading lineage…</p>
          )
        ) : (
          <Recovery apiKey={apiKey} />
        )}
      </main>
    </div>
  );
}
