// Typed client for the DataSentinel control-plane API. Every value shown in the dashboard comes from here.

export interface Signal {
  label: string;
  metric: string;
  measured: number | null;
  unit: string;
  warn: number;
  fail: number;
  status: "ok" | "warn" | "fail" | "unknown";
}

export interface NodeHealth {
  entity: string;
  status: Signal["status"];
  derived_score: number | null;
  signals: Signal[];
  measured_at: string;
}

export interface Alert {
  alert_id: string;
  entity: string;
  metric: string;
  ts: string;
  value: number;
  expected: number | null;
  score: number;
  detector: string;
}

export interface Hypothesis {
  node: string;
  score: number;
  confidence: number;
  evidence: string[];
}

export interface Incident {
  incident_id: string;
  start: string;
  end: string;
  entities: string[];
  alerts: Alert[];
  hypotheses: Hypothesis[];
}

export interface Lineage {
  nodes: { id: string; kind: string }[];
  edges: { source: string; target: string; provenance: string }[];
}

export interface AuditEntry {
  id: number;
  ts: string;
  actor: string;
  action: string;
  plan_id: string | null;
  details: Record<string, unknown>;
}

export interface Operation {
  name: string;
  default_level: number;
  description: string;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function get<T>(path: string, key: string): Promise<T> {
  const response = await fetch(path, { headers: { "X-API-Key": key } });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    throw new ApiError(response.status, String(body.detail ?? response.statusText));
  }
  return (await response.json()) as T;
}
