import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useEffect, useMemo, useState } from "react";

import { api } from "./api";

type Provider = {
  id: string;
  name: string;
  protocol: string;
  readiness: string;
  operations: string[];
  resource_types: string[];
  counts: Record<string, number>;
};

type TrafficEntry = {
  id: string;
  timestamp: string;
  operation: string;
  method: string;
  response_status: number;
  duration_ms: number;
  matched_fault_rule?: string;
};

type FaultRule = {
  id: string;
  operation: string;
  times?: number;
  consumed: number;
  effect: { type: string; status?: number };
};

function humanize(value: string) {
  return value.replaceAll("_", " ").replace(/\b\w/g, (character) => character.toUpperCase());
}

function countEntries(value: unknown) {
  if (Array.isArray(value)) return value.length;
  if (value && typeof value === "object") return Object.keys(value).length;
  return 0;
}

export default function App() {
  const queryClient = useQueryClient();
  const [selectedId, setSelectedId] = useState("apify");
  const [faultOperation, setFaultOperation] = useState("");
  const [faultStatus, setFaultStatus] = useState(503);
  const [faultTimes, setFaultTimes] = useState(1);

  const providersQuery = useQuery({ queryKey: ["providers"], queryFn: api.providers });
  const providers = (providersQuery.data ?? []) as Provider[];
  const selected = providers.find((provider) => provider.id === selectedId) ?? providers[0];

  useEffect(() => {
    if (selected && !selected.operations.includes(faultOperation)) {
      setFaultOperation(selected.operations[0] ?? "");
    }
  }, [selected, faultOperation]);

  const stateQuery = useQuery({
    queryKey: ["provider-state", selected?.id],
    queryFn: () => api.providerState(selected.id),
    enabled: Boolean(selected),
  });
  const trafficQuery = useQuery({
    queryKey: ["traffic", selected?.id],
    queryFn: () => api.traffic(selected.id),
    enabled: Boolean(selected),
  });
  const faultsQuery = useQuery({
    queryKey: ["faults", selected?.id],
    queryFn: () => api.faults(selected.id),
    enabled: Boolean(selected),
  });

  const traffic = (trafficQuery.data ?? []) as TrafficEntry[];
  const faults = (faultsQuery.data ?? []) as FaultRule[];
  const providerState = stateQuery.data ?? {};
  const resourceEntries = useMemo(
    () => Object.entries(providerState).filter(([name]) => name !== "idempotency"),
    [providerState],
  );

  function refreshSelected() {
    queryClient.invalidateQueries({ queryKey: ["providers"] });
    queryClient.invalidateQueries({ queryKey: ["provider-state", selected?.id] });
    queryClient.invalidateQueries({ queryKey: ["traffic", selected?.id] });
    queryClient.invalidateQueries({ queryKey: ["faults", selected?.id] });
  }

  const resetProvider = useMutation({
    mutationFn: () => api.resetProvider(selected.id),
    onSuccess: refreshSelected,
  });
  const clearTraffic = useMutation({
    mutationFn: () => api.clearTraffic(selected.id),
    onSuccess: refreshSelected,
  });
  const createFault = useMutation({
    mutationFn: () =>
      api.createFault({
        provider: selected.id,
        operation: faultOperation,
        times: faultTimes,
        effect: { type: "http_error", status: faultStatus },
        then: { type: "normal" },
      }),
    onSuccess: refreshSelected,
  });
  const deleteFault = useMutation({
    mutationFn: api.deleteFault,
    onSuccess: refreshSelected,
  });
  const resetAll = useMutation({
    mutationFn: api.reset,
    onSuccess: () => queryClient.invalidateQueries(),
  });

  function submitFault(event: FormEvent) {
    event.preventDefault();
    if (faultOperation) createFault.mutate();
  }

  if (!selected) {
    return <div className="boot-state">Connecting to Provider Lab…</div>;
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark">ST</span>
          <div><strong>Provider Lab</strong><small>Stay.Tips</small></div>
        </div>
        <p className="nav-label">Services</p>
        <nav>
          {providers.map((provider) => (
            <button
              className={`provider-nav ${provider.id === selected.id ? "active" : ""}`}
              key={provider.id}
              onClick={() => setSelectedId(provider.id)}
            >
              <span className="provider-icon">{provider.name.slice(0, 2).toUpperCase()}</span>
              <span><strong>{provider.name}</strong><small>{provider.protocol}</small></span>
              <i className={provider.readiness === "ready" ? "online" : "offline"} />
            </button>
          ))}
        </nav>
        <div className="sidebar-footer">
          <button
            className="global-reset"
            disabled={resetAll.isPending}
            onClick={() => window.confirm("Reset every provider and log?") && resetAll.mutate()}
          >
            Reset entire lab
          </button>
          <a href="/api/docs">Control API ↗</a>
        </div>
      </aside>

      <main className="workspace">
        <header className="service-header">
          <div>
            <p className="eyebrow">Provider workspace</p>
            <div className="title-row"><h1>{selected.name}</h1><span className="ready">Ready</span></div>
            <p>{selected.protocol} adapter · {selected.operations.length} consumed operations</p>
          </div>
          <button
            className="danger"
            disabled={resetProvider.isPending}
            onClick={() => window.confirm(`Reset ${selected.name}?`) && resetProvider.mutate()}
          >
            Reset service
          </button>
        </header>

        <section className="metrics">
          {Object.entries(selected.counts).slice(0, 6).map(([label, value]) => (
            <div className="metric" key={label}><span>{humanize(label)}</span><strong>{value}</strong></div>
          ))}
        </section>

        <div className="workspace-grid">
          <section className="panel operations-panel">
            <div className="panel-title"><div><p className="eyebrow">Contract</p><h2>Operations</h2></div><span>{selected.operations.length}</span></div>
            <div className="operation-list">
              {selected.operations.map((operation) => (
                <button
                  key={operation}
                  className={operation === faultOperation ? "selected" : ""}
                  onClick={() => setFaultOperation(operation)}
                >
                  <code>{operation}</code><span>→</span>
                </button>
              ))}
            </div>
          </section>

          <section className="panel fault-panel">
            <div className="panel-title"><div><p className="eyebrow">Resilience</p><h2>Inject failure</h2></div></div>
            <form onSubmit={submitFault}>
              <label>Operation<select value={faultOperation} onChange={(event) => setFaultOperation(event.target.value)}>{selected.operations.map((operation) => <option key={operation}>{operation}</option>)}</select></label>
              <div className="form-row">
                <label>HTTP status<input type="number" min="400" max="599" value={faultStatus} onChange={(event) => setFaultStatus(Number(event.target.value))} /></label>
                <label>Attempts<input type="number" min="1" max="100" value={faultTimes} onChange={(event) => setFaultTimes(Number(event.target.value))} /></label>
              </div>
              <button className="primary" disabled={createFault.isPending}>Inject, then recover</button>
            </form>
            <div className="active-faults">
              {faults.map((fault) => (
                <div key={fault.id}><span><strong>{fault.operation}</strong><small>{fault.effect.status ?? fault.effect.type} · {fault.consumed}/{fault.times ?? "∞"}</small></span><button onClick={() => deleteFault.mutate(fault.id)}>×</button></div>
              ))}
              {!faults.length && <p>No active fault rules.</p>}
            </div>
          </section>
        </div>

        <section className="panel state-panel">
          <div className="panel-title"><div><p className="eyebrow">Runtime</p><h2>Service state</h2></div><span>{resourceEntries.length} stores</span></div>
          <div className="resource-grid">
            {resourceEntries.map(([name, value]) => (
              <details key={name}>
                <summary><span><strong>{humanize(name)}</strong><small>{countEntries(value)} records</small></span><b>+</b></summary>
                <pre>{JSON.stringify(value, null, 2)}</pre>
              </details>
            ))}
          </div>
        </section>

        <section className="panel traffic-panel">
          <div className="panel-title">
            <div><p className="eyebrow">Observability</p><h2>Request traffic</h2></div>
            <button disabled={!traffic.length} onClick={() => clearTraffic.mutate()}>Clear service log</button>
          </div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Time</th><th>Method</th><th>Operation</th><th>Result</th><th>Duration</th><th>Fault</th></tr></thead>
              <tbody>
                {traffic.slice(0, 30).map((entry) => (
                  <tr key={entry.id}>
                    <td>{new Date(entry.timestamp).toLocaleTimeString()}</td><td><code>{entry.method}</code></td><td>{entry.operation}</td>
                    <td><span className={entry.response_status < 400 ? "status-ok" : "status-bad"}>{entry.response_status}</span></td>
                    <td>{entry.duration_ms} ms</td><td>{entry.matched_fault_rule ?? "—"}</td>
                  </tr>
                ))}
                {!traffic.length && <tr><td colSpan={6} className="empty">No traffic for {selected.name} yet.</td></tr>}
              </tbody>
            </table>
          </div>
        </section>

        {(providersQuery.error || stateQuery.error || trafficQuery.error || faultsQuery.error) && (
          <aside className="error-toast">Control API is unavailable.</aside>
        )}
      </main>
    </div>
  );
}
