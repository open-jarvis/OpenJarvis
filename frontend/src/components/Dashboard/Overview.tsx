import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router';
import { Area, AreaChart, ResponsiveContainer, YAxis } from 'recharts';
import {
  ArrowUpRight,
  Brain,
  Cog,
  FileText,
  Globe,
  Mic,
  Plug,
  Square,
  Terminal,
  Wrench,
  type LucideIcon,
} from 'lucide-react';
import {
  checkHealth,
  fetchAgentTasks,
  fetchAvailableTools,
  fetchManagedAgents,
  fetchSpeechHealth,
  fetchTelemetry,
  fetchTemplates,
  fetchTtsHealth,
  type AgentTask,
  type AgentTemplate,
  type ManagedAgent,
  type SpeechHealth,
  type ToolInfo,
  type TtsHealth,
} from '../../lib/api';
import { useAgentEvents, type AgentEvent } from '../../lib/useAgentEvents';
import { useSpeech } from '../../hooks/useSpeech';
import { useAppStore } from '../../lib/store';

// ── data ────────────────────────────────────────────────────────────────

interface TelemetryStats {
  total_requests?: number;
  total_tokens?: number;
  total_latency?: number;
  avg_throughput_tok_per_sec?: number;
  avg_gpu_utilization_pct?: number;
  avg_mean_itl_ms?: number;
}

interface LatencySample {
  t: number;
  ms: number;
}

/** Poll ``load`` every ``ms`` while mounted; errors keep the last value. */
function usePoll<T>(load: () => Promise<T>, ms: number): T | null {
  const [value, setValue] = useState<T | null>(null);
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
  }, [load, ms]);
  return value;
}

const avgLatencyMs = (s: TelemetryStats | null): number | null =>
  s && s.total_requests && s.total_latency ? (s.total_latency / s.total_requests) * 1000 : null;

/** Read a 0–100 progress value from a task's free-form progress record. */
export function taskPercent(task: AgentTask | undefined): number | null {
  if (!task?.progress) return null;
  for (const key of ['percent', 'pct', 'progress']) {
    const v = task.progress[key];
    if (typeof v === 'number' && Number.isFinite(v)) return Math.max(0, Math.min(100, v <= 1 ? v * 100 : v));
  }
  return null;
}

function toolIcon(tool: ToolInfo): LucideIcon {
  const key = `${tool.category} ${tool.name}`.toLowerCase();
  if (/shell|exec|terminal|system|code/.test(key)) return Terminal;
  if (/web|browser|http|search/.test(key)) return Globe;
  if (/file|pdf|document/.test(key)) return FileText;
  if (/memory|knowledge|retriev/.test(key)) return Brain;
  if (/mcp/.test(key)) return Plug;
  return Wrench;
}

const fmtTime = (epoch: number) =>
  new Date(epoch < 1e12 ? epoch * 1000 : epoch).toLocaleTimeString([], { hour12: false });

function describeEvent(e: AgentEvent): string {
  const d = e.data ?? {};
  const detail = (d.tool ?? d.tool_name ?? d.message ?? d.status ?? d.description) as unknown;
  const label = e.type.replace(/[_.]/g, ' ');
  return typeof detail === 'string' && detail ? `${label} — ${detail}` : label;
}

// ── small pieces ────────────────────────────────────────────────────────

function SectionLabel({ index, children, right }: { index?: string; children: ReactNode; right?: ReactNode }) {
  return (
    <div className="flex items-center justify-between px-5 py-3" style={{ borderBottom: '1px solid var(--color-border)' }}>
      <span className="oj-label" style={{ color: 'var(--color-text)' }}>
        {index && <span className="oj-label--accent mr-2">{index}</span>}
        {children}
      </span>
      {right}
    </div>
  );
}

function Empty({ children }: { children: ReactNode }) {
  return (
    <p className="px-5 py-6 text-sm" style={{ color: 'var(--color-text-tertiary)' }}>
      {children}
    </p>
  );
}

function Stat({ label, value, tone }: { label: string; value: string; tone?: 'ok' | 'bad' }) {
  return (
    <div className="pl-3 pr-6" style={{ borderLeft: '1px solid var(--color-border)' }}>
      <div className="oj-label mb-1.5">{label}</div>
      <div
        className="text-[15px] font-semibold tabular-nums"
        style={{ color: tone === 'ok' ? 'var(--color-success)' : tone === 'bad' ? 'var(--color-error)' : 'var(--color-text)' }}
      >
        {value}
      </div>
    </div>
  );
}

