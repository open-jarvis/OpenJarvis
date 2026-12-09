import { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { Hexagon, UserRound } from 'lucide-react';
import { useAppStore } from '../lib/store';

const NAV = [
  { label: 'Overview', path: '/dashboard' },
  { label: 'Chat', path: '/' },
  { label: 'Agents', path: '/agents' },
  { label: 'Memory', path: '/settings' },
  { label: 'Integrations', path: '/data-sources' },
  { label: 'System', path: '/logs' },
] as const;

function useClock(): string {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);
  return now.toLocaleTimeString([], { hour12: false });
}

/** Top navigation bar of the command-center layout. */
export function TopBar({ apiReachable }: { apiReachable: boolean | null }) {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const engine = useAppStore((s) => s.serverInfo?.engine);
  const clock = useClock();

  const online = apiReachable !== false;
  const statusLabel = apiReachable === null ? 'Connecting' : online ? 'System online' : 'System offline';

  return (
    <header
      className="relative z-30 flex items-center gap-8 h-14 px-6 shrink-0"
      style={{ borderBottom: '1px solid var(--color-border)', background: 'rgba(7, 9, 18, 0.85)', backdropFilter: 'blur(14px)' }}
    >
      <button
        onClick={() => navigate('/dashboard')}
        className="flex items-center gap-2.5 cursor-pointer shrink-0"
        aria-label="OpenJarvis overview"
      >
        <span className="relative flex items-center justify-center w-8 h-8" style={{ color: 'var(--color-accent)' }}>
          <Hexagon size={30} strokeWidth={1.6} />
          <span className="absolute w-2 h-2 rounded-full" style={{ background: 'var(--color-accent)', boxShadow: '0 0 10px var(--color-accent)' }} />
        </span>
        <span className="font-extrabold tracking-tight text-[15px]" style={{ color: 'var(--color-text)' }}>
          OPEN<span style={{ color: 'var(--color-accent)' }}>JARVIS</span>
        </span>
      </button>

      <nav className="hidden md:flex items-stretch gap-7 h-full" aria-label="Main">
        {NAV.map((item) => {
          const active = pathname === item.path;
          return (
            <button
              key={item.label}
              onClick={() => navigate(item.path)}
              aria-current={active ? 'page' : undefined}
              className="oj-label relative cursor-pointer transition-colors"
              style={{ color: active ? 'var(--color-text)' : 'var(--color-text-secondary)', fontWeight: active ? 600 : 400 }}
            >
              {item.label}
              {active && (
                <span
                  aria-hidden="true"
                  className="absolute left-0 right-0 bottom-0 h-[2px]"
                  style={{ background: 'var(--color-accent)', boxShadow: '0 0 10px var(--color-accent)' }}
                />
              )}
            </button>
          );
        })}
      </nav>

      <div className="ml-auto flex items-center gap-5">
        <span className="hidden lg:flex items-center gap-2 oj-label" style={{ color: online ? 'var(--color-success)' : 'var(--color-error)' }}>
          <span className={`oj-dot ${online ? '' : 'oj-dot--off'}`} />
          {statusLabel}
        </span>
        <span className="hidden xl:inline oj-label pl-5" style={{ borderLeft: '1px solid var(--color-border)' }}>
          Local node{engine ? ` / ${engine}` : ''}
        </span>
        <span className="hidden sm:inline oj-label tabular-nums">{clock}</span>
        {/* ApprovalBell is fixed-positioned by Layout; keep room for it. */}
        <span className="w-9" aria-hidden="true" />
        <button
          onClick={() => navigate('/settings')}
          className="flex items-center justify-center w-8 h-8 rounded cursor-pointer"
          style={{ border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
          aria-label="Settings"
          title="Settings"
        >
          <UserRound size={16} />
        </button>
      </div>
    </header>
  );
}
