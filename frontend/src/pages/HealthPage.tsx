import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
} from 'recharts';
import {
  Activity,
  Droplet,
  Dumbbell,
  Footprints,
  Heart,
  Loader2,
  Moon,
  RefreshCw,
  Scale,
} from 'lucide-react';
import {
  listZeppDocuments,
  ZEPP_HEALTH_CONNECTOR_ID,
  type HealthDocument,
} from '../lib/health-api';
import { getSyncStatus, triggerSync } from '../lib/connectors-api';

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function dayOf(doc: HealthDocument, content: Record<string, unknown>): string {
  if (typeof content.date === 'string' && content.date) return content.date;
  return (doc.timestamp || '').slice(0, 10);
}

function formatDuration(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.round((seconds % 3600) / 60);
  return h > 0 ? `${h}h ${m}m` : `${m}m`;
}

function compact(n: number): string {
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M';
  if (n >= 1_000) return (n / 1_000).toFixed(1) + 'k';
  return String(Math.round(n));
}

const CHART_H = 176;

const tooltipStyle = {
  background: 'var(--color-surface)',
  border: '1px solid var(--color-border)',
  borderRadius: 'var(--radius-md)',
  fontSize: 12,
  color: 'var(--color-text)',
};

const axisTick = { fontSize: 10, fill: 'var(--color-text-tertiary)' };

/** Newest-first docs → chronological chart points for one doc_type. */
function buildSeries(
  docs: HealthDocument[],
  docType: string,
  pick: (c: Record<string, unknown>) => Record<string, number | null>,
  maxPoints = 30,
): Array<Record<string, number | string | null>> {
  return docs
    .filter((d) => d.doc_type === docType)
    .slice(0, maxPoints)
    .map((d) => {
      const c = asRecord(d.content);
      return { date: dayOf(d, c), ...pick(c) };
    })
    .reverse();
}

function Empty({ label }: { label: string }) {
  return (
    <div
      className="h-40 flex items-center justify-center text-xs hud-mono"
      style={{ height: CHART_H, color: 'var(--color-text-tertiary)' }}
    >
      {label}
    </div>
  );
}

function Panel({
  title,
  icon: Icon,
  empty,
  children,
}: {
  title: string;
  icon: typeof Activity;
  empty?: boolean;
  children: React.ReactNode;
}) {
  return (
    <div className="hud-panel p-5">
      <h3 className="hud-label flex items-center gap-2 mb-4">
        <Icon size={12} style={{ color: 'var(--color-accent)' }} />
        {title}
      </h3>
      {empty ? <Empty label="no data" /> : children}
    </div>
  );
}

