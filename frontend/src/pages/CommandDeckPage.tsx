import { createPortal } from 'react-dom';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import {
  Activity,
  ArrowUpRight,
  Bot,
  Boxes,
  Check,
  ChevronRight,
  Crosshair,
  Database,
  Download,
  ExternalLink,
  Link2,
  Loader2,
  Maximize,
  Minus,
  Pause,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Settings,
  SlidersHorizontal,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  Users,
  Workflow,
  X,
  Zap,
} from 'lucide-react';
import deckCss from '../deck/deck.css?inline';
import { useOpsData } from '../deck/useOpsData';
import { useAppStore } from '../lib/store';
import {
  createManagedAgent,
  deleteManagedAgent,
  pauseManagedAgent,
  pullModel,
  resumeManagedAgent,
  runManagedAgent,
  updateManagedAgent,
} from '../lib/api';
import type { ManagedAgent } from '../lib/api';

type Surface = 'org' | 'fabric' | 'links';

interface DeckNode {
  id: string;
  code: string;
  name: string;
  desc: string;
  foot: string;
  tier: number;
  color: string;
  x: number;
  y: number;
  w: number;
  h: number;
  size: number;
  status: string;
  kind: 'system' | 'agent' | 'model' | 'connector' | 'action';
  agentId?: string;
}

interface LayoutOverride {
  x?: number;
  y?: number;
  size?: number;
  color?: string;
}

const LAYOUT_KEY = 'oj-deck-layout-v1';
const W = 1600;
const H = 1020;
const TIERS = [
  { i: 0, label: 'Direction', y: 56 },
  { i: 1, label: 'Orchestration', y: 214 },
  { i: 2, label: 'Management', y: 378 },
  { i: 3, label: 'Agents', y: 548 },
  { i: 4, label: 'Shared context', y: 744 },
  { i: 5, label: 'Models / sources', y: 912 },
];
const PALETTE = ['#ffd700', '#ffb020', '#ff8a1e', '#ff2a85', '#00e5ff', '#a259ff', '#7bffc9', '#ffffff'];

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v));
const pad = (n: number, len = 2) => String(Math.max(0, Math.floor(n))).padStart(len, '0');

function statusOf(agent: ManagedAgent): string {
  switch (agent.status) {
    case 'running':
      return 'ACTIVE';
    case 'paused':
      return 'PAUSED';
    case 'error':
    case 'needs_attention':
    case 'budget_exceeded':
    case 'stalled':
      return 'ATTENTION';
    case 'archived':
      return 'ARCHIVED';
    default:
      return 'IDLE';
  }
}

function loadLayout(): Record<string, LayoutOverride> {
  try {
    const raw = localStorage.getItem(LAYOUT_KEY);
    return raw ? (JSON.parse(raw) as Record<string, LayoutOverride>) : {};
  } catch {
    return {};
  }
}

/* ------------------------------------------------------------------ shell */

function DeckShadow({ children }: { children: React.ReactNode }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const [mount, setMount] = useState<HTMLElement | null>(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const root = host.shadowRoot ?? host.attachShadow({ mode: 'open' });
    root.innerHTML = '';
    const style = document.createElement('style');
    style.textContent = deckCss;
    const target = document.createElement('div');
    target.style.height = '100%';
    root.append(style, target);
    setMount(target);
    return () => {
      root.innerHTML = '';
      setMount(null);
    };
  }, []);

  return (
    <div
      ref={hostRef}
      style={{ height: '100%', width: '100%', overflow: 'auto', background: '#000' }}
      data-testid="command-deck"
    >
      {mount ? createPortal(children, mount) : null}
    </div>
  );
}

function Panel({
  ix,
  title,
  sub,
  accent = 'var(--gold)',
  right,
  children,
}: {
  ix: string;
  title: string;
  sub?: string;
  accent?: string;
  right?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className="panel" style={{ '--accent': accent } as React.CSSProperties}>
      <div className="panel-hd">
        <span className="p-ix">{ix}</span>
        <h2 className="p-tt">
          {title}
          {sub ? (
            <>
              {' '}
              <span>// {sub}</span>
            </>
          ) : null}
        </h2>
        {right ? <div style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>{right}</div> : null}
      </div>
      <div className="panel-bd">{children}</div>
    </section>
  );
}

/* -------------------------------------------------------------------- page */