/** Decorative orbital core; purely visual. */
function Orb({ active }: { active: boolean }) {
  const speed = active ? 1 : 2.5;
  return (
    <div className="relative w-[340px] h-[340px] max-w-full" aria-hidden="true">
      <div
        className="absolute inset-0 rounded-full"
        style={{ background: 'radial-gradient(circle, rgba(166,107,255,0.28) 0%, rgba(255,122,26,0.10) 45%, transparent 70%)' }}
      />
      <svg viewBox="0 0 340 340" className="absolute inset-0 w-full h-full">
        <defs>
          <linearGradient id="oj-ring" x1="0" x2="1">
            <stop offset="0%" stopColor="#ff7a1a" stopOpacity="0" />
            <stop offset="50%" stopColor="#ff7a1a" />
            <stop offset="100%" stopColor="#a66bff" stopOpacity="0.2" />
          </linearGradient>
        </defs>
        {[0, 60, 120].map((rot, i) => (
          <g
            key={rot}
            className="oj-orbit"
            style={{
              transformOrigin: '170px 170px',
              animation: `${i % 2 ? 'oj-spin-rev' : 'oj-spin'} ${(18 + i * 7) * speed}s linear infinite`,
            }}
          >
            <ellipse cx="170" cy="170" rx="150" ry="62" fill="none" stroke="url(#oj-ring)" strokeWidth="1.6" transform={`rotate(${rot} 170 170)`} />
          </g>
        ))}
        <circle cx="170" cy="170" r="118" fill="none" stroke="rgba(148,163,214,0.18)" strokeDasharray="2 6" />
        <g className="oj-core" style={{ transformOrigin: '170px 170px', animation: `oj-core-pulse ${3 * speed}s ease-in-out infinite` }}>
          <polygon points="170,108 224,139 224,201 170,232 116,201 116,139" fill="rgba(166,107,255,0.30)" stroke="#a66bff" strokeWidth="1.2" />
          <polygon points="170,108 224,139 170,170" fill="rgba(255,122,26,0.55)" />
          <polygon points="116,201 170,232 170,170" fill="rgba(34,211,238,0.35)" />
          <polygon points="170,138 198,154 198,186 170,202 142,186 142,154" fill="rgba(255,236,220,0.92)" />
          <circle cx="170" cy="170" r="6" fill="#ff7a1a" />
        </g>
      </svg>
    </div>
  );
}

// ── page ────────────────────────────────────────────────────────────────

