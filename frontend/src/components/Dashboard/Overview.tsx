import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { Area, AreaChart, ResponsiveContainer, YAxis } from 'recharts';
import { ArrowUpRight, Check, Cog, Mic, Settings2, Square, X } from 'lucide-react';
import {
  checkHealth,
  fetchAgentTasks,
  fetchManagedAgents,
  fetchTelemetry,
  type AgentTask,
  type ManagedAgent,
} from '../../lib/api';
import {
  fetchActivity,
  fetchLayout,
  fetchSystemSnapshot,
  missingTools,
  setTaskStatus,
  type ActivitySnapshot,
  type ActivityTask,
  type LayoutAction,
  type LayoutItem,
  type LayoutResponse,
  type SystemSnapshot,
  LAYOUT_CHANGED_EVENT,
} from '../../lib/dashboard';
import { useSpeech } from '../../hooks/useSpeech';
import { useAppStore } from '../../lib/store';
import { CustomizeDialog } from './overview/CustomizeDialog';
import {
  BAR_GRADIENTS,
  Empty,
  LEVEL_COLOR,
  Orb,
  SectionLabel,
  Stat,
  fmtDuration,
  fmtRate,
  fmtTime,
  iconFor,
} from './overview/parts';

// ── data ────────────────────────────────────────────────────────────────

interface TelemetryStats {
  total_requests?: number;
  total_latency?: number;
}

/** Poll ``load`` every ``ms`` while mounted; errors keep the last value. */
function usePoll<T>(load: () => Promise<T>, ms: number): [T | null, () => void] {
  const [value, setValue] = useState<T | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    const run = () =>
      load()
        .then((v) => alive && setValue(v))
        .catch(() => {});
    run();
    const id = setInterval(run, ms);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [load, ms, tick]);
  return [value, useCallback(() => setTick((t) => t + 1), [])];
}

const avgLatencyMs = (s: TelemetryStats | null): number | null =>
  s && s.total_requests && s.total_latency ? (s.total_latency / s.total_requests) * 1000 : null;

/** Read a 0–100 progress value from a managed agent task's progress record. */
function agentTaskPercent(task: AgentTask | undefined): number | null {
  if (!task?.progress) return null;
  for (const key of ['percent', 'pct', 'progress']) {
    const v = task.progress[key];
    if (typeof v === 'number' && Number.isFinite(v)) return Math.max(0, Math.min(100, v <= 1 ? v * 100 : v));
  }
  return null;
}

/** One shape for the In-progress panel and the Recent tasks list. */
interface ShownTask {
  key: string;
  title: string;
  subtitle: string;
  status: string;
  progress: number | null;
  step: string;
  log: { ts: number; message: string; level: string }[];
  updatedAt: number;
  activityId?: string;
}

const fromActivity = (t: ActivityTask): ShownTask => ({
  key: `a-${t.id}`,
  title: t.title,
  subtitle: [t.source, t.subtitle].filter(Boolean).join(' / '),
  status: t.status,
  progress: t.progress,
  step: t.step,
  log: t.log.map((e) => ({ ts: e.ts, message: e.message, level: e.level })),
  updatedAt: t.updated_at,
  activityId: t.id,
});

const fromAgentTask = (t: AgentTask, agent?: ManagedAgent): ShownTask => ({
  key: `m-${t.id}`,
  title: t.description,
  subtitle: [agent?.name ?? 'Agent', agent?.agent_type].filter(Boolean).join(' / '),
  status: t.status,
  progress: t.status === 'completed' ? 100 : agentTaskPercent(t),
  step: '',
  log: [],
  updatedAt: t.created_at,
});

// Jarvis counts as active this long after his last journal entry.
const ACTIVE_WINDOW_S = 90;

// ── actions ─────────────────────────────────────────────────────────────

