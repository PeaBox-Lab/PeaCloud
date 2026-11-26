import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Cloud, LayoutDashboard, Server, Workflow, Play, RefreshCw, XCircle,
  ShieldCheck, Settings, Activity, RotateCcw, KeyRound, LogOut
} from 'lucide-react';
import './style.css';

type Role = 'viewer' | 'operator' | 'auditor' | 'admin';

const ROLES: Role[] = ['viewer', 'operator', 'auditor', 'admin'];
const PERMISSIONS: Record<Role, string[]> = {
  viewer: ['resources:read', 'job:read', 'metrics:read'],
  operator: ['resources:read', 'job:read', 'job:create', 'job:cancel', 'job:retry', 'metrics:read', 'worker:status'],
  auditor: ['resources:read', 'job:read', 'metrics:read', 'audit:read'],
  admin: [
    'resources:read', 'job:read', 'job:create', 'job:cancel', 'job:retry',
    'metrics:read', 'worker:status', 'worker:control', 'audit:read', 'tenant:read'
  ]
};

const store = {
  get(key: string, fallback: string) { return localStorage.getItem(`peacloud.${key}`) || fallback; },
  set(key: string, value: string) { localStorage.setItem(`peacloud.${key}`, value); }
};

function authHeaders(): Record<string, string> {
  const token = store.get('token', '');
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (token) headers['Authorization'] = `Bearer ${token}`;
  else {
    headers['X-Role'] = store.get('role', 'viewer');
    headers['X-Tenant'] = store.get('tenant', 'demo');
  }
  return headers;
}

async function request(path: string, options: RequestInit = {}): Promise<Response> {
  return fetch(path, { ...options, headers: { ...authHeaders(), ...(options.headers || {}) } });
}

async function api<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await request(path, options);
  const text = await response.text();
  if (!response.ok) {
    let detail = text;
    try { detail = JSON.parse(text).detail || text; } catch { /* plain text error */ }
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return (text ? JSON.parse(text) : null) as T;
}

async function apiText(path: string): Promise<string> {
  const response = await request(path);
  const text = await response.text();
  if (!response.ok) throw new Error(text || `Request failed (${response.status})`);
  return text;
}

const NAV = [
  ['Dashboard', LayoutDashboard, 'overview'],
  ['Inventory', Server, 'resources:read'],
  ['Workers', Workflow, 'job:read'],
  ['Analytics', Activity, 'metrics:read'],
  ['Settings', Settings, 'overview']
] as const;

