import type { ReactNode } from 'react';
import {
  Activity,
  Bot,
  Brain,
  Calendar,
  Code,
  Cpu,
  Database,
  Disc3,
  FileText,
  Folder,
  GitBranch,
  Globe,
  Mail,
  Mic,
  NotebookPen,
  Plug,
  Search,
  Server,
  Terminal,
  Wrench,
  Zap,
  type LucideIcon,
} from 'lucide-react';

/** Icon names usable in dashboard.json; unknown names fall back to a wrench. */
export const ICONS: Record<string, LucideIcon> = {
  activity: Activity,
  bot: Bot,
  brain: Brain,
  calendar: Calendar,
  code: Code,
  cpu: Cpu,
  database: Database,
  file: FileText,
  folder: Folder,
  github: GitBranch,
  git: GitBranch,
  globe: Globe,
  mail: Mail,
  mic: Mic,
  music: Disc3,
  notebook: NotebookPen,
  plug: Plug,
  search: Search,
  server: Server,
  terminal: Terminal,
  wrench: Wrench,
  zap: Zap,
};

export const iconFor = (name?: string): LucideIcon => ICONS[(name ?? '').toLowerCase()] ?? Wrench;

export const fmtTime = (epoch: number) =>
  new Date(epoch < 1e12 ? epoch * 1000 : epoch).toLocaleTimeString([], { hour12: false });

export function fmtDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return [h, m, s % 60].map((n) => String(n).padStart(2, '0')).join(':');
}

export function fmtRate(bps: number | null | undefined): string {
  if (bps === null || bps === undefined) return '—';
  if (bps >= 1e6) return `${(bps / 1e6).toFixed(1)} MB/s`;
  if (bps >= 1e3) return `${(bps / 1e3).toFixed(0)} kB/s`;
  return `${Math.round(bps)} B/s`;
}

export function SectionLabel({ index, children, right }: { index?: string; children: ReactNode; right?: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3 px-5 py-3" style={{ borderBottom: '1px solid var(--color-border)' }}>
      <span className="oj-label" style={{ color: 'var(--color-text)' }}>
        {index && <span className="oj-label--accent mr-2">{index}</span>}
        {children}
      </span>
      {right}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return (
    <p className="px-5 py-6 text-sm" style={{ color: 'var(--color-text-tertiary)' }}>
      {children}
    </p>
  );
}

export function Stat({ label, value, tone }: { label: string; value: string; tone?: 'ok' | 'bad' }) {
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

export const LEVEL_COLOR: Record<string, string> = {
  info: 'var(--color-accent)',
  success: 'var(--color-success)',
  warning: '#f5b84b',
  error: 'var(--color-error)',
};

/** Gradient per telemetry row, as in the design. */
export const BAR_GRADIENTS = [
  'linear-gradient(90deg, #ff7a1a, #ffb066)',
  'linear-gradient(90deg, #22d3ee, #6aa8ff)',
  'linear-gradient(90deg, #8b5cf6, #c084fc)',
  'linear-gradient(90deg, #38bdf8, #22d3ee)',
  'linear-gradient(90deg, #f472b6, #ff7a1a, #ffb066)',
];

/** Decorative orbital core; spins faster while Jarvis is working. */
export function Orb({ active }: { active: boolean }) {
  const speed = active ? 1 : 2.5;
  return (
    <div className="relative w-[360px] h-[360px] max-w-full" aria-hidden="true">
      <div
        className="absolute inset-0 rounded-full"
        style={{ background: 'radial-gradient(circle, rgba(166,107,255,0.30) 0%, rgba(255,122,26,0.10) 45%, transparent 70%)' }}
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
            style={{ transformOrigin: '170px 170px', animation: `${i % 2 ? 'oj-spin-rev' : 'oj-spin'} ${(18 + i * 7) * speed}s linear infinite` }}
          >
            <ellipse cx="170" cy="170" rx="150" ry="62" fill="none" stroke="url(#oj-ring)" strokeWidth="1.6" transform={`rotate(${rot} 170 170)`} />
            <circle cx="320" cy="170" r="3" fill="#ffb066" transform={`rotate(${rot} 170 170)`} />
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