export function Overview() {
  const navigate = useNavigate();
  const serverInfo = useAppStore((s) => s.serverInfo);

  const healthy = usePoll(checkHealth, 15000);
  const telemetry = usePoll(
    useCallback(() => fetchTelemetry() as Promise<TelemetryStats>, []),
    10000,
  );
  const agents = usePoll(fetchManagedAgents, 15000) ?? [];
  const tools = usePoll(fetchAvailableTools, 60000);
  const templates = usePoll(fetchTemplates, 120000) ?? [];
  const [speech, setSpeech] = useState<SpeechHealth | null>(null);
  const [tts, setTts] = useState<TtsHealth | null>(null);
  useEffect(() => {
    fetchSpeechHealth().then(setSpeech).catch(() => setSpeech({ available: false }));
    fetchTtsHealth().then(setTts).catch(() => setTts({ available: false }));
  }, []);

  // Session latency history for the sparkline (real samples only).
  const [samples, setSamples] = useState<LatencySample[]>([]);
  useEffect(() => {
    const ms = avgLatencyMs(telemetry);
    if (ms === null) return;
    setSamples((prev) => [...prev.slice(-39), { t: Date.now(), ms }]);
  }, [telemetry]);

  // Tasks for up to five agents, newest first.
  const agentKey = agents.map((a) => a.id).join(',');
  const [tasks, setTasks] = useState<AgentTask[]>([]);
  useEffect(() => {
    let alive = true;
    const ids = agentKey ? agentKey.split(',').slice(0, 5) : [];
    Promise.all(ids.map((id) => fetchAgentTasks(id).catch(() => [] as AgentTask[]))).then((lists) => {
      if (alive) setTasks(lists.flat().sort((a, b) => b.created_at - a.created_at));
    });
    return () => {
      alive = false;
    };
  }, [agentKey]);

  const running: ManagedAgent | undefined = agents.find((a) => a.status === 'running');
  const activeTask = tasks.find((t) => t.status === 'active' && (!running || t.agent_id === running.id));
  const watched = running ?? [...agents].sort((a, b) => (b.last_run_at ?? 0) - (a.last_run_at ?? 0))[0];

  const [events, setEvents] = useState<AgentEvent[]>([]);
  useEffect(() => setEvents([]), [watched?.id]);
  useAgentEvents(watched?.id, (e) => setEvents((prev) => [e, ...prev].slice(0, 12)));

  const shownTools = useMemo(() => (tools ?? []).filter((t) => t.source === 'tool' && t.configured), [tools]);
  const latency = avgLatencyMs(telemetry);
  const online = healthy !== false;
  const pct = taskPercent(activeTask);

  return (
    <div>
      <div className="max-w-[1180px] mx-auto px-6 py-8 flex flex-col gap-5">
        {/* Hero */}
        <section className="grid grid-cols-1 lg:grid-cols-[1fr_auto] items-center gap-6">
          <div>
            <div className="oj-label mb-4">
              01 <span className="mx-2 inline-block w-8 align-middle" style={{ borderTop: '1px solid var(--color-accent)' }} />
              <span className="oj-label--accent">Cognitive command interface</span>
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
              One command surface for thought, execution, and observation. Your local intelligence interface is{' '}
              {online ? 'standing by.' : 'not reachable — start the backend with jarvis serve.'}
            </p>
            <div className="mt-7 flex flex-wrap gap-y-4">
              <Stat label="Core link" value={healthy === null ? '…' : online ? 'STABLE' : 'DOWN'} tone={online ? 'ok' : 'bad'} />
              <Stat label="Model" value={serverInfo?.model || '—'} />
              <Stat label="Latency" value={latency === null ? '—' : `${Math.round(latency)} ms`} />
              <Stat
                label="Voice"
                value={speech === null ? '…' : `${speech.available ? 'STT on' : 'STT off'} · ${tts?.available ? 'TTS on' : 'TTS off'}`}
                tone={speech?.available && tts?.available ? 'ok' : undefined}
              />
            </div>
          </div>
          <div className="flex flex-col items-end gap-2">
            <span className="oj-label">Engine / {serverInfo?.engine ?? '—'}</span>
            <Orb active={Boolean(running)} />
          </div>
        </section>

        {/* Connected tools */}
        <section>
          <div className="flex items-center gap-4 mb-3">
            <span className="oj-label oj-label--accent text-[12px]">◆ Connected tools</span>
            <span className="flex-1" style={{ borderTop: '1px solid var(--color-border)' }} />
            <span className="oj-label" style={{ color: tools === null ? undefined : 'var(--color-success)' }}>
              {tools === null ? 'Loading' : `${shownTools.length} available`}
            </span>
          </div>
          {tools !== null && shownTools.length === 0 ? (
            <div className="oj-panel">
              <Empty>No tools available. Enable tools in config.toml under [tools] enabled.</Empty>
            </div>
          ) : (
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
              {shownTools.slice(0, 8).map((tool) => {
                const Icon = toolIcon(tool);
                return (
                  <button
                    key={tool.name}
                    onClick={() => navigate('/data-sources')}
                    className="oj-panel flex items-center gap-3 px-4 py-3.5 text-left cursor-pointer"
                    title={tool.description}
                  >
                    <Icon size={26} strokeWidth={1.5} style={{ color: 'var(--color-text)' }} />
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-medium truncate" style={{ color: 'var(--color-text)' }}>
                        {tool.name}
                      </span>
                      <span className="block text-[11px] truncate" style={{ color: 'var(--color-text-tertiary)' }}>
                        {tool.category || 'tool'}
                      </span>
                    </span>
                    <span className="oj-dot" />
                  </button>
                );
              })}
            </div>
          )}
        </section>

        {/* In progress */}
        <section className={`oj-panel ${activeTask ? 'oj-panel--hot' : ''}`}>
          <div className="flex items-center justify-between px-6 pt-4">
            <span className="oj-label oj-label--accent text-[12px]">◌ In progress</span>
            <span className="oj-label" style={{ color: running ? 'var(--color-accent)' : undefined }}>
              {running ? '● 1 agent running' : 'Idle'}
            </span>
          </div>
          {activeTask ? (
            <div className="grid grid-cols-1 md:grid-cols-[120px_1fr_1fr] gap-6 px-6 py-5 items-center">
              <Cog size={54} className="mx-auto" style={{ color: 'var(--color-accent)', animation: 'oj-spin 6s linear infinite' }} />
              <div>
                <h2 className="text-lg font-semibold" style={{ color: 'var(--color-text)' }}>
                  {activeTask.description}
                </h2>
                <div className="oj-label oj-label--accent mt-1">{running?.name ?? 'Agent'} / {running?.agent_type ?? ''}</div>
                <div className="mt-4 flex items-center gap-4">
                  <div className="oj-bar flex-1">
                    <span style={{ width: pct === null ? '35%' : `${pct}%`, opacity: pct === null ? 0.6 : 1 }} />
                  </div>
                  <span className="text-2xl font-semibold tabular-nums" style={{ color: 'var(--color-text)' }}>
                    {pct === null ? '—' : `${Math.round(pct)}%`}
                  </span>
                </div>
              </div>
              <div className="md:pl-6" style={{ borderLeft: '1px solid var(--color-border)' }}>
                <div className="text-sm font-medium mb-2" style={{ color: 'var(--color-text)' }}>Execution log</div>
                {events.length === 0 ? (
                  <p className="text-sm" style={{ color: 'var(--color-text-tertiary)' }}>Waiting for events…</p>
                ) : (
                  <ul className="flex flex-col gap-1.5">
                    {events.slice(0, 3).map((e, i) => (
                      <li key={`${e.timestamp}-${i}`} className="text-sm flex gap-2" style={{ color: 'var(--color-text-secondary)' }}>
                        <span style={{ color: 'var(--color-accent)' }}>◆</span>
                        <span className="truncate">{describeEvent(e)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          ) : (
            <Empty>No task is running. Start one from the command deck or the Agents page.</Empty>
          )}
        </section>

        {/* Command deck + quick launch */}
        <section className="grid grid-cols-1 lg:grid-cols-[1.6fr_1fr] gap-5">
          <CommandDeck />
          <div className="oj-panel">
            <SectionLabel index="03">Quick launch</SectionLabel>
            {templates.length === 0 ? (
              <Empty>No agent templates found.</Empty>
            ) : (
              <div className="grid grid-cols-2 gap-2 p-3">
                {templates.slice(0, 4).map((t: AgentTemplate) => (
                  <button
                    key={t.id}
                    onClick={() => navigate('/agents')}
                    className="oj-panel px-3 py-3 text-left cursor-pointer"
                    title={t.description}
                  >
                    <span className="block text-sm font-medium truncate" style={{ color: 'var(--color-text)' }}>{t.name}</span>
                    <span className="block text-[11px] truncate" style={{ color: 'var(--color-text-tertiary)' }}>{t.agent_type}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </section>

        {/* Telemetry + agent activity */}
        <section className="grid grid-cols-1 lg:grid-cols-[1.6fr_1fr] gap-5">
          <div className="oj-panel">
            <SectionLabel
              right={<span className="oj-label" style={{ color: online ? 'var(--color-success)' : 'var(--color-error)' }}>● {online ? 'Local signal' : 'No signal'}</span>}
            >
              Live telemetry / 01
            </SectionLabel>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-6 p-5">
              <div>
                <div className="flex items-baseline gap-2">
                  <span
                    className="oj-display text-6xl"
                    style={{ color: latency === null ? 'var(--color-text-tertiary)' : 'var(--color-text)' }}
                  >
                    {latency === null ? '--' : Math.round(latency)}
                  </span>
                  <span className="oj-label oj-label--accent">ms / avg response</span>
                </div>
                <div className="oj-label mt-2">Session average, sampled every 10 s</div>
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
                    <p className="text-xs pt-8" style={{ color: 'var(--color-text-tertiary)' }}>Collecting samples…</p>
                  )}
                </div>
              </div>
              <TelemetryRows stats={telemetry} />
            </div>
          </div>

          <div className="oj-panel">
            <SectionLabel index="04" right={<span className="oj-label">{agents.length} agents</span>}>Agent activity</SectionLabel>
            {agents.length === 0 ? (
              <Empty>No managed agents yet.</Empty>
            ) : (
              <ul>
                {agents.slice(0, 5).map((a, i) => (
                  <li key={a.id} className="flex items-center gap-4 px-5 py-3" style={{ borderTop: i ? '1px solid var(--color-border)' : undefined }}>
                    <span className="oj-label oj-label--accent">{String(i + 1).padStart(2, '0')}</span>
                    <span className="flex-1 min-w-0">
                      <span className="block text-sm truncate" style={{ color: 'var(--color-text)' }}>{a.name}</span>
                      <span className="block text-[11px] truncate" style={{ color: 'var(--color-text-tertiary)' }}>{a.agent_type}</span>
                    </span>
                    <span
                      className="oj-label"
                      style={{ color: a.status === 'running' ? 'var(--color-success)' : a.status === 'error' ? 'var(--color-error)' : undefined }}
                    >
                      {a.status.replace('_', ' ')}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>

        {/* Event stream + recent tasks */}
        <section className="grid grid-cols-1 lg:grid-cols-[1.6fr_1fr] gap-5">
          <div className="oj-panel">
            <SectionLabel right={<span className="oj-label">{watched ? watched.name : 'No agent'} / most recent first</span>}>Event stream</SectionLabel>
            {events.length === 0 ? (
              <Empty>No events yet.</Empty>
            ) : (
              <ul className="py-2">
                {events.map((e, i) => (
                  <li key={`${e.timestamp}-${i}`} className="flex items-center gap-5 px-5 py-1.5 text-sm">
                    <span className="oj-label tabular-nums">{fmtTime(e.timestamp)}</span>
                    <span style={{ color: 'var(--color-accent)' }}>◆</span>
                    <span className="truncate" style={{ color: 'var(--color-text-secondary)' }}>{describeEvent(e)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div className="oj-panel">
            <SectionLabel>Recent tasks</SectionLabel>
            {tasks.length === 0 ? (
              <Empty>No tasks yet.</Empty>
            ) : (
              <ul className="px-5 py-2">
                {tasks.slice(0, 4).map((t) => {
                  const done = t.status === 'completed';
                  const failed = t.status === 'failed';
                  const p = done ? 100 : taskPercent(t);
                  const color = done ? 'var(--color-success)' : failed ? 'var(--color-error)' : 'var(--color-accent)';
                  return (
                    <li key={t.id} className="py-2.5">
                      <div className="flex items-center justify-between gap-3">
                        <span className="text-sm truncate" style={{ color: 'var(--color-text)' }}>{t.description}</span>
                        <span className="oj-label" style={{ color }}>{t.status}</span>
                      </div>
                      <div className="oj-bar mt-1.5" style={{ height: 2 }}>
                        <span style={{ width: `${p ?? 0}%`, background: color }} />
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}

function TelemetryRows({ stats }: { stats: TelemetryStats | null }) {
  // Only metrics the backend reports; nothing is estimated or simulated.
  const rows: { label: string; value: string; pct?: number }[] = [];
  if (stats) {
    rows.push({ label: 'Requests', value: String(stats.total_requests ?? 0) });
    rows.push({ label: 'Tokens', value: (stats.total_tokens ?? 0).toLocaleString() });
    if (stats.avg_throughput_tok_per_sec) rows.push({ label: 'Throughput', value: `${stats.avg_throughput_tok_per_sec.toFixed(1)} tok/s` });
    if (stats.avg_mean_itl_ms) rows.push({ label: 'Inter-token', value: `${stats.avg_mean_itl_ms.toFixed(0)} ms` });
    if (stats.avg_gpu_utilization_pct) {
      rows.push({ label: 'GPU load', value: `${stats.avg_gpu_utilization_pct.toFixed(0)}%`, pct: stats.avg_gpu_utilization_pct });
    }
  }
  if (rows.length === 0) return <p className="text-sm" style={{ color: 'var(--color-text-tertiary)' }}>No telemetry yet.</p>;
  return (
    <ul className="flex flex-col gap-3.5 justify-center">
      {rows.map((r) => (
        <li key={r.label} className="grid grid-cols-[90px_1fr_auto] items-center gap-3">
          <span className="oj-label">{r.label}</span>
          {r.pct !== undefined ? (
            <span className="oj-bar">
              <span style={{ width: `${Math.min(100, r.pct)}%` }} />
            </span>
          ) : (
            <span />
          )}
          <span className="text-xs tabular-nums" style={{ color: 'var(--color-text)' }}>{r.value}</span>
        </li>
      ))}
    </ul>
  );
}

function CommandDeck() {
  const navigate = useNavigate();
  const [text, setText] = useState('');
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
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Enter a command or ask OpenJarvis…"
            aria-label="Command"
            className="flex-1 bg-transparent outline-none text-sm"
            style={{ color: 'var(--color-text)' }}
          />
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