function App() {
  const [page, setPage] = useState<string>('Dashboard');
  const [role, setRole] = useState<Role>(store.get('role', 'viewer') as Role);
  const [tenant, setTenant] = useState(store.get('tenant', 'demo'));
  const [token, setToken] = useState(store.get('token', ''));
  const [resources, setResources] = useState<any[]>([]);
  const [jobs, setJobs] = useState<any[]>([]);
  const [handlers, setHandlers] = useState<any[]>([]);
  const [status, setStatus] = useState<any>(null);
  const [metrics, setMetrics] = useState('');
  const [audit, setAudit] = useState<any[]>([]);
  const [msg, setMsg] = useState('');
  const [error, setError] = useState('');

  const can = (permission: string) => PERMISSIONS[role]?.includes(permission) || false;
  const notify = (message: string, isError = false) => { setMsg(message); setError(isError ? message : ''); };

  async function loadCore() {
    try {
      const [res, jobList, handlerList, workerStatus] = await Promise.all([
        api('/api/resources'),
        api('/api/jobs'),
        api('/api/handlers'),
        can('worker:status') ? api('/api/worker/status') : Promise.resolve(null)
      ]);
      setResources(res || []);
      setJobs(jobList || []);
      setHandlers(handlerList || []);
      setStatus(workerStatus || null);
      setError('');
    } catch (e: any) { notify(e.message, true); }
  }

  async function loadMetrics() {
    try { setMetrics(await apiText('/api/metrics')); setError(''); }
    catch (e: any) { notify(e.message, true); }
  }

  async function loadAudit() {
    try { setAudit(await api('/api/audit')); setError(''); }
    catch (e: any) { notify(e.message, true); }
  }

  useEffect(() => { loadCore(); if (can('metrics:read')) loadMetrics(); }, [role, tenant, token]);

  async function enqueue(kind: string, priority: string, metadata: string) {
    try {
      let url = `/api/jobs/${kind}?max_attempts=3&idempotency_key=${encodeURIComponent(`${kind}-${Date.now()}`)}&priority=${encodeURIComponent(priority)}`;
      if (metadata.trim()) url += `&metadata=${encodeURIComponent(metadata)}`;
      await api(url, { method: 'POST' });
      notify(`Queued ${kind}`);
      loadCore();
    } catch (e: any) { notify(e.message, true); }
  }

  async function act(path: string, verb: string, success: string) {
    try { await api(path, { method: 'POST' }); notify(success); loadCore(); }
    catch (e: any) { notify(e.message, true); }
  }

  function updateRole(next: Role) {
    setRole(next); store.set('role', next);
  }
  function updateTenant(next: string) {
    setTenant(next); store.set('tenant', next);
  }
  function updateToken(next: string) {
    setToken(next); store.set('token', next);
  }

  const visibleNav = NAV.filter(([, , permission]) => permission === 'overview' || can(permission));

  return (
    <div className="shell">
      <aside>
        <div className="brand"><Cloud />PeaCloud <small>v0.19.0</small></div>
        {visibleNav.map(([name, Icon]: any) => (
          <button key={name} className={page === name ? 'on' : ''} onClick={() => setPage(name)}>
            <Icon size={18} />{name}
          </button>
        ))}
        <div className="aside-foot">
          <ShieldCheck size={14} /> {token ? 'JWT mode' : 'Dev header mode'}
        </div>
      </aside>

      <main>
        <header>
          <div>
            <h1>{page}</h1>
            <p>Multi-cloud operations and resilient job processing</p>
          </div>
          <div className="controls">
            <label>Role
              <select value={role} onChange={(e) => updateRole(e.target.value as Role)}>
                {ROLES.map((r) => <option key={r}>{r}</option>)}
              </select>
            </label>
            <label>Tenant
              <input value={tenant} onChange={(e) => updateTenant(e.target.value)} aria-label="Tenant" />
            </label>
          </div>
        </header>

        {msg && <div className={error ? 'msg error' : 'msg'}>{msg}</div>}

        {page === 'Dashboard' && (
          <div className="cards">
            <article><span>Resources</span><b>{resources.length}</b></article>
            <article><span>Running</span><b>{resources.filter((x) => x.state === 'running').length}</b></article>
            <article><span>Queued jobs</span><b>{jobs.filter((x) => x.status === 'queued').length}</b></article>
            <article><span>Dead letters</span><b>{jobs.filter((x) => x.status === 'dead_letter').length}</b></article>
          </div>
        )}

        {page === 'Inventory' && (
          <section>
            <div className="title"><h2>Resource inventory</h2><button onClick={loadCore}><RefreshCw size={15} /> Refresh</button></div>
            {resources.length === 0 && <p className="empty">No resources for tenant “{tenant}”.</p>}
            {resources.map((resource) => (
              <div className="row" key={resource.id}>
                <span>{resource.name}</span>
                <span><i className={resource.state}>{resource.state}</i></span>
                <span>{resource.provider}</span>
                <span>{resource.type}</span>
                <span>{resource.region}</span>
              </div>
            ))}
          </section>
        )}

        {page === 'Workers' && (
          <section>
            <div className="title"><h2>Job workers</h2><button onClick={loadCore}><RefreshCw size={15} /> Refresh</button></div>
            {status && (
              <div className="status-grid">
                <span>Queued <b>{status.queued}</b></span>
                <span>Running <b>{status.running_jobs}</b></span>
                <span>Succeeded <b>{status.succeeded}</b></span>
                <span>Dead letter <b>{status.dead_letter}</b></span>
                <span>Workers <b>{status.worker_count}</b></span>
              </div>
            )}
            {jobs.length === 0 && <p className="empty">No jobs yet. Queue one below.</p>}
            {jobs.map((job) => (
              <div className="job" key={job.id}>
                <span>
                  <b>{job.kind}</b>
                  <small>{job.id} · {job.priority}{job.metadata && Object.keys(job.metadata).length ? ` · ${JSON.stringify(job.metadata)}` : ''}</small>
                </span>
                <span><i className={job.status}>{job.status}</i></span>
                <span>{job.attempts}/{job.max_attempts}</span>
                <span className="job-actions">
                  {can('job:cancel') && job.status === 'queued' && (
                    <button title="Cancel job" onClick={() => act(`/api/jobs/${job.id}/cancel`, 'POST', 'Job cancelled')}><XCircle size={14} /> Cancel</button>
                  )}
                  {can('job:retry') && job.status === 'dead_letter' && (
                    <button title="Retry dead letter" onClick={() => act(`/api/jobs/${job.id}/retry`, 'POST', 'Job requeued')}><RotateCcw size={14} /> Retry</button>
                  )}
                </span>
              </div>
            ))}
            {can('job:create') && (
              <div className="enqueue">
                <h3>Enqueue job</h3>
                <p className="hint">{handlers.length} registered handler{handlers.length === 1 ? '' : 's'} available from the plugin registry.</p>
                <div className="enqueue-row">
                  <select id="kind" aria-label="Job kind">
                    {handlers.length
                      ? handlers.map((handler) => <option key={handler.name} value={handler.name}>{handler.name}</option>)
                      : <option>diagnostic</option>}
                  </select>
                  <select id="priority" aria-label="Priority">
                    <option>normal</option><option>high</option><option>low</option>
                  </select>
                  <input id="metadata" placeholder='metadata JSON, e.g. {"reason":"smoke-test"}' />
                  <button onClick={() => {
                    const kind = (document.getElementById('kind') as HTMLSelectElement).value;
                    const priority = (document.getElementById('priority') as HTMLSelectElement).value;
                    const metadata = (document.getElementById('metadata') as HTMLInputElement).value;
                    enqueue(kind, priority, metadata);
                  }}><Play size={15} /> Queue</button>
                </div>
              </div>
            )}
            {can('worker:control') && (
              <div className="enqueue"><button onClick={() => act('/api/worker/run-one', 'POST', 'Processed one job')}><Play size={15} /> Run one job (API process)</button></div>
            )}
          </section>
        )}

        {page === 'Analytics' && (
          <section>
            <div className="title"><h2>Observability</h2><button onClick={loadMetrics}><RefreshCw size={15} /> Refresh metrics</button></div>
            <h3>Prometheus metrics</h3>
            <pre className="metrics">{metrics || 'No metrics loaded.'}</pre>
            {can('audit:read') && (
              <div className="audit">
                <div className="title"><h2>Audit trail · {tenant}</h2><button onClick={loadAudit}><RefreshCw size={15} /> Load audit</button></div>
                <table>
                  <thead><tr><th>Time</th><th>User</th><th>Tenant</th><th>Action</th><th>Resource</th><th>Details</th></tr></thead>
                  <tbody>
                    {audit.map((entry, index) => (
                      <tr key={`${entry.timestamp}-${index}`}>
                        <td>{new Date(entry.timestamp * 1000).toLocaleString()}</td>
                        <td>{entry.user}</td>
                        <td>{entry.tenant || '—'}</td>
                        <td>{entry.action}</td>
                        <td>{entry.resource}</td>
                        <td className="details">{JSON.stringify(entry.details)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}

        {page === 'Settings' && (
          <section>
            <div className="title"><h2>Connection</h2></div>
            <label className="field">Bearer token (production)
              <div className="token-row">
                <input type="password" value={token} placeholder="Leave empty to use dev headers" onChange={(e) => updateToken(e.target.value)} />
                {token && <button onClick={() => updateToken('')}><LogOut size={14} /> Clear</button>}
              </div>
            </label>
            <p className="hint"><KeyRound size={14} /> In production, set <code>PEACLOUD_JWT_SECRET</code> on the server and paste a signed JWT here. Dev headers are rejected unless <code>PEACLOUD_DEV_MODE=true</code>.</p>
            <p className="hint">Role: <b>{role}</b> · Tenant: <b>{tenant}</b> · Version: <b>0.19.0</b></p>
          </section>
        )}
      </main>
    </div>
  );
}

const root = createRoot(document.getElementById('root')!);
root.render(<App />);