function useRunAction(prefill: (text: string) => void) {
  const navigate = useNavigate();
  return useCallback(
    (action?: LayoutAction) => {
      if (!action) return;
      switch (action.type) {
        case 'navigate':
          navigate(action.target);
          break;
        case 'url':
          if (/^https?:\/\//.test(action.target)) window.open(action.target, '_blank', 'noopener,noreferrer');
          break;
        case 'run':
          navigate('/', { state: { command: action.target } });
          break;
        case 'prefill':
          prefill(action.target);
          break;
      }
    },
    [navigate, prefill],
  );
}

const actionHint = (a?: LayoutAction) =>
  !a ? '' : a.type === 'run' ? `Ask Jarvis: ${a.target}` : a.type === 'prefill' ? `Start a command: ${a.target}…` : a.target;

// ── page ────────────────────────────────────────────────────────────────

export function Overview() {
  const serverInfo = useAppStore((s) => s.serverInfo);
  const [layoutRes, reloadLayout] = usePoll(fetchLayout, 30000);
  const [layoutOverride, setLayoutOverride] = useState<LayoutResponse | null>(null);
  const current = layoutOverride ?? layoutRes;
  // Jarvis edited the layout (dashboard_customize): drop local copy, refetch.
  useEffect(() => {
    const onChange = () => {
      setLayoutOverride(null);
      reloadLayout();
    };
    window.addEventListener(LAYOUT_CHANGED_EVENT, onChange);
    return () => window.removeEventListener(LAYOUT_CHANGED_EVENT, onChange);
  }, [reloadLayout]);
  const layout = current?.layout;
  const enabled = current?.enabled_tools ?? [];
  const refreshMs = Math.max(1, Number(layout?.telemetry_refresh_seconds) || 5) * 1000;

  const [healthy] = usePoll(checkHealth, 15000);
  const [telemetry] = usePoll(useCallback(() => fetchTelemetry() as Promise<TelemetryStats>, []), 10000);
  const [system] = usePoll(fetchSystemSnapshot, refreshMs);
  const [activity, reloadActivity] = usePoll(fetchActivity, 3000);
  const [agentsRaw] = usePoll(fetchManagedAgents, 15000);
  const agents = useMemo(() => agentsRaw ?? [], [agentsRaw]);
  const [customizing, setCustomizing] = useState(false);

  // Command deck text lives here so quick-launch buttons can prefill it.
  const [command, setCommand] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);
  const prefill = useCallback((text: string) => {
    setCommand(text);
    inputRef.current?.focus();
    inputRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }, []);
  const runAction = useRunAction(prefill);

  // Latency history for the sparkline (real samples only).
  const [samples, setSamples] = useState<{ t: number; ms: number }[]>([]);
  useEffect(() => {
    const ms = avgLatencyMs(telemetry);
    if (ms !== null) setSamples((prev) => [...prev.slice(-39), { t: Date.now(), ms }]);
  }, [telemetry]);

  // Peak network rate this session scales the network bar.
  const netPeak = useRef(1);
  const netRate = (system?.net_rx_bps ?? 0) + (system?.net_tx_bps ?? 0);
  netPeak.current = Math.max(netPeak.current, netRate);

  // Managed agents' tasks, newest first.
  const agentKey = agents.map((a) => `${a.id}:${a.status}`).join(',');
  const [agentTasks, setAgentTasks] = useState<AgentTask[]>([]);
  useEffect(() => {
    let alive = true;
    const ids = agents.slice(0, 5).map((a) => a.id);
    Promise.all(ids.map((id) => fetchAgentTasks(id).catch(() => [] as AgentTask[]))).then((lists) => {
      if (alive) setAgentTasks(lists.flat().sort((a, b) => b.created_at - a.created_at));
    });
    return () => {
      alive = false;
    };
  }, [agentKey]);

  const agentById = useMemo(() => new Map(agents.map((a) => [a.id, a])), [agents]);
  const runningAgent = agents.find((a) => a.status === 'running');
  const activeAgentTask = agentTasks.find((t) => t.status === 'active' && (!runningAgent || t.agent_id === runningAgent.id));

  const inProgress: ShownTask[] = [
    ...(activity?.active_tasks ?? []).map(fromActivity),
    ...(activeAgentTask ? [fromAgentTask(activeAgentTask, agentById.get(activeAgentTask.agent_id))] : []),
  ];
  const recent: ShownTask[] = [
    ...(activity?.tasks ?? []).map(fromActivity),
    ...agentTasks.map((t) => fromAgentTask(t, agentById.get(t.agent_id))),
  ]
    .sort((a, b) => b.updatedAt - a.updatedAt)
    .slice(0, 4);

  const latency = avgLatencyMs(telemetry);
  const online = healthy !== false;
  const lastEvent = activity?.events[0];
  const jarvisBusy = inProgress.length > 0 || (lastEvent ? Date.now() / 1000 - lastEvent.ts < ACTIVE_WINDOW_S : false);

  const tools = layout?.connected_tools ?? [];
  const toolsDown = tools.filter((t) => missingTools(t, enabled).length > 0).length;

  return (
    <div>
      <div className="max-w-[1180px] mx-auto px-6 py-8 flex flex-col gap-5">
        {current?.error && (
          <div className="oj-panel px-5 py-3 text-sm" style={{ borderColor: 'var(--color-error)', color: 'var(--color-text)' }}>
            {current.error} — showing the default layout.{' '}
            <button className="underline cursor-pointer" style={{ color: 'var(--color-accent)' }} onClick={() => setCustomizing(true)}>
              Fix it
            </button>
          </div>
        )}

        <Hero
          online={online}
          healthy={healthy}
          latency={latency}
          system={system}
          engine={serverInfo?.engine}
          busy={jarvisBusy}
          eyebrow={layout?.hero?.eyebrow}
          tagline={layout?.hero?.tagline}
        />

        {/* Connected tools */}
        <section>
          <div className="flex items-center gap-4 mb-3">
            <span className="oj-label oj-label--accent text-[12px]">◆ Connected tools</span>
            <span className="flex-1" style={{ borderTop: '1px solid var(--color-border)' }} />
            <span className="oj-label flex items-center gap-2" style={{ color: toolsDown ? undefined : 'var(--color-success)' }}>
              <span className={`oj-dot ${toolsDown ? 'oj-dot--idle' : ''}`} />
              {layout ? (toolsDown ? `${toolsDown} need setup` : 'All systems online') : 'Loading'}
            </span>
            <button
              onClick={() => setCustomizing(true)}
              disabled={!current}
              className="flex items-center gap-1.5 oj-label cursor-pointer disabled:opacity-40"
              title="Edit buttons, tools and text on this page"
            >
              <Settings2 size={13} /> Customize
            </button>
          </div>
          {tools.length === 0 ? (
            <div className="oj-panel">
              <Empty>No tool cards. Add some under connected_tools with Customize.</Empty>
            </div>
          ) : (
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
              {tools.map((tool, i) => (
                <ToolCard key={`${tool.label}-${i}`} item={tool} missing={missingTools(tool, enabled)} onRun={runAction} />
              ))}
            </div>
          )}
        </section>

        <InProgress
          tasks={inProgress}
          onChanged={reloadActivity}
        />

        {/* Command deck + quick launch */}
        <section className="grid grid-cols-1 lg:grid-cols-[1.6fr_1fr] gap-5">
          <CommandDeck text={command} setText={setCommand} inputRef={inputRef} />
          <div className="oj-panel">
            <SectionLabel index="03">Quick launch</SectionLabel>
            {(layout?.quick_launch ?? []).length === 0 ? (
              <Empty>No quick-launch buttons. Add some with Customize.</Empty>
            ) : (
              <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-2 xl:grid-cols-4 gap-2 p-3">
                {(layout?.quick_launch ?? []).map((item, i) => (
                  <QuickButton key={`${item.label}-${i}`} item={item} missing={missingTools(item, enabled)} onRun={runAction} />
                ))}
              </div>
            )}
          </div>
        </section>

        {/* Telemetry + agent activity */}
        <section className="grid grid-cols-1 lg:grid-cols-[1.6fr_1fr] gap-5">
          <Telemetry
            online={online}
            latency={latency}
            samples={samples}
            system={system}
            netShare={netPeak.current > 1 ? (netRate / netPeak.current) * 100 : 0}
            engine={serverInfo?.engine}
            model={serverInfo?.model}
          />
          <AgentActivity activity={activity} busy={jarvisBusy} agents={agents} />
        </section>

        {/* Selected environment strip */}
        <section className="oj-panel grid grid-cols-1 md:grid-cols-[1.3fr_repeat(3,1fr)]">
          <div className="px-5 py-4">
            <div className="oj-label oj-label--accent">04 / Selected environment</div>
            <div className="text-2xl font-semibold mt-1" style={{ color: 'var(--color-text)' }}>
              Overview
            </div>
            <p className="text-xs mt-1" style={{ color: 'var(--color-text-secondary)' }}>
              Live view of what Jarvis is doing across chat, voice and Discord, and of this computer.
            </p>
          </div>
          {(layout?.environments ?? []).slice(0, 3).map((env, i) => (
            <button
              key={`${env.label}-${i}`}
              onClick={() => runAction(env.action)}
              title={actionHint(env.action)}
              className="text-left px-5 py-4 cursor-pointer transition-colors hover:bg-white/[0.03]"
              style={{ borderLeft: '1px solid var(--color-border)' }}
            >
              <div className="oj-label oj-label--accent">{String(i + 1).padStart(2, '0')}</div>
              <div className="text-sm font-medium mt-1" style={{ color: 'var(--color-text)' }}>
                {env.label}
              </div>
              <p className="text-[11px] mt-1" style={{ color: 'var(--color-text-tertiary)' }}>
                {env.subtitle}
              </p>
            </button>
          ))}
        </section>

        {/* Event stream + recent tasks */}
        <section className="grid grid-cols-1 lg:grid-cols-[1.6fr_1fr] gap-5">
          <div className="oj-panel">
            <SectionLabel right={<span className="oj-label">Local / most recent first</span>}>Event stream</SectionLabel>
            {!activity || activity.events.length === 0 ? (
              <Empty>No events yet. Tool calls and answers from chat, voice and Discord appear here.</Empty>
            ) : (
              <ul className="py-2 max-h-[260px] overflow-y-auto">
                {activity.events.slice(0, 14).map((e) => (
                  <li key={e.id} className="flex items-center gap-4 px-5 py-1.5 text-sm">
                    <span className="oj-label tabular-nums shrink-0">{fmtTime(e.ts)}</span>
                    <span style={{ color: LEVEL_COLOR[e.level] ?? 'var(--color-accent)' }}>◆</span>
                    <span className="truncate flex-1" style={{ color: 'var(--color-text-secondary)' }} title={e.message}>
                      {e.message}
                    </span>
                    <span className="oj-label shrink-0">{e.source}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="oj-panel">
            <SectionLabel right={<span className="oj-label">{recent.length ? 'Latest 4' : ''}</span>}>Recent tasks</SectionLabel>
            {recent.length === 0 ? (
              <Empty>No tasks yet. Ask Jarvis for a multi-step job and he tracks it here.</Empty>
            ) : (
              <ul className="px-5 py-2">
                {recent.map((t) => {
                  const color =
                    t.status === 'completed'
                      ? 'var(--color-success)'
                      : t.status === 'failed'
                        ? 'var(--color-error)'
                        : t.status === 'cancelled'
                          ? 'var(--color-text-tertiary)'
                          : 'var(--color-accent)';
                  return (
                    <li key={t.key} className="py-2.5">
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-sm truncate" style={{ color: 'var(--color-text)' }} title={t.title}>
                          {t.title}
                        </span>
                        <span className="oj-label shrink-0" style={{ color }}>
                          {t.status === 'active' ? 'in progress' : t.status}
                        </span>
                      </div>
                      <div className="flex items-center justify-between oj-label mt-0.5" style={{ fontSize: 9 }}>
                        <span className="truncate">{t.subtitle}</span>
                        <span>{t.progress === null ? '' : `${Math.round(t.progress)}%`}</span>
                      </div>
                      <div className="oj-bar mt-1" style={{ height: 2 }}>
                        <span style={{ width: `${t.progress ?? 0}%`, background: color }} />
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </section>

        <footer className="flex flex-wrap items-center justify-between gap-3 pt-2 oj-label" style={{ borderTop: '1px solid var(--color-border)' }}>
          <span className="pt-3">
            {layout?.footer ?? 'OpenJarvis'} · {online ? 'system online' : 'system offline'}
          </span>
          <span className="pt-3 normal-case tracking-normal">
            Layout file: <code>{current?.path ?? '…'}</code>
          </span>
        </footer>
      </div>

      {customizing && current && (
        <CustomizeDialog
          current={current}
          onClose={() => setCustomizing(false)}
          onSaved={(res) => {
            setLayoutOverride(res);
            reloadLayout();
          }}
        />
      )}
    </div>
  );
}

// ── sections ────────────────────────────────────────────────────────────

function Hero(props: {
  online: boolean;
  healthy: boolean | null;
  latency: number | null;
  system: SystemSnapshot | null;
  engine?: string;
  busy: boolean;
  eyebrow?: string;
  tagline?: string;
}) {
  const { online, healthy, latency, system, engine, busy } = props;
  return (
    <section className="grid grid-cols-1 lg:grid-cols-[1fr_auto] items-center gap-6">
      <div>
        <div className="oj-label mb-4">
          01 <span className="mx-2 inline-block w-8 align-middle" style={{ borderTop: '1px solid var(--color-accent)' }} />
          <span className="oj-label--accent">{props.eyebrow || 'Cognitive command interface'}</span>
        </div>
        <h1 className="oj-display text-[88px] md:text-[104px]" style={{ color: 'var(--color-text)' }}>
          OPEN
          <br />
          <span className="oj-outline">JARVIS</span>
        </h1>
        <div className="mt-5 flex items-center gap-3 font-semibold tracking-[0.3em] text-sm" style={{ color: 'var(--color-text)' }}>
          <span style={{ color: 'var(--color-accent)' }}>◆</span>
          {online ? 'SYSTEM ONLINE' : 'SYSTEM OFFLINE'}
        </div>
        <p className="mt-3 max-w-md text-sm leading-relaxed" style={{ color: 'var(--color-text-secondary)' }}>
          {online ? props.tagline : 'The backend is not reachable — start it with jarvis serve.'}
        </p>
        <div className="mt-7 flex flex-wrap gap-y-4">
          <Stat label="Core link" value={healthy === null ? '…' : online ? 'STABLE' : 'DOWN'} tone={online ? 'ok' : 'bad'} />
          <Stat label="Cognitive load" value={system?.cpu_percent === undefined ? '—' : `${system.cpu_percent.toFixed(1)}%`} />
          <Stat label="Latency" value={latency === null ? '—' : `${Math.round(latency)} ms`} />
          <Stat label="Local node" value={`${engine ?? '—'} / ${busy ? 'ACTIVE' : 'IDLE'}`} />
        </div>
      </div>
      <div className="relative flex flex-col items-end gap-2">
        <span className="oj-label">Core link / {online ? '100%' : '0%'}</span>
        <Orb active={busy} />
        <span className="oj-label absolute left-0 top-1/2" style={{ color: '#22d3ee' }}>
          Signal {busy ? 'locked' : 'idle'}
          <br />
          Node 01
        </span>
        <span className="oj-label">
          OJ / {system?.server_uptime_seconds === undefined ? '--:--:--' : fmtDuration(system.server_uptime_seconds)} — local
        </span>
      </div>
    </section>
  );
}

function ToolCard({ item, missing, onRun }: { item: LayoutItem; missing: string[]; onRun: (a?: LayoutAction) => void }) {
  const Icon = iconFor(item.icon);
  const ok = missing.length === 0;
  return (
    <button
      onClick={() => onRun(item.action)}
      className="oj-panel flex items-center gap-3 px-4 py-3.5 text-left cursor-pointer transition-colors hover:border-[rgba(255,122,26,0.45)]"
      title={ok ? actionHint(item.action) : `Not enabled in config.toml: ${missing.join(', ')}`}
    >
      <Icon size={28} strokeWidth={1.5} style={{ color: 'var(--color-text)' }} />
      <span className="min-w-0 flex-1">
        <span className="block text-sm font-medium truncate" style={{ color: 'var(--color-text)' }}>
          {item.label}
        </span>
        <span className="block text-[11px] truncate" style={{ color: 'var(--color-text-tertiary)' }}>
          {item.subtitle}
        </span>
      </span>
      <span className={`oj-dot self-start mt-1 ${ok ? '' : 'oj-dot--idle'}`} />
    </button>
  );
}

function QuickButton({ item, missing, onRun }: { item: LayoutItem; missing: string[]; onRun: (a?: LayoutAction) => void }) {
  const Icon = iconFor(item.icon);
  return (
    <button
      onClick={() => onRun(item.action)}
      title={missing.length ? `Not enabled in config.toml: ${missing.join(', ')}` : actionHint(item.action)}
      className="oj-panel relative flex flex-col items-center gap-1.5 px-2 py-3 text-center cursor-pointer transition-colors hover:border-[rgba(255,122,26,0.45)]"
    >
      <span className={`oj-dot absolute top-2 right-2 ${missing.length ? 'oj-dot--idle' : ''}`} style={{ width: 5, height: 5 }} />
      <Icon size={20} strokeWidth={1.6} style={{ color: 'var(--color-accent)' }} />
      <span className="text-[13px] font-medium truncate max-w-full" style={{ color: 'var(--color-text)' }}>
        {item.label}
      </span>
      <span className="text-[10px] truncate max-w-full" style={{ color: 'var(--color-text-tertiary)' }}>
        {item.subtitle}
      </span>
    </button>
  );
}

function InProgress({ tasks, onChanged }: { tasks: ShownTask[]; onChanged: () => void }) {
  const [index, setIndex] = useState(0);
  const task = tasks[Math.min(index, tasks.length - 1)];
  const [busy, setBusy] = useState(false);

  const finish = async (status: 'completed' | 'cancelled') => {
    if (!task?.activityId) return;
    setBusy(true);
    try {
      await setTaskStatus(task.activityId, status);
      onChanged();
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className={`oj-panel ${task ? 'oj-panel--hot' : ''}`}>
      <div className="flex items-center justify-between px-6 pt-4">
        <span className="oj-label oj-label--accent text-[12px]">◌ In progress</span>
        <span className="flex items-center gap-3">
          {tasks.length > 1 &&
            tasks.map((t, i) => (
              <button
                key={t.key}
                onClick={() => setIndex(i)}
                className="oj-label cursor-pointer"
                style={{ color: i === index ? 'var(--color-accent)' : undefined }}
                title={t.title}
              >
                {String(i + 1).padStart(2, '0')}
              </button>
            ))}
          <span className="oj-label flex items-center gap-2" style={{ color: task ? 'var(--color-accent)' : undefined }}>
            {task && <span className="oj-dot" style={{ background: 'var(--color-accent)', boxShadow: '0 0 8px var(--color-accent)' }} />}
            {task ? `${tasks.length} task${tasks.length > 1 ? 's' : ''} running` : 'Idle'}
          </span>
        </span>
      </div>
      {task ? (
        <div className="grid grid-cols-1 md:grid-cols-[150px_1fr_1fr] gap-6 px-6 py-5 items-center">
          <div className="relative mx-auto w-[110px] h-[110px] flex items-center justify-center">
            <span className="absolute inset-0 rounded-full" style={{ border: '1px dashed rgba(255,122,26,0.45)', animation: 'oj-spin 20s linear infinite' }} />
            <span className="absolute inset-3 rounded-full" style={{ border: '1px solid rgba(255,122,26,0.25)' }} />
            <Cog size={50} style={{ color: 'var(--color-accent)', animation: 'oj-spin 6s linear infinite' }} />
          </div>
          <div>
            <h2 className="text-lg font-semibold" style={{ color: 'var(--color-text)' }}>
              {task.title}
            </h2>
            <div className="oj-label oj-label--accent mt-1">{task.subtitle}</div>
            <div className="text-sm mt-4 mb-1.5" style={{ color: 'var(--color-text-secondary)' }}>
              Task progress
            </div>
            <div className="flex items-center gap-4">
              <div className="oj-bar flex-1" style={{ height: 7 }}>
                <span style={{ width: task.progress === null ? '30%' : `${task.progress}%`, opacity: task.progress === null ? 0.5 : 1 }} />
              </div>
              <span className="text-2xl font-semibold tabular-nums" style={{ color: 'var(--color-text)' }}>
                {task.progress === null ? '—' : `${Math.round(task.progress)}%`}
              </span>
            </div>
            {task.step && (
              <>
                <div className="text-sm mt-4" style={{ color: 'var(--color-text-secondary)' }}>
                  Current step
                </div>
                <div className="text-sm mt-1 flex gap-2" style={{ color: 'var(--color-text)' }}>
                  <span style={{ color: 'var(--color-accent)' }}>▶</span>
                  {task.step}
                </div>
              </>
            )}
          </div>
          <div className="md:pl-6 self-stretch flex flex-col" style={{ borderLeft: '1px solid var(--color-border)' }}>
            <div className="text-sm font-medium mb-2" style={{ color: 'var(--color-text)' }}>
              Execution log
            </div>
            {task.log.length === 0 ? (
              <p className="text-sm" style={{ color: 'var(--color-text-tertiary)' }}>
                Waiting for updates…
              </p>
            ) : (
              <ul className="flex flex-col gap-1.5">
                {task.log.slice(0, 4).map((e, i) => (
                  <li key={`${e.ts}-${i}`} className="text-sm flex gap-2" style={{ color: 'var(--color-text-secondary)' }}>
                    <span style={{ color: LEVEL_COLOR[e.level] ?? 'var(--color-accent)' }}>◆</span>
                    <span className="truncate" title={e.message}>
                      {e.message}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {task.activityId && (
              <div className="flex gap-2 mt-auto pt-3">
                <button
                  onClick={() => finish('completed')}
                  disabled={busy}
                  className="flex items-center gap-1 px-2.5 py-1 text-[11px] rounded-sm cursor-pointer disabled:opacity-50"
                  style={{ border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
                  title="Mark this task done"
                >
                  <Check size={12} /> Done
                </button>
                <button
                  onClick={() => finish('cancelled')}
                  disabled={busy}
                  className="flex items-center gap-1 px-2.5 py-1 text-[11px] rounded-sm cursor-pointer disabled:opacity-50"
                  style={{ border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
                  title="Remove this task from the panel"
                >
                  <X size={12} /> Dismiss
                </button>
              </div>
            )}
          </div>
        </div>
      ) : (
        <Empty>Nothing running. When Jarvis works on a multi-step job he shows it here; try a quick-launch button.</Empty>
      )}
    </section>
  );
}

function Telemetry(props: {
  online: boolean;
  latency: number | null;
  samples: { t: number; ms: number }[];
  system: SystemSnapshot | null;
  netShare: number;
  engine?: string;
  model?: string;
}) {
  const { online, latency, samples, system } = props;
  const rows: { label: string; pct: number | null | undefined; value?: string }[] = [
    { label: 'CPU / load', pct: system?.cpu_percent },
    { label: 'Memory', pct: system?.memory_percent },
    { label: 'Disk', pct: system?.disk_percent },
    { label: 'Swap', pct: system?.swap_percent },
    {
      label: 'Network',
      pct: system?.available ? props.netShare : undefined,
      value: system?.available ? fmtRate((system.net_rx_bps ?? 0) + (system.net_tx_bps ?? 0)) : undefined,
    },
  ];
  return (
    <div className="oj-panel flex flex-col">
      <SectionLabel
        right={
          <span className="oj-label flex items-center gap-2" style={{ color: online ? 'var(--color-success)' : 'var(--color-error)' }}>
            <span className={`oj-dot ${online ? '' : 'oj-dot--off'}`} />
            {online ? 'Local signal' : 'No signal'}
          </span>
        }
      >
        Live telemetry / 01
      </SectionLabel>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6 p-5 flex-1">
        <div>
          <div className="flex items-baseline gap-2">
            <span className="oj-display text-6xl" style={{ color: latency === null ? 'var(--color-text-tertiary)' : 'var(--color-text)' }}>
              {latency === null ? '--' : Math.round(latency)}
            </span>
            <span className="oj-label oj-label--accent">ms / response loop</span>
          </div>
          <div className="oj-label mt-2">Average model response this session</div>
          <div className="h-24 mt-3">
            {samples.length > 1 ? (
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={samples} margin={{ top: 4, right: 0, bottom: 0, left: 0 }}>
                  <defs>
                    <linearGradient id="oj-spark" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="#ff7a1a" stopOpacity={0.55} />
                      <stop offset="100%" stopColor="#ff7a1a" stopOpacity={0} />
                    </linearGradient>
                  </defs>
                  <YAxis hide domain={['dataMin', 'dataMax']} />
                  <Area type="monotone" dataKey="ms" stroke="#ff7a1a" strokeWidth={1.5} fill="url(#oj-spark)" isAnimationActive={false} />
                </AreaChart>
              </ResponsiveContainer>
            ) : (
              <p className="text-xs pt-8" style={{ color: 'var(--color-text-tertiary)' }}>
                Collecting samples…
              </p>
            )}
          </div>
        </div>
        <ul className="flex flex-col gap-4 justify-center">
          {rows.map((r, i) => (
            <li key={r.label} className="grid grid-cols-[84px_1fr_60px] items-center gap-3">
              <span className="oj-label">{r.label}</span>
              <span className="oj-bar">
                <span style={{ width: `${Math.min(100, r.pct ?? 0)}%`, background: BAR_GRADIENTS[i % BAR_GRADIENTS.length] }} />
              </span>
              <span className="text-xs tabular-nums text-right" style={{ color: 'var(--color-text)' }}>
                {r.value ?? (r.pct === null || r.pct === undefined ? '—' : `${Math.round(r.pct)}%`)}
              </span>
            </li>
          ))}
        </ul>
      </div>
      <div className="flex flex-wrap gap-x-6 gap-y-1 px-5 py-2.5 oj-label" style={{ borderTop: '1px solid var(--color-border)' }}>
        <span>
          Uptime <b style={{ color: 'var(--color-text)' }}>{system?.server_uptime_seconds === undefined ? '—' : fmtDuration(system.server_uptime_seconds)}</b>
        </span>
        <span>
          Node <b style={{ color: 'var(--color-text)' }}>local / {props.engine ?? '—'}</b>
        </span>
        <span className="truncate">
          Model <b style={{ color: 'var(--color-text)' }}>{props.model ?? '—'}</b>
        </span>
      </div>
    </div>
  );
}

function AgentActivity({ activity, busy, agents }: { activity: ActivitySnapshot | null; busy: boolean; agents: ManagedAgent[] }) {
  // Jarvis's surfaces, from the journal: when each was last heard from.
  const seen = new Map<string, number>();
  for (const e of activity?.events ?? []) if (!seen.has(e.source)) seen.set(e.source, e.ts);
  const now = Date.now() / 1000;
  type Tone = 'active' | 'standby' | 'error' | 'sync';
  const rows: { name: string; detail: string; status: string; tone: Tone }[] = [
    {
      name: 'Jarvis',
      detail: 'Core agent · chat, voice and Discord',
      status: busy ? 'active' : 'standby',
      tone: (busy ? 'active' : 'standby') as Tone,
    },
    ...[...seen.entries()].slice(0, 3).map(([source, ts]) => ({
      name: source.charAt(0).toUpperCase() + source.slice(1),
      detail: `Last activity ${fmtTime(ts)}`,
      status: now - ts < ACTIVE_WINDOW_S ? 'active' : 'standby',
      tone: (now - ts < ACTIVE_WINDOW_S ? 'active' : 'standby') as Tone,
    })),
    ...agents.slice(0, 4).map((a) => ({
      name: a.name,
      detail: a.agent_type,
      status: a.status.replace('_', ' '),
      tone: (a.status === 'running' ? 'sync' : a.status === 'error' ? 'error' : 'standby') as Tone,
    })),
  ].slice(0, 6);
  const color = { active: 'var(--color-success)', standby: 'var(--color-text-secondary)', error: 'var(--color-error)', sync: '#c084fc' };
  return (
    <div className="oj-panel">
      <SectionLabel index="04" right={<span className="oj-label">{rows.length} channels</span>}>
        Agent activity
      </SectionLabel>
      <ul>
        {rows.map((r, i) => (
          <li key={`${r.name}-${i}`} className="flex items-center gap-4 px-5 py-3" style={{ borderTop: i ? '1px solid var(--color-border)' : undefined }}>
            <span className="oj-label oj-label--accent">{String(i + 1).padStart(2, '0')}</span>
            <span className="flex-1 min-w-0">
              <span className="block text-sm truncate" style={{ color: 'var(--color-text)' }}>
                {r.name}
              </span>
              <span className="block text-[11px] truncate" style={{ color: 'var(--color-text-tertiary)' }}>
                {r.detail}
              </span>
            </span>
            <span className="oj-label flex items-center gap-1.5" style={{ color: color[r.tone] }}>
              <SignalBars on={r.tone !== 'standby'} />
              {r.status}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function SignalBars({ on }: { on: boolean }) {
  return (
    <span className="inline-flex items-end gap-[2px] h-2.5" aria-hidden="true">
      {[4, 7, 10].map((h, i) => (
        <span key={h} style={{ width: 2, height: h, background: 'currentColor', opacity: on || i === 0 ? 1 : 0.35 }} />
      ))}
    </span>
  );
}

function CommandDeck({
  text,
  setText,
  inputRef,
}: {
  text: string;
  setText: (t: string) => void;
  inputRef: React.RefObject<HTMLInputElement | null>;
}) {
  const navigate = useNavigate();
  const { available, isRecording, isTranscribing, startRecording, stopRecording, error } = useSpeech();

  const execute = (command = text) => {
    const trimmed = command.trim();
    if (!trimmed) return;
    navigate('/', { state: { command: trimmed } });
  };

  const toggleMic = async () => {
    if (isRecording) {
      try {
        const heard = await stopRecording();
        if (heard) execute(heard);
      } catch {
        // surfaced via `error`
      }
    } else {
      await startRecording();
    }
  };

  return (
    <div className="oj-panel">
      <SectionLabel index="02">Command deck</SectionLabel>
      <div className="p-4">
        <div className="flex items-center justify-between mb-2">
          <span className="oj-label oj-label--accent">OpenJarvis // terminal</span>
          <span className="oj-label">Input channel 01 · local</span>
        </div>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            execute();
          }}
          className="flex items-center gap-3 px-3 py-2.5"
          style={{ border: '1px solid var(--color-input-border)', background: 'var(--color-input-bg)', borderRadius: 4 }}
        >
          <span style={{ color: 'var(--color-accent)' }}>&gt;</span>
          <input
            ref={inputRef}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Enter a command or ask OpenJarvis…"
            aria-label="Command"
            className="flex-1 bg-transparent outline-none text-sm"
            style={{ color: 'var(--color-text)' }}
          />
          <span className="hidden sm:inline oj-label">Enter ↵</span>
          <button
            type="button"
            onClick={toggleMic}
            disabled={!available || isTranscribing}
            title={available ? (isRecording ? 'Stop and run' : 'Speak a command') : 'Speech backend unavailable'}
            aria-label={isRecording ? 'Stop recording' : 'Speak a command'}
            className="p-1.5 rounded cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
            style={{ color: isRecording ? 'var(--color-error)' : 'var(--color-text-secondary)' }}
          >
            {isRecording ? <Square size={15} /> : <Mic size={15} />}
          </button>
          <button
            type="submit"
            className="flex items-center gap-1.5 px-3.5 py-1.5 text-[11px] font-bold tracking-[0.15em] cursor-pointer rounded-sm"
            style={{ background: 'var(--color-accent)', color: '#1a0c02', boxShadow: '0 0 18px -4px var(--color-accent)' }}
          >
            EXECUTE <ArrowUpRight size={13} />
          </button>
        </form>
        <p className="mt-2 text-xs" style={{ color: error ? 'var(--color-error)' : 'var(--color-text-tertiary)' }}>
          └ {error ?? (isTranscribing ? 'Transcribing…' : 'Runs in Chat with your configured agent and tools.')}
        </p>
      </div>
    </div>
  );
}