function StatCard({
  icon: Icon,
  label,
  value,
  unit,
}: {
  icon: typeof Activity;
  label: string;
  value: string;
  unit?: string;
}) {
  return (
    <div className="hud-panel p-4">
      <div className="flex items-center gap-2 mb-2">
        <Icon size={12} style={{ color: 'var(--color-accent)' }} />
        <span className="hud-label">{label}</span>
      </div>
      <div className="hud-mono text-2xl font-semibold truncate" style={{ color: 'var(--color-text)' }}>
        {value}
        {unit && (
          <span className="hud-label ml-1" style={{ fontSize: '0.625rem', letterSpacing: '0.18em' }}>
            {unit}
          </span>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export function HealthPage() {
  const [docs, setDocs] = useState<HealthDocument[]>([]);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const data = await listZeppDocuments({ limit: 1000 });
      setDocs(data);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load health data');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const handleSync = useCallback(async () => {
    setSyncing(true);
    setError(null);
    try {
      await triggerSync(ZEPP_HEALTH_CONNECTOR_ID);
      // Poll until the background sync leaves the "syncing" state, then reload.
      const deadline = Date.now() + 120_000;
      while (Date.now() < deadline) {
        await new Promise((r) => setTimeout(r, 2000));
        const status = await getSyncStatus(ZEPP_HEALTH_CONNECTOR_ID).catch(() => null);
        if (!status || status.state !== 'syncing') {
          if (status?.error) setError(status.error);
          break;
        }
      }
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Sync failed');
    } finally {
      setSyncing(false);
    }
  }, [load]);

  const steps = useMemo(
    () => buildSeries(docs, 'steps', (c) => ({ steps: num(c.steps) ?? 0 })),
    [docs],
  );
  const sleep = useMemo(
    () => buildSeries(docs, 'sleep', (c) => ({ hours: (num(c.asleep_seconds) ?? 0) / 3600 })),
    [docs],
  );
  const heartRate = useMemo(
    () =>
      buildSeries(docs, 'heart_rate', (c) => ({
        avg: num(c.avg_bpm),
        min: num(c.min_bpm),
        max: num(c.max_bpm),
      })),
    [docs],
  );
  const restingHr = useMemo(
    () => buildSeries(docs, 'resting_heart_rate', (c) => ({ bpm: num(c.avg_bpm) })),
    [docs],
  );
  const spo2 = useMemo(
    () => buildSeries(docs, 'blood_oxygen', (c) => ({ percent: num(c.avg_percent) })),
    [docs],
  );
  const weight = useMemo(
    () => buildSeries(docs, 'weight', (c) => ({ kg: num(c.kg) })),
    [docs],
  );
  const energy = useMemo(
    () => buildSeries(docs, 'active_energy', (c) => ({ kcal: num(c.kcal) ?? 0 })),
    [docs],
  );

  const workouts = useMemo(
    () =>
      docs
        .filter((d) => d.doc_type === 'workout')
        .map((d) => {
          const c = asRecord(d.content);
          return {
            id: d.doc_id,
            activity: typeof c.activity_type === 'string' ? c.activity_type : 'Workout',
            date: dayOf(d, c),
            duration: num(c.duration_seconds) ?? 0,
            distance: num(c.total_distance) ?? 0,
            energy: num(c.total_energy_burned) ?? 0,
          };
        }),
    [docs],
  );

  const workoutChart = useMemo(
    () =>
      workouts
        .slice(0, 10)
        .reverse()
        .map((w) => ({ date: w.date, minutes: Math.round(w.duration / 60) })),
    [workouts],
  );

  const totals = useMemo(() => {
    const totalDistance = workouts.reduce((s, w) => s + w.distance, 0);
    const totalDuration = workouts.reduce((s, w) => s + w.duration, 0);
    const latestSteps = steps.length ? Number(steps[steps.length - 1].steps ?? 0) : 0;
    const avgSleep = sleep.length
      ? sleep.reduce((s, d) => s + Number(d.hours ?? 0), 0) / sleep.length
      : 0;
    return { workoutCount: workouts.length, totalDistance, totalDuration, latestSteps, avgSleep };
  }, [workouts, steps, sleep]);

  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="max-w-5xl mx-auto">
        <header className="mb-6">
          <div className="flex items-center justify-between gap-4">
            <h1 className="text-lg font-semibold" style={{ color: 'var(--color-text)' }}>
              Health &amp; Training
            </h1>
            <button
              onClick={handleSync}
              disabled={syncing}
              className="flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs transition-colors cursor-pointer"
              style={{
                background: 'var(--color-bg-secondary)',
                border: '1px solid var(--color-border)',
                color: 'var(--color-text-secondary)',
                cursor: syncing ? 'default' : 'pointer',
              }}
            >
              {syncing ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
              {syncing ? 'Syncing…' : 'Sync now'}
            </button>
          </div>
          <p className="text-sm mt-2 max-w-2xl" style={{ color: 'var(--color-text-secondary)' }}>
            Workouts and health metrics synced from Zepp / Amazfit on your phone.
          </p>
        </header>

        {error && (
          <div
            className="mb-4 px-4 py-3 rounded-lg text-xs hud-mono"
            style={{ background: 'var(--color-bg-secondary)', border: '1px solid var(--color-border)', color: 'var(--color-error)' }}
          >
            {error}
          </div>
        )}

        {loading ? (
          <Empty label="loading…" />
        ) : docs.length === 0 ? (
          <div className="hud-panel p-6">
            <div className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>
              No health data yet. In the Zepp app export your Apple Health data, point
              OpenJarvis at the <span className="hud-mono">export.xml</span>, then press{' '}
              <span className="hud-mono">Sync now</span>. See Data Sources for details.
            </div>
          </div>
        ) : (
          <>
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 mb-4">
              <StatCard icon={Dumbbell} label="Workouts" value={String(totals.workoutCount)} />
              <StatCard icon={Footprints} label="Distance" value={totals.totalDistance.toFixed(1)} unit="km" />
              <StatCard icon={Activity} label="Training Time" value={formatDuration(totals.totalDuration)} />
              <StatCard icon={Footprints} label="Steps (latest)" value={compact(totals.latestSteps)} />
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-4">
              <Panel title="Daily Steps" icon={Footprints} empty={steps.length === 0}>
                <ResponsiveContainer width="100%" height={CHART_H}>
                  <BarChart data={steps}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
                    <XAxis dataKey="date" tick={axisTick} interval="preserveStartEnd" />
                    <YAxis tick={axisTick} width={40} />
                    <Tooltip contentStyle={tooltipStyle} />
                    <Bar dataKey="steps" fill="var(--color-accent)" radius={[2, 2, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </Panel>

              <Panel title="Sleep" icon={Moon} empty={sleep.length === 0}>
                <ResponsiveContainer width="100%" height={CHART_H}>
                  <BarChart data={sleep}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
                    <XAxis dataKey="date" tick={axisTick} interval="preserveStartEnd" />
                    <YAxis tick={axisTick} width={40} unit="h" />
                    <Tooltip contentStyle={tooltipStyle} />
                    <Bar dataKey="hours" fill="var(--color-accent)" radius={[2, 2, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </Panel>

              <Panel title="Heart Rate" icon={Heart} empty={heartRate.length === 0}>
                <ResponsiveContainer width="100%" height={CHART_H}>
                  <LineChart data={heartRate}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
                    <XAxis dataKey="date" tick={axisTick} interval="preserveStartEnd" />
                    <YAxis tick={axisTick} width={40} unit="bpm" />
                    <Tooltip contentStyle={tooltipStyle} />
                    <Line type="monotone" dataKey="avg" stroke="var(--color-accent)" strokeWidth={2} dot={false} connectNulls />
                    <Line type="monotone" dataKey="min" stroke="var(--color-text-tertiary)" strokeWidth={1} dot={false} connectNulls />
                    <Line type="monotone" dataKey="max" stroke="var(--color-text-tertiary)" strokeWidth={1} dot={false} connectNulls />
                  </LineChart>
                </ResponsiveContainer>
              </Panel>

              <Panel title="Resting Heart Rate" icon={Heart} empty={restingHr.length === 0}>
                <ResponsiveContainer width="100%" height={CHART_H}>
                  <LineChart data={restingHr}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
                    <XAxis dataKey="date" tick={axisTick} interval="preserveStartEnd" />
                    <YAxis tick={axisTick} width={40} unit="bpm" />
                    <Tooltip contentStyle={tooltipStyle} />
                    <Line type="monotone" dataKey="bpm" stroke="var(--color-accent)" strokeWidth={2} dot={false} connectNulls />
                  </LineChart>
                </ResponsiveContainer>
              </Panel>

              <Panel title="Blood Oxygen" icon={Droplet} empty={spo2.length === 0}>
                <ResponsiveContainer width="100%" height={CHART_H}>
                  <LineChart data={spo2}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
                    <XAxis dataKey="date" tick={axisTick} interval="preserveStartEnd" />
                    <YAxis tick={axisTick} width={40} domain={[90, 100]} unit="%" />
                    <Tooltip contentStyle={tooltipStyle} />
                    <Line type="monotone" dataKey="percent" stroke="var(--color-accent)" strokeWidth={2} dot={false} connectNulls />
                  </LineChart>
                </ResponsiveContainer>
              </Panel>

              <Panel title="Weight" icon={Scale} empty={weight.length === 0}>
                <ResponsiveContainer width="100%" height={CHART_H}>
                  <LineChart data={weight}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
                    <XAxis dataKey="date" tick={axisTick} interval="preserveStartEnd" />
                    <YAxis tick={axisTick} width={40} unit="kg" domain={['auto', 'auto']} />
                    <Tooltip contentStyle={tooltipStyle} />
                    <Line type="monotone" dataKey="kg" stroke="var(--color-accent)" strokeWidth={2} dot={false} connectNulls />
                  </LineChart>
                </ResponsiveContainer>
              </Panel>

              <Panel title="Active Energy" icon={Activity} empty={energy.length === 0}>
                <ResponsiveContainer width="100%" height={CHART_H}>
                  <BarChart data={energy}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
                    <XAxis dataKey="date" tick={axisTick} interval="preserveStartEnd" />
                    <YAxis tick={axisTick} width={40} unit="kcal" />
                    <Tooltip contentStyle={tooltipStyle} />
                    <Bar dataKey="kcal" fill="var(--color-accent)" radius={[2, 2, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </Panel>

              <Panel title="Recent Workouts" icon={Dumbbell} empty={workoutChart.length === 0}>
                <ResponsiveContainer width="100%" height={CHART_H}>
                  <BarChart data={workoutChart}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border)" />
                    <XAxis dataKey="date" tick={axisTick} interval="preserveStartEnd" />
                    <YAxis tick={axisTick} width={40} unit="min" />
                    <Tooltip contentStyle={tooltipStyle} />
                    <Bar dataKey="minutes" fill="var(--color-accent)" radius={[2, 2, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </Panel>
            </div>

            <div className="hud-panel p-5">
              <h3 className="hud-label flex items-center gap-2 mb-4">
                <Dumbbell size={12} style={{ color: 'var(--color-accent)' }} />
                Workouts
              </h3>
              {workouts.length === 0 ? (
                <div className="text-xs hud-mono" style={{ color: 'var(--color-text-tertiary)' }}>
                  no workouts
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                    <thead>
                      <tr style={{ color: 'var(--color-text-tertiary)' }}>
                        <th className="text-left py-2 pr-4 font-normal hud-label">Date</th>
                        <th className="text-left py-2 pr-4 font-normal hud-label">Activity</th>
                        <th className="text-right py-2 pr-4 font-normal hud-label">Duration</th>
                        <th className="text-right py-2 pr-4 font-normal hud-label">Distance</th>
                        <th className="text-right py-2 font-normal hud-label">Energy</th>
                      </tr>
                    </thead>
                    <tbody className="hud-mono">
                      {workouts.map((w) => (
                        <tr key={w.id} style={{ borderTop: '1px solid var(--color-border)' }}>
                          <td className="py-2 pr-4">{w.date}</td>
                          <td className="py-2 pr-4" style={{ color: 'var(--color-text)' }}>{w.activity}</td>
                          <td className="py-2 pr-4 text-right">{formatDuration(w.duration)}</td>
                          <td className="py-2 pr-4 text-right">
                            {w.distance > 0 ? `${w.distance.toFixed(2)} km` : '—'}
                          </td>
                          <td className="py-2 text-right">
                            {w.energy > 0 ? `${Math.round(w.energy)} kcal` : '—'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