export function CommandDeckPage({ surface = 'org' }: { surface?: Surface }) {
  const navigate = useNavigate();
  const ops = useOpsData();
  const [tab, setTab] = useState<Surface>(surface);
  const [selectedId, setSelectedId] = useState('sys:dot');
  const [editing, setEditing] = useState(false);
  const [layout, setLayout] = useState<Record<string, LayoutOverride>>(loadLayout);
  const [view, setView] = useState({ x: 0, y: 0, k: 0.52 });
  const [panning, setPanning] = useState(false);
  const [pulse, setPulse] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string>('Console linked to the local OpenJarvis API.');
  const [form, setForm] = useState({ name: '', template: '', model: '', type: 'managed' });
  const [pullName, setPullName] = useState('');
  const [agentDraft, setAgentDraft] = useState('');

  const frameRef = useRef<HTMLDivElement>(null);
  const panRef = useRef<HTMLDivElement>(null);
  const panDrag = useRef<{ sx: number; sy: number; ox: number; oy: number } | null>(null);
  const nodeDrag = useRef<{ id: string; sx: number; sy: number; ox: number; oy: number } | null>(null);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const userMoved = useRef(false);

  useEffect(() => setTab(surface), [surface]);

  // The deck is a dark surface; keep the app shell in dark mode while mounted
  // and collapse the mobile drawer so it cannot cover the console.
  useEffect(() => {
    const store = useAppStore.getState();
    const prevTheme = store.settings.theme;
    store.updateSettings({ theme: 'dark' });
    if (window.innerWidth < 900) store.setSidebarOpen(false);
    return () => {
      useAppStore.getState().updateSettings({ theme: prevTheme });
    };
  }, []);

  const saveLayout = useCallback((next: Record<string, LayoutOverride>) => {
    setLayout(next);
    try {
      localStorage.setItem(LAYOUT_KEY, JSON.stringify(next));
    } catch {
      /* private mode */
    }
  }, []);

  const patchNodeLayout = (id: string, patch: LayoutOverride) => {
    saveLayout({ ...layout, [id]: { ...layout[id], ...patch } });
  };

  /* ------------------------------------------------------------ node model */

  const nodes: DeckNode[] = useMemo(() => {
    const base: DeckNode[] = [
      {
        id: 'sys:ceo',
        code: 'CEO',
        name: 'You',
        desc: 'Direction, final approval and accountability',
        foot: 'Organization owner',
        tier: 0,
        color: '#ffd700',
        x: 666,
        y: 56,
        w: 220,
        h: 112,
        size: 1,
        status: 'ACTIVE',
        kind: 'system',
      },
      {
        id: 'sys:dot',
        code: 'DOT',
        name: 'Dot',
        desc: ops.info ? `${ops.info.engine} · ${ops.info.model}` : 'Orchestrating the local runtime',
        foot: 'Reports to CEO',
        tier: 1,
        color: '#ffb020',
        x: 676,
        y: 214,
        w: 200,
        h: 112,
        size: 1,
        status: ops.health ? 'ACTIVE' : 'OFFLINE',
        kind: 'system',
      },
      {
        id: 'sys:gm',
        code: 'GM',
        name: 'Operations',
        desc: 'Coordinating agents, tasks and schedules',
        foot: 'Reports to Dot',
        tier: 2,
        color: '#ffd700',
        x: 289,
        y: 378,
        w: 210,
        h: 108,
        size: 1,
        status: ops.agents.length ? 'ACTIVE' : 'IDLE',
        kind: 'system',
      },
      {
        id: 'sys:ops',
        code: 'OPS',
        name: 'Runtime',
        desc: `${ops.tools.length} tools · ${ops.connectors.length} connectors`,
        foot: 'Reports to Dot',
        tier: 2,
        color: '#ff8a1e',
        x: 1058,
        y: 378,
        w: 210,
        h: 108,
        size: 1,
        status: ops.health ? 'ACTIVE' : 'OFFLINE',
        kind: 'system',
      },
      {
        id: 'sys:brn',
        code: 'BRN',
        name: 'Shared Brain',
        desc: 'Traces, memory and context routing',
        foot: 'Shared by every agent',
        tier: 4,
        color: '#fff3c4',
        x: 666,
        y: 744,
        w: 220,
        h: 112,
        size: 1,
        status: 'SYNC',
        kind: 'system',
      },
    ];

    const shown = ops.agents.slice(0, 6);
    const slots = Math.max(shown.length, 1);
    const span = 1360;
    shown.forEach((agent, i) => {
      const w = 168;
      const x = 116 + (shown.length === 1 ? span / 2 - w / 2 : (i * (span - w)) / Math.max(1, slots - 1));
      base.push({
        id: `agent:${agent.id}`,
        code: (agent.name || 'AGT').slice(0, 3).toUpperCase(),
        name: agent.name,
        desc: agent.current_activity || `${agent.agent_type} · ${agent.status}`,
        foot: agent.config?.model ? `Model · ${String(agent.config.model)}` : `Type · ${agent.agent_type}`,
        tier: 3,
        color: '#00e5ff',
        x,
        y: 548,
        w,
        h: 104,
        size: 1,
        status: statusOf(agent),
        kind: 'agent',
        agentId: agent.id,
      });
    });
    if (!shown.length) {
      base.push({
        id: 'agent:none',
        code: 'NEW',
        name: 'Create an agent',
        desc: 'No managed agents yet — spawn one from the panel',
        foot: 'Opens the agent studio',
        tier: 3,
        color: '#ff2a85',
        x: 716,
        y: 548,
        w: 188,
        h: 104,
        size: 1,
        status: 'EMPTY',
        kind: 'action',
      });
    }
    if (ops.agents.length > 6) {
      base.push({
        id: 'agent:more',
        code: `+${ops.agents.length - 6}`,
        name: 'More agents',
        desc: 'Open the full agent studio',
        foot: 'Agents page',
        tier: 3,
        color: '#a259ff',
        x: 1370,
        y: 548,
        w: 150,
        h: 104,
        size: 1,
        status: 'LINK',
        kind: 'action',
      });
    }

    const collaborators = ops.models.slice(0, 2);
    collaborators.forEach((m, i) => {
      base.push({
        id: `model:${m.id}`,
        code: (m.owned_by || 'AI').slice(0, 3).toUpperCase(),
        name: m.id,
        desc: `Served by ${m.owned_by}`,
        foot: 'Connected model',
        tier: 5,
        color: i === 0 ? '#00e5ff' : '#a259ff',
        x: i === 0 ? 540 : 840,
        y: 912,
        w: 200,
        h: 100,
        size: 1,
        status: 'READY',
        kind: 'model',
      });
    });
    if (!collaborators.length) {
      base.push({
        id: 'model:none',
        code: 'AI',
        name: 'Connect a model',
        desc: 'No model reported by the engine',
        foot: 'Open settings',
        tier: 5,
        color: '#00e5ff',
        x: 540,
        y: 912,
        w: 200,
        h: 100,
        size: 1,
        status: 'OFFLINE',
        kind: 'action',
      });
    }

    return base.map((n) => {
      const o = layout[n.id];
      return o ? { ...n, x: o.x ?? n.x, y: o.y ?? n.y, size: o.size ?? n.size, color: o.color ?? n.color } : n;
    });
  }, [ops.agents, ops.models, ops.health, ops.info, ops.tools.length, ops.connectors.length, layout]);

  const selected = nodes.find((n) => n.id === selectedId) ?? nodes[0];
  const selectedAgent = selected.kind === 'agent' && selected.agentId ? ops.agents.find((a) => a.id === selected.agentId) ?? null : null;

  useEffect(() => {
    setAgentDraft(selectedAgent?.name ?? '');
  }, [selectedAgent?.id, selectedAgent?.name]);

  /* ------------------------------------------------------------- viewport */

  useEffect(() => {
    const el = panRef.current;
    if (!el) return;
    const fit = () => {
      const r = el.getBoundingClientRect();
      if (r.width < 20) return;
      const k = clamp(Math.min((r.width - 40) / 1460, (r.height - 30) / 960), 0.3, 1.1);
      if (!userMoved.current) setView({ k, x: (r.width - 1420 * k) / 2 - 90 * k, y: 12 });
    };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const el = frameRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      userMoved.current = true;
      setView((v) => ({ ...v, k: clamp(v.k * (e.deltaY < 0 ? 1.08 : 0.925), 0.24, 1.8) }));
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, []);

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('.org-node')) return;
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pointers.current.size === 1) {
      panDrag.current = { sx: e.clientX, sy: e.clientY, ox: view.x, oy: view.y };
      setPanning(true);
    }
  };
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!pointers.current.has(e.pointerId)) return;
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const p = panDrag.current;
    if (!p) return;
    if (Math.abs(e.clientX - p.sx) + Math.abs(e.clientY - p.sy) > 4) userMoved.current = true;
    setView((v) => ({ ...v, x: p.ox + (e.clientX - p.sx), y: p.oy + (e.clientY - p.sy) }));
  };
  const onPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    pointers.current.delete(e.pointerId);
    if (!pointers.current.size) {
      panDrag.current = null;
      setPanning(false);
    }
  };

  const nodeDown = (e: React.PointerEvent<HTMLDivElement>, n: DeckNode) => {
    e.stopPropagation();
    setSelectedId(n.id);
    if (!editing) return;
    nodeDrag.current = { id: n.id, sx: e.clientX, sy: e.clientY, ox: n.x, oy: n.y };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const nodeMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = nodeDrag.current;
    if (!d) return;
    e.stopPropagation();
    patchNodeLayout(d.id, {
      x: clamp(Math.round((d.ox + (e.clientX - d.sx) / view.k) / 10) * 10, 0, W - 120),
      y: clamp(Math.round((d.oy + (e.clientY - d.sy) / view.k) / 10) * 10, 0, H - 90),
    });
  };

  /* --------------------------------------------------------------- actions */

  const run = async (label: string, fn: () => Promise<unknown>, done: string) => {
    setBusy(label);
    try {
      await fn();
      await ops.refresh();
      setNotice(done);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : `${label} failed`);
    } finally {
      setBusy(null);
    }
  };

  const createAgent = () =>
    run(
      'create',
      () =>
        createManagedAgent({
          name: form.name.trim() || 'New agent',
          template_id: form.template || undefined,
          agent_type: form.type.trim() || ops.templates.find((t) => t.id === form.template)?.agent_type || 'managed',
          config: form.model ? { model: form.model } : {},
        }),
      `Agent “${form.name.trim() || 'New agent'}” created and linked.`,
    ).then(() => setForm({ name: '', template: '', model: form.model, type: 'managed' }));

  const spawnTemplate = (templateId: string, name: string, agentType: string) =>
    run(
      `spawn-${templateId}`,
      () => createManagedAgent({ name, template_id: templateId, agent_type: agentType }),
      `Spawned “${name}” from template.`,
    );

  const saveAgentName = () => {
    if (!selectedAgent || !agentDraft.trim() || agentDraft === selectedAgent.name) return;
    void run('rename', () => updateManagedAgent(selectedAgent.id, { name: agentDraft.trim() }), 'Agent renamed.');
  };

  const removeAgent = () => {
    if (!selectedAgent) return;
    if (!window.confirm(`Delete agent “${selectedAgent.name}”? This cannot be undone.`)) return;
    void run('delete', () => deleteManagedAgent(selectedAgent.id), 'Agent deleted.');
  };

  const setTabAndRoute = (next: Surface) => {
    setTab(next);
    navigate(next === 'org' ? '/command-deck' : next === 'fabric' ? '/ai-fabric' : '/link-matrix');
  };

  const linkRows = useMemo(
    () => [
      { label: 'Chat', path: '/chat', kind: 'route', status: 'open', detail: 'Conversation surface' },
      { label: 'Dashboard', path: '/dashboard', kind: 'route', status: 'open', detail: 'Synapse console' },
      { label: 'Telemetry', path: '/telemetry', kind: 'route', status: 'open', detail: 'Energy, savings + traces' },
      { label: 'Data Sources', path: '/data-sources', kind: 'route', status: `${ops.connectors.filter((c) => c.connected).length}/${ops.connectors.length}`, detail: 'Connectors' },
      { label: 'Agents', path: '/agents', kind: 'route', status: `${ops.agents.length}`, detail: 'Agent studio' },
      { label: 'Logs', path: '/logs', kind: 'route', status: 'open', detail: 'Server logs' },
      { label: 'Settings', path: '/settings', kind: 'route', status: 'open', detail: 'Models, keys, API URL' },
      { label: 'Get Started', path: '/get-started', kind: 'route', status: 'open', detail: 'Setup checklist' },
      { label: 'Health', path: '/health', kind: 'api', status: ops.health ? 'ok' : 'down', detail: 'GET /health' },
      { label: 'Server info', path: '/v1/info', kind: 'api', status: ops.info ? `${ops.info.engine}` : '—', detail: 'GET /v1/info' },
      { label: 'Managed agents', path: '/v1/managed-agents', kind: 'api', status: `${ops.agents.length}`, detail: 'CRUD /v1/managed-agents' },
      { label: 'Templates', path: '/v1/templates', kind: 'api', status: `${ops.templates.length}`, detail: 'GET /v1/templates' },
      { label: 'Models', path: '/v1/models', kind: 'api', status: `${ops.models.length}`, detail: 'GET /v1/models' },
      { label: 'Tools', path: '/v1/tools', kind: 'api', status: `${ops.tools.length}`, detail: 'GET /v1/tools' },
      { label: 'Connectors', path: '/v1/connectors', kind: 'api', status: `${ops.connectors.length}`, detail: 'GET /v1/connectors' },
      { label: 'Channels', path: '/v1/channels', kind: 'api', status: 'open', detail: 'GET /v1/channels' },
      { label: 'Approvals', path: '/v1/approvals/pending', kind: 'api', status: 'open', detail: 'Pending approvals' },
    ],
    [ops.agents.length, ops.connectors, ops.health, ops.info, ops.models.length, ops.templates.length, ops.tools.length],
  );

  const ticker = (
    <>
      {nodes.map((n) => (
        <span className="tk-item" key={n.id}>
          <b>{n.code}</b> {n.name.toUpperCase()} <i>{n.status}</i>
        </span>
      ))}
      {nodes.map((n) => (
        <span className="tk-sep" key={`sep-${n.id}`}>
          //
        </span>
      ))}
    </>
  );

  const tierCounts = TIERS.map((t) => ({ ...t, count: nodes.filter((n) => n.tier === t.i).length }));

  return (
    <DeckShadow>
      <div className={`syn-app ${pulse ? '' : ''}`} data-surface={tab}>
        {/* ------------------------------------------------------------- header */}
        <header className="hdr">
          <div className="hdr-in">
            <div className="brand">
              <div className="mark">
                <svg viewBox="0 0 32 32" fill="none" aria-hidden="true">
                  <circle cx="16" cy="16" r="11.5" stroke="#ffd700" strokeWidth="1" opacity=".85" />
                  <circle cx="16" cy="16" r="7" stroke="#ffd700" strokeWidth=".7" strokeDasharray="1 3" opacity=".5" />
                  <circle cx="16" cy="16" r="2.6" fill="#ffd700" />
                </svg>
              </div>
              <div>
                <div className="wm-main">
                  BLVCK<b>_</b>SYNNASE
                </div>
                <div className="wm-sub">OpenJarvis command deck</div>
              </div>
            </div>
            <div className="live">
              <span className="dot" />
              <b>{ops.health === false ? 'LINK DOWN' : 'LINKED'}</b>
              <span>{ops.agents.length} AGENTS</span>
            </div>

            <div className="reads">
              <div className="read">
                <div className="read-l">Agents</div>
                <div className="read-v">
                  <em>{pad(ops.agents.length)}</em> <i>managed</i>
                </div>
              </div>
              <div className="read">
                <div className="read-l">Models</div>
                <div className="read-v">
                  {pad(ops.models.length)} <i>served</i>
                </div>
              </div>
              <div className="read">
                <div className="read-l">Sources</div>
                <div className="read-v">
                  {ops.connectors.filter((c) => c.connected).length}
                  <i>/{ops.connectors.length}</i>
                </div>
              </div>
              <div className="read">
                <div className="read-l">Tools</div>
                <div className="read-v">{pad(ops.tools.length)}</div>
              </div>
            </div>

            <div className="tools">
              <button className="btn btn-ghost" onClick={() => void ops.refresh()} aria-label="Refresh backend state">
                {ops.loading ? <Loader2 size={12} className="spin" /> : <RefreshCw size={12} />}
                <span className="btn-t">Refresh</span>
              </button>
              <button className="btn btn-ghost" onClick={() => navigate('/agents')}>
                <Bot size={12} />
                <span className="btn-t">Agents</span>
              </button>
              <button className="btn btn-gold" onClick={() => setTabAndRoute('org')}>
                <Zap size={12} />
                <span className="btn-t">Command deck</span>
              </button>
            </div>
          </div>
          <div className="ticker" aria-hidden="true">
            <div className="tk-track">{ticker}{ticker}</div>
          </div>
        </header>

        <div className="shell">
          {/* ----------------------------------------------------------- toolbar */}
          <div className="toolbar">
            <div className="tl-l">
              <span className="tl-cap">Surface</span>
              <div className="seg">
                <button className={`seg-btn ${tab === 'org' ? 'is-on' : ''}`} onClick={() => setTabAndRoute('org')}>
                  Org grid<span className="seg-n">{nodes.length}</span>
                </button>
                <button className={`seg-btn ${tab === 'fabric' ? 'is-on' : ''}`} onClick={() => setTabAndRoute('fabric')}>
                  AI fabric<span className="seg-n">{ops.models.length + ops.templates.length}</span>
                </button>
                <button className={`seg-btn ${tab === 'links' ? 'is-on' : ''}`} onClick={() => setTabAndRoute('links')}>
                  Link matrix<span className="seg-n">{linkRows.length}</span>
                </button>
              </div>
              <span className="note">
                SHOWING <b>{nodes.length}</b> NODES · {ops.error ?? 'ALL LINKS REPORTING'}
              </span>
            </div>
            <div className="tl-r">
              <button className={`btn btn-ghost btn-sm ${editing ? 'is-on' : ''}`} onClick={() => setEditing((v) => !v)}>
                <SlidersHorizontal size={12} />
                <span className="btn-t">{editing ? 'Editing layout' : 'Edit layout'}</span>
              </button>
              <button className="btn btn-ghost btn-sm" onClick={() => navigate('/settings')}>
                <Settings size={12} />
                <span className="btn-t">Settings</span>
              </button>
              <button className="btn btn-ghost btn-sm" onClick={() => navigate('/data-sources')}>
                <Database size={12} />
                <span className="btn-t">Sources</span>
              </button>
            </div>
          </div>

          {/* ---------------------------------------------------------------- org */}
          {tab === 'org' && (
            <div className="layout">
              <aside className="rail rail-l">
                <Panel ix="01" title="Runtime" sub="SERVER" accent="var(--gold)" right={<span className="p-sub">{ops.health ? 'ONLINE' : 'DOWN'}</span>}>
                  <div className="statgrid">
                    <div className="stat"><div className="stat-l">Engine</div><div className="stat-v" style={{ fontSize: 11 }}>{ops.info?.engine ?? '—'}</div></div>
                    <div className="stat"><div className="stat-l">Model</div><div className="stat-v" style={{ fontSize: 10 }}>{ops.info?.model ?? '—'}</div></div>
                    <div className="stat"><div className="stat-l">Agents</div><div className="stat-v gd">{pad(ops.agents.length)}</div></div>
                    <div className="stat"><div className="stat-l">Templates</div><div className="stat-v">{pad(ops.templates.length)}</div></div>
                  </div>
                </Panel>

                <Panel ix="02" title="Agent load" sub="STATUS" accent="var(--gold-2)">
                  {['running', 'idle', 'paused', 'error'].map((s) => {
                    const count = ops.agents.filter((a) => a.status === s).length;
                    const pct = ops.agents.length ? Math.round((count / ops.agents.length) * 100) : 0;
                    return (
                      <div className="seg-row" key={s}>
                        <span className="seg-lab">{s}</span>
                        <span className="seg-bar">
                          {Array.from({ length: 24 }, (_, i) => (
                            <i key={i} className={`seg-block ${i < Math.round((pct / 100) * 24) ? 'on' : ''}`} style={{ '--c': s === 'error' ? 'var(--magenta)' : 'var(--gold)' } as React.CSSProperties} />
                          ))}
                        </span>
                        <span className="seg-num">{count}</span>
                      </div>
                    );
                  })}
                  <div className="hint" style={{ marginTop: 8 }}>
                    Agent states are read from <b>/v1/managed-agents</b> and refreshed every 15s.
                  </div>
                </Panel>

                <Panel ix="03" title="Models" sub="SERVED" accent="var(--cyan)">
                  <div className="tiers">
                    {ops.models.slice(0, 6).map((m) => (
                      <div className="tier-row" key={m.id}>
                        <span className="tier-lab" title={m.id}>{m.id.slice(0, 14)}</span>
                        <span className="tier-track"><span className="tier-fill" style={{ width: '72%' }} /></span>
                        <span className="tier-n">{m.owned_by.slice(0, 3)}</span>
                      </div>
                    ))}
                    {!ops.models.length && <span className="hint">No models reported. Open Settings to connect a provider.</span>}
                  </div>
                </Panel>

                <Panel ix="04" title="Tools + sources" sub="STACK" accent="var(--orange)">
                  <div className="statgrid">
                    <div className="stat"><div className="stat-l">Tools</div><div className="stat-v">{ops.tools.length}</div></div>
                    <div className="stat"><div className="stat-l">Connectors</div><div className="stat-v">{ops.connectors.length}</div></div>
                    <div className="stat"><div className="stat-l">Connected</div><div className="stat-v gd">{ops.connectors.filter((c) => c.connected).length}</div></div>
                    <div className="stat"><div className="stat-l">Templates</div><div className="stat-v">{ops.templates.length}</div></div>
                  </div>
                  <div className="cfg-actions" style={{ marginTop: 8 }}>
                    <button className="btn btn-ghost btn-sm" onClick={() => setTabAndRoute('fabric')}>AI fabric</button>
                    <button className="btn btn-ghost btn-sm" onClick={() => setTabAndRoute('links')}>Link matrix</button>
                  </div>
                </Panel>

                <Panel ix="05" title="Live log" sub="ACTIONS" accent="var(--violet)">
                  <div className="feed">
                    <div className="feed-row"><span className="feed-c">OPS</span><span className="feed-t">{notice}</span></div>
                    <div className="feed-row"><span className="feed-c">API</span><span className="feed-t">{ops.info ? `${ops.info.engine} · ${ops.info.model}` : 'Waiting for server info'}</span></div>
                    <div className="feed-row"><span className="feed-c">NET</span><span className="feed-t">{ops.health ? 'Health check passed' : 'Health check failed'}</span></div>
                  </div>
                </Panel>
              </aside>

              <div className="stage">
                <div className="frame" ref={frameRef}>
                  <div className="frame-stars" />
                  <div className="frame-veil" />
                  <div className="frame-scan" />
                  <span className="brk tl" /><span className="brk tr" /><span className="brk bl" /><span className="brk br" />

                  <div className="frame-band" onPointerDown={(e) => e.stopPropagation()}>
                    <div className="fb-l">
                      <div className="st-kicker"><Sparkles size={11} /> Organization grid <span>//</span> live backend</div>
                      <div className="fb-title">BLVCK_SYNNASE <b>// ORG {nodes.length}</b></div>
                    </div>
                    <div className="fb-r">
                      <span className="fb-meta">{ops.agents.length} agents · {ops.models.length} models</span>
                      <span className="hud-chip is-live"><span className="dot" style={{ width: 4, height: 4 }} /><b>{ops.health ? 'LIVE' : 'OFFLINE'}</b></span>
                      <span className="hud-chip">ZOOM <b>{Math.round(view.k * 100)}%</b></span>
                      <button className="hud-ico" onClick={() => void ops.refresh()} aria-label="Refresh"><RefreshCw size={12} /></button>
                      <button className={`hud-ico ${editing ? 'is-on' : ''}`} onClick={() => setEditing((v) => !v)} aria-label="Edit layout"><SlidersHorizontal size={12} /></button>
                      <button className="hud-ico" onClick={() => setView({ x: 20, y: 12, k: 0.62 })} aria-label="Fit"><Maximize size={12} /></button>
                    </div>
                  </div>

                  <div
                    className={`frame-pan ${panning ? 'is-drag' : ''}`}
                    ref={panRef}
                    onPointerDown={onPointerDown}
                    onPointerMove={onPointerMove}
                    onPointerUp={onPointerUp}
                    onPointerCancel={onPointerUp}
                  >
                    <div className="org-space" style={{ width: W, height: H, transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})` }}>
                      <svg className="org-wires" width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-hidden="true">
                        <defs>
                          <radialGradient id="coreGlow">
                            <stop offset="0%" stopColor="#ffd700" stopOpacity=".5" />
                            <stop offset="45%" stopColor="#ffb020" stopOpacity=".14" />
                            <stop offset="100%" stopColor="#ffb020" stopOpacity="0" />
                          </radialGradient>
                        </defs>
                        <circle cx="776" cy="470" r="250" fill="url(#coreGlow)" opacity=".45" />
                        {[150, 250, 350, 450].map((r, i) => (
                          <circle key={r} cx="776" cy="470" r={r} fill="none" stroke="#ffd700" strokeOpacity={i === 0 ? 0.2 : 0.1} strokeWidth="1" strokeDasharray={i % 2 ? '2 9' : '1 14'} />
                        ))}
                        {Array.from({ length: 20 }, (_, i) => {
                          const a = (i / 20) * Math.PI * 2;
                          return <line key={i} x1={776 + Math.cos(a) * 150} y1={470 + Math.sin(a) * 150} x2={776 + Math.cos(a) * 450} y2={470 + Math.sin(a) * 450} stroke="#ffd700" strokeOpacity=".05" />;
                        })}
                        <circle cx="776" cy="470" r="6" fill="#ffd700" opacity=".85" style={{ filter: 'drop-shadow(0 0 10px #ffd700)' }} />

                        {TIERS.map((t) => (
                          <line key={t.i} x1="60" y1={t.y - 18} x2={W - 60} y2={t.y - 18} stroke="#ffd700" strokeOpacity=".06" strokeDasharray="2 12" />
                        ))}

                        {nodes
                          .filter((n) => n.tier > 0 && n.tier !== 4 && n.tier !== 5)
                          .map((n) => {
                            const parent = n.tier === 1 ? nodes.find((p) => p.id === 'sys:ceo') : n.tier === 2 ? nodes.find((p) => p.id === 'sys:dot') : n.tier === 3 ? nodes.find((p) => p.id === (n.kind === 'agent' ? 'sys:gm' : 'sys:gm')) : null;
                            if (!parent) return null;
                            const x1 = parent.x + (parent.w * parent.size) / 2;
                            const y1 = parent.y + parent.h * parent.size;
                            const x2 = n.x + (n.w * n.size) / 2;
                            const dy = Math.max(34, (n.y - y1) * 0.5);
                            const d = `M ${x1} ${y1} C ${x1} ${y1 + dy}, ${x2} ${n.y - dy}, ${x2} ${n.y}`;
                            return <path key={`e-${n.id}`} d={d} fill="none" stroke="#ffd700" strokeOpacity=".24" strokeWidth="1" />;
                          })}

                        {nodes
                          .filter((n) => n.tier === 3 || n.tier === 2)
                          .map((n) => {
                            const brn = nodes.find((p) => p.id === 'sys:brn');
                            if (!brn) return null;
                            const x1 = n.x + (n.w * n.size) / 2;
                            const y1 = n.y + n.h * n.size;
                            const x2 = brn.x + (brn.w * brn.size) / 2;
                            const dy = Math.max(40, (brn.y - y1) * 0.4);
                            return <path key={`b-${n.id}`} d={`M ${x1} ${y1} C ${x1} ${y1 + dy}, ${x2} ${brn.y - dy}, ${x2} ${brn.y}`} fill="none" stroke="#ffd700" strokeOpacity=".12" strokeWidth="1" strokeDasharray="2 7" />;
                          })}

                        {nodes
                          .filter((n) => n.tier === 5)
                          .map((n) => {
                            const brn = nodes.find((p) => p.id === 'sys:brn');
                            if (!brn) return null;
                            const x1 = brn.x + (brn.w * brn.size) / 2;
                            const y1 = brn.y + brn.h * brn.size;
                            const x2 = n.x + (n.w * n.size) / 2;
                            const dy = Math.max(34, (n.y - y1) * 0.5);
                            return <path key={`m-${n.id}`} d={`M ${x1} ${y1} C ${x1} ${y1 + dy}, ${x2} ${n.y - dy}, ${x2} ${n.y}`} fill="none" stroke="#ffd700" strokeOpacity=".2" strokeWidth="1" />;
                          })}

                        {pulse && nodes.map((n, i) => (
                          <circle key={`p-${n.id}`} cx={n.x + (n.w * n.size) / 2} cy={n.y + n.h * n.size * 0.5} r={3 + (i % 3)} fill="#fff6d0" opacity=".6" style={{ filter: 'drop-shadow(0 0 6px #ffd700)' }} />
                        ))}
                      </svg>

                      {TIERS.map((t) => (
                        <div className="org-tier" key={t.i} style={{ left: 26, top: t.y - 7 }}>
                          T{t.i} · {t.label}
                        </div>
                      ))}

                      {nodes.map((n) => (
                        <div
                          key={n.id}
                          role="button"
                          tabIndex={0}
                          aria-label={`${n.name}, ${n.status}`}
                          title={`${n.name} — ${n.desc}`}
                          className={`org-node is-lod ${selected.id === n.id ? 'is-sel' : ''}`}
                          style={{
                            left: n.x,
                            top: n.y,
                            width: n.w,
                            height: n.h,
                            transform: `scale(${n.size})`,
                            transformOrigin: 'top left',
                            '--nc': n.color,
                            zIndex: selected.id === n.id ? 4 : 1,
                          } as React.CSSProperties}
                          onPointerDown={(e) => nodeDown(e, n)}
                          onPointerMove={nodeMove}
                          onPointerUp={() => (nodeDrag.current = null)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault();
                              setSelectedId(n.id);
                            }
                          }}
                        >
                          <i className="nc tl" /><i className="nc tr" /><i className="nc bl" /><i className="nc br" />
                          <div className="on-top">
                            <span className="on-code">{n.code}</span>
                            <span className="on-state"><i />{n.status}</span>
                          </div>
                          <div className="on-name">{n.name}</div>
                          <div className="on-desc">{n.desc}</div>
                          <div className="on-foot">{n.foot}</div>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="hud frame-foot" onPointerDown={(e) => e.stopPropagation()}>
                    <div className="legend">
                      <span className="lg-item"><span className="lg-dot" style={{ background: '#ffd700' }} />Reporting</span>
                      <span className="lg-item"><span className="lg-dot" style={{ background: '#ffb020' }} />Context</span>
                      <span className="lg-item"><span className="lg-dot" style={{ background: '#00e5ff' }} />Models</span>
                    </div>
                    <div className="probs">
                      {tierCounts.filter((t) => t.i >= 3).map((t) => (
                        <div className="prob" key={t.i}>
                          <span className="prob-l">{t.label.slice(0, 4)}</span>
                          <span className="prob-t"><span className="prob-f" style={{ width: `${(t.count / nodes.length) * 100}%`, background: '#ffd700' }} /></span>
                          <span className="prob-v">{t.count}</span>
                        </div>
                      ))}
                    </div>
                    <span className="frame-hint">Drag pan · scroll zoom · click inspect</span>
                  </div>
                </div>

                <section className="panel mob-org" style={{ '--accent': 'var(--gold)' } as React.CSSProperties}>
                  <div className="panel-hd"><span className="p-ix">00</span><h2 className="p-tt">Organization grid <span>// COMPACT</span></h2><span className="p-sub">{nodes.length} NODES</span></div>
                  <div className="panel-bd">
                    <div className="mtiers">
                      {TIERS.map((t) => {
                        const group = nodes.filter((n) => n.tier === t.i);
                        if (!group.length) return null;
                        return (
                          <div className="mtier" key={t.i}>
                            <div className="mtier-h"><b>T{t.i}</b>{t.label}<span>{group.length}</span></div>
                            <div className="mtier-nodes">
                              {group.map((n) => (
                                <button key={n.id} className={`mnode ${selected.id === n.id ? 'is-on' : ''}`} style={{ '--nc': n.color } as React.CSSProperties} onClick={() => setSelectedId(n.id)}>
                                  <span className="mnode-code">{n.code}</span>
                                  <span className="mnode-body"><b>{n.name}</b><em>{n.desc}</em><i>{n.foot}</i></span>
                                  <span className="mnode-state"><i />{n.status}</span>
                                </button>
                              ))}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                </section>

                <Panel ix="06" title="Agent tape" sub="LIVE ROSTER" accent="var(--gold-2)">
                  <div className="tape-scroll" style={{ maxHeight: 220 }}>
                    <table className="tape" style={{ minWidth: 640 }}>
                      <thead>
                        <tr><th>Code</th><th>Agent</th><th>Type</th><th>State</th><th>Model</th><th>Runs</th><th>Open</th></tr>
                      </thead>
                      <tbody>
                        {ops.agents.map((a) => (
                          <tr key={a.id} onClick={() => setSelectedId(`agent:${a.id}`)}>
                            <td className="tp-code">{a.name.slice(0, 3).toUpperCase()}</td>
                            <td className="tp-name">{a.name}</td>
                            <td style={{ color: 'var(--muted)' }}>{a.agent_type}</td>
                            <td><span className="pill" style={{ '--pc': a.status === 'running' ? '#ffd700' : a.status === 'error' ? '#ff2a85' : '#8a7448' } as React.CSSProperties}>{a.status}</span></td>
                            <td className="tp-num">{String(a.config?.model ?? '—')}</td>
                            <td className="tp-num">{a.total_runs ?? 0}</td>
                            <td><button className="btn btn-ghost btn-sm" onClick={(e) => { e.stopPropagation(); navigate('/agents'); }}>Studio<ArrowUpRight size={10} /></button></td>
                          </tr>
                        ))}
                        {!ops.agents.length && (
                          <tr><td colSpan={7} style={{ color: 'var(--muted)' }}>No managed agents yet. Create one in the panel on the right.</td></tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </Panel>
              </div>

              <aside className="rail rail-r">
                <Panel
                  ix="07"
                  title={selectedAgent ? 'Agent config' : 'Node config'}
                  sub="LIVE"
                  accent={selected.color}
                  right={<span className="p-sub"><Check size={10} style={{ verticalAlign: '-1px', marginRight: 3 }} />LINKED</span>}
                >
                  {selectedAgent ? (
                    <div className="cfg" style={{ '--nc': selected.color } as React.CSSProperties}>
                      <div className="cfg-head">
                        <span className="cfg-code">{selected.code}</span>
                        <span className="cfg-name">{selectedAgent.name}</span>
                        <span className="cfg-state">{selectedAgent.status}</span>
                      </div>
                      <div className="field">
                        <label htmlFor="deck-agent-name">Name</label>
                        <input
                          id="deck-agent-name"
                          type="text"
                          value={agentDraft}
                          onChange={(e) => setAgentDraft(e.target.value)}
                          onBlur={saveAgentName}
                          onKeyDown={(e) => { if (e.key === 'Enter') { e.currentTarget.blur(); } }}
                        />
                      </div>
                      <div className="statgrid">
                        <div className="stat"><div className="stat-l">Type</div><div className="stat-v" style={{ fontSize: 10 }}>{selectedAgent.agent_type}</div></div>
                        <div className="stat"><div className="stat-l">Runs</div><div className="stat-v">{selectedAgent.total_runs ?? 0}</div></div>
                        <div className="stat"><div className="stat-l">Model</div><div className="stat-v" style={{ fontSize: 9 }}>{String(selectedAgent.config?.model ?? '—')}</div></div>
                        <div className="stat"><div className="stat-l">Cost</div><div className="stat-v">${(selectedAgent.total_cost ?? 0).toFixed(2)}</div></div>
                      </div>
                      <div className="cfg-actions" style={{ marginTop: 2 }}>
                        <button className="btn btn-gold btn-sm" disabled={busy === 'run'} onClick={() => void run('run', () => runManagedAgent(selectedAgent.id), 'Agent run started.')}>
                          {busy === 'run' ? <Loader2 size={11} /> : <Play size={11} />}Run
                        </button>
                        {selectedAgent.status === 'paused' ? (
                          <button className="btn btn-ghost btn-sm" onClick={() => void run('resume', () => resumeManagedAgent(selectedAgent.id), 'Agent resumed.')}><Play size={11} />Resume</button>
                        ) : (
                          <button className="btn btn-ghost btn-sm" onClick={() => void run('pause', () => pauseManagedAgent(selectedAgent.id), 'Agent paused.')}><Pause size={11} />Pause</button>
                        )}
                        <button className="btn btn-ghost btn-sm" onClick={removeAgent}><Trash2 size={11} />Delete</button>
                      </div>
                      <div className="cfg-actions">
                        <button className="btn btn-ghost btn-sm" onClick={() => navigate('/agents')}><Bot size={11} />Open studio</button>
                        <button className="btn btn-ghost btn-sm" onClick={() => navigate('/chat')}><Square size={11} />Chat</button>
                      </div>
                      <div className="cfg-hex">id · {selectedAgent.id.slice(0, 12)} · {selectedAgent.status} · linked to /v1/managed-agents</div>
                    </div>
                  ) : (
                    <div className="cfg" style={{ '--nc': selected.color } as React.CSSProperties}>
                      <div className="cfg-head">
                        <span className="cfg-code">{selected.code}</span>
                        <span className="cfg-name">{selected.name}</span>
                        <span className="cfg-state">{selected.status}</span>
                      </div>
                      <p style={{ margin: 0, fontSize: 10.5, lineHeight: 1.5, color: 'var(--muted)' }}>{selected.desc}</p>
                      <div className="statgrid">
                        <div className="stat"><div className="stat-l">Layer</div><div className="stat-v">T{selected.tier}</div></div>
                        <div className="stat"><div className="stat-l">Role</div><div className="stat-v" style={{ fontSize: 9 }}>{selected.foot}</div></div>
                      </div>
                      <div className="cfg-actions">
                        <button className="btn btn-ghost btn-sm" onClick={() => setTabAndRoute('links')}><Link2 size={11} />Links</button>
                        <button className="btn btn-ghost btn-sm" onClick={() => navigate('/settings')}><Settings size={11} />Settings</button>
                      </div>
                    </div>
                  )}

                  <div style={{ marginTop: 10, paddingTop: 9, borderTop: '1px dashed rgba(51,36,15,.8)' }}>
                    <div className="field">
                      <label>Node colour</label>
                      <div className="swatches">
                        {PALETTE.map((c) => (
                          <button
                            key={c}
                            className={`sw ${selected.color.toLowerCase() === c ? 'is-on' : ''}`}
                            style={{ background: c }}
                            aria-label={`Colour ${c}`}
                            onClick={() => patchNodeLayout(selected.id, { color: c })}
                          />
                        ))}
                      </div>
                    </div>
                    <div className="field" style={{ marginTop: 6 }}>
                      <label>Node size · {selected.size.toFixed(2)}×</label>
                      <input
                        type="range"
                        min={0.75}
                        max={1.4}
                        step={0.01}
                        value={selected.size}
                        onChange={(e) => patchNodeLayout(selected.id, { size: Number(e.target.value) })}
                      />
                    </div>
                    <div className="hint">Drag nodes with Edit layout on. Positions and styles are saved in this browser.</div>
                  </div>
                </Panel>

                <Panel ix="08" title="Create agent" sub="AI FABRIC" accent="var(--cyan)" right={<Bot size={11} style={{ color: 'var(--muted-2)' }} />}>
                  <div className="cfg">
                    <div className="field">
                      <label htmlFor="new-agent-name">Name</label>
                      <input id="new-agent-name" type="text" placeholder="Research scout" value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} />
                    </div>
                    <div className="field">
                      <label htmlFor="new-agent-template">Template</label>
                      <select id="new-agent-template" value={form.template} onChange={(e) => setForm((f) => ({ ...f, template: e.target.value }))}>
                        <option value="">Blank managed agent</option>
                        {ops.templates.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                      </select>
                    </div>
                    <div className="field">
                      <label htmlFor="new-agent-type">Agent type</label>
                      <input id="new-agent-type" type="text" placeholder="managed / deep_research / monitor" value={form.type} onChange={(e) => setForm((f) => ({ ...f, type: e.target.value }))} />
                    </div>
                    <div className="field">
                      <label htmlFor="new-agent-model">Model</label>
                      <select id="new-agent-model" value={form.model} onChange={(e) => setForm((f) => ({ ...f, model: e.target.value }))}>
                        <option value="">Server default</option>
                        {ops.models.map((m) => <option key={m.id} value={m.id}>{m.id}</option>)}
                      </select>
                    </div>
                    <button className="btn btn-gold btn-sm" disabled={!ops.health || busy === 'create'} onClick={() => void createAgent()}>
                      {busy === 'create' ? <Loader2 size={11} /> : <Plus size={11} />}Create + link
                    </button>
                    <div className="hint">{ops.health ? 'Writes to POST /v1/managed-agents.' : 'Backend unreachable — check Settings.'}</div>
                  </div>
                </Panel>

                <Panel ix="09" title="Surfaces" sub="NO DEAD LINKS" accent="var(--violet)" right={<Link2 size={11} style={{ color: 'var(--muted-2)' }} />}>
                  <div className="tiers">
                    {[
                      ['Command deck', '/command-deck'],
                      ['AI fabric', '/ai-fabric'],
                      ['Link matrix', '/link-matrix'],
                      ['Agent studio', '/agents'],
                      ['Data sources', '/data-sources'],
                      ['Settings', '/settings'],
                    ].map(([label, path]) => (
                      <button key={path} className="tier-row" onClick={() => navigate(path)}>
                        <span className="tier-lab">{label}</span>
                        <span className="tier-track"><span className="tier-fill" style={{ width: '100%' }} /></span>
                        <ChevronRight size={11} style={{ color: 'var(--muted)' }} />
                      </button>
                    ))}
                  </div>
                </Panel>
              </aside>
            </div>
          )}

          {/* ------------------------------------------------------------- fabric */}
          {tab === 'fabric' && (
            <div className="fabric">
              <Panel ix="10" title="Models" sub="SERVED BY THE ENGINE" accent="var(--cyan)" right={<span className="p-sub">{ops.models.length} MODELS</span>}>
                <div className="list">
                  {ops.models.map((m) => (
                    <div className="list-row" key={m.id}>
                      <span className="list-code">{m.owned_by.slice(0, 3).toUpperCase()}</span>
                      <span className="list-main"><b>{m.id}</b><em>owner · {m.owned_by}</em></span>
                      <span className="pill" style={{ '--pc': '#00e5ff' } as React.CSSProperties}>READY</span>
                    </div>
                  ))}
                  {!ops.models.length && <div className="empty">No models reported. Connect a provider in Settings.</div>}
                </div>
                <div className="inline-form">
                  <input placeholder="model to pull (e.g. llama3.2)" value={pullName} onChange={(e) => setPullName(e.target.value)} />
                  <button className="btn btn-ghost btn-sm" disabled={!pullName.trim() || !ops.health} onClick={() => void run('pull', () => pullModel(pullName.trim()), `Pull requested for ${pullName.trim()}.`).then(() => setPullName(''))}>
                    <Download size={11} />Pull
                  </button>
                  <button className="btn btn-ghost btn-sm" onClick={() => navigate('/settings')}><Settings size={11} />Providers</button>
                </div>
              </Panel>

              <Panel ix="11" title="Templates" sub="AGENT BLUEPRINTS" accent="var(--gold)" right={<span className="p-sub">{ops.templates.length} AVAILABLE</span>}>
                <div className="list">
                  {ops.templates.map((t) => (
                    <div className="list-row" key={t.id}>
                      <span className="list-code">{t.agent_type.slice(0, 3).toUpperCase()}</span>
                      <span className="list-main"><b>{t.name}</b><em>{t.description || t.agent_type}</em></span>
                      <button className="btn btn-gold btn-sm" disabled={busy === `spawn-${t.id}` || !ops.health} onClick={() => void spawnTemplate(t.id, `${t.name} ${ops.agents.length + 1}`, t.agent_type)}>
                        {busy === `spawn-${t.id}` ? <Loader2 size={11} /> : <Plus size={11} />}Spawn
                      </button>
                    </div>
                  ))}
                  {!ops.templates.length && <div className="empty">No templates returned by /v1/templates.</div>}
                </div>
                <div className="hint">Spawned agents appear immediately on the org grid and in the agent studio.</div>
              </Panel>

              <Panel ix="12" title="Sources" sub="CONNECTORS" accent="var(--orange)" right={<span className="p-sub">{ops.connectors.filter((c) => c.connected).length} CONNECTED</span>}>
                <div className="list">
                  {ops.connectors.map((c) => (
                    <div className="list-row" key={c.connector_id}>
                      <span className="list-code">{c.connector_id.slice(0, 3).toUpperCase()}</span>
                      <span className="list-main"><b>{c.display_name}</b><em>{c.auth_type} · {c.connected ? `${c.chunks ?? 0} chunks` : 'not connected'}</em></span>
                      <button className="btn btn-ghost btn-sm" onClick={() => navigate('/data-sources')}>
                        {c.connected ? 'Manage' : 'Connect'}<ArrowUpRight size={10} />
                      </button>
                    </div>
                  ))}
                  {!ops.connectors.length && <div className="empty">No connectors registered.</div>}
                </div>
              </Panel>

              <Panel ix="13" title="Tools" sub="CALLABLE" accent="var(--violet)" right={<span className="p-sub">{ops.tools.length}</span>}>
                <div className="chips">
                  {ops.tools.slice(0, 40).map((t) => (
                    <span className="chip" key={(t as { name?: string }).name ?? String(t)}>
                      {(t as { name?: string }).name ?? String(t)}
                    </span>
                  ))}
                  {!ops.tools.length && <div className="empty">No tools exposed by /v1/tools.</div>}
                </div>
                <div className="hint">Any agent created above can call these tools through the managed-agent runtime.</div>
              </Panel>

              <div className="span2">
                <Panel ix="14" title="Fleet" sub="RECENT AGENTS" accent="var(--gold-2)" right={<button className="btn btn-ghost btn-sm" onClick={() => navigate('/agents')}>Studio<ArrowUpRight size={10} /></button>}>
                  <div className="list">
                    {ops.agents.slice(0, 6).map((a) => (
                      <div className="list-row" key={a.id}>
                        <span className="list-code">{a.name.slice(0, 3).toUpperCase()}</span>
                        <span className="list-main"><b>{a.name}</b><em>{a.agent_type} · {a.current_activity || a.status}</em></span>
                        <span className="pill" style={{ '--pc': a.status === 'running' ? '#ffd700' : a.status === 'error' ? '#ff2a85' : '#8a7448' } as React.CSSProperties}>{a.status}</span>
                        <button className="btn btn-ghost btn-sm" disabled={busy === `run-${a.id}`} onClick={() => void run(`run-${a.id}`, () => runManagedAgent(a.id), `${a.name} dispatched.`)}>
                          {busy === `run-${a.id}` ? <Loader2 size={10} /> : <Play size={10} />}Run
                        </button>
                      </div>
                    ))}
                    {!ops.agents.length && <div className="empty">No agents yet — spawn one from a template above.</div>}
                  </div>
                </Panel>
              </div>
            </div>
          )}

          {/* -------------------------------------------------------------- links */}
          {tab === 'links' && (
            <div className="links">
              <Panel ix="14" title="Link matrix" sub="EVERY SURFACE + ENDPOINT" accent="var(--gold)" right={<span className="p-sub">{linkRows.length} LINKS</span>}>
                <div className="link-table">
                  <div className="link-head"><span>Surface</span><span>Type</span><span>Target</span><span>State</span><span /></div>
                  {linkRows.map((row) => (
                    <div className="link-row" key={row.path + row.label}>
                      <span className="link-name">{row.label}</span>
                      <span className="link-type">{row.kind}</span>
                      <span className="link-path">{row.path}</span>
                      <span className={`link-state ${row.status === 'down' ? 'is-down' : ''}`}>{row.status}</span>
                      {row.kind === 'route' ? (
                        <button className="btn btn-ghost btn-sm" onClick={() => navigate(row.path)}>
                          Open<ChevronRight size={10} />
                        </button>
                      ) : (
                        <a className="btn btn-ghost btn-sm" href={row.path} target="_blank" rel="noreferrer">
                          GET<ExternalLink size={10} />
                        </a>
                      )}
                    </div>
                  ))}
                </div>
                <div className="hint" style={{ marginTop: 8 }}>
                  Route rows navigate inside the app; API rows open the live endpoint on this server. Nothing here points at a placeholder.
                </div>
              </Panel>

              <Panel ix="15" title="Connection map" sub="SYSTEM" accent="var(--cyan)">
                <div className="map">
                  {[
                    { label: 'UI', detail: 'React · command deck surfaces', state: 'linked' },
                    { label: 'API', detail: 'FastAPI · /v1 + /api', state: ops.health ? 'linked' : 'down' },
                    { label: 'Agents', detail: 'managed agent runtime', state: `${ops.agents.length} live` },
                    { label: 'Models', detail: ops.info?.engine ?? 'engine', state: `${ops.models.length} served` },
                    { label: 'Tools', detail: 'capability registry', state: `${ops.tools.length} callable` },
                    { label: 'Sources', detail: 'connectors + channels', state: `${ops.connectors.length} registered` },
                  ].map((n) => (
                    <div className="map-node" key={n.label}>
                      <span className="map-dot" data-state={n.state === 'down' ? 'down' : 'ok'} />
                      <b>{n.label}</b>
                      <em>{n.detail}</em>
                      <span className="map-state">{n.state}</span>
                    </div>
                  ))}
                </div>
                <div className="hint" style={{ marginTop: 8 }}>
                  Every arrow is a real request path: the deck reads <b>/health</b>, <b>/v1/info</b>, <b>/v1/managed-agents</b>,
                  <b> /v1/templates</b>, <b>/v1/models</b>, <b>/v1/tools</b> and <b>/v1/connectors</b>.
                </div>
              </Panel>
            </div>
          )}

          <footer className="statusbar">
            <div className="sb-in">
              <div className="sb-l">
                <Activity size={12} style={{ color: 'var(--gold)' }} />
                <span className="lbl" style={{ color: 'var(--gold)' }}>Runtime</span>
                <span className="sb-log"><b>›</b> {notice}</span>
              </div>
              <div className="sb-r">
                <span className="sb-item"><Users size={11} />Agents <b>{ops.agents.length}</b></span>
                <span className="sb-item"><Boxes size={11} />Models <b>{ops.models.length}</b></span>
                <span className="sb-item"><Workflow size={11} />Tools <b>{ops.tools.length}</b></span>
                <span className="sb-item"><Database size={11} />Sources <b>{ops.connectors.length}</b></span>
                <button className={`btn btn-sm ${pulse ? 'btn-gold' : 'btn-ghost'}`} onClick={() => { setPulse((v) => !v); setNotice(pulse ? 'Pulse stopped.' : 'Pulse fired across the graph.'); }}>
                  {pulse ? <Square size={10} /> : <Zap size={10} />}{pulse ? 'Stop' : 'Pulse'}
                </button>
              </div>
            </div>
          </footer>
        </div>
      </div>
    </DeckShadow>
  );
}

export default CommandDeckPage;
