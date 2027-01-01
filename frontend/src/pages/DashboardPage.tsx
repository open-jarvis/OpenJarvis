import { useEffect, useState } from 'react';
import { Link } from 'react-router';

const SYNAPSE_URL = (import.meta.env.VITE_SYNAPSE_URL || 'http://127.0.0.1:8787').replace(/\/+$/, '');

/** Shows the Synapse console, which runs as its own local server. */
export function DashboardPage() {
  const [online, setOnline] = useState<boolean | null>(null);

  useEffect(() => {
    let cancelled = false;
    // no-cors: the reply can't be read, but a refused connection still rejects.
    const check = () =>
      fetch(SYNAPSE_URL, { mode: 'no-cors', cache: 'no-store' })
        .then(() => !cancelled && setOnline(true))
        .catch(() => !cancelled && setOnline(false));
    check();
    const interval = setInterval(check, 5000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, []);

  if (online) {
    return (
      <iframe
        title="Synapse dashboard"
        src={SYNAPSE_URL}
        className="flex-1 w-full h-full"
        style={{ border: 0, background: '#000' }}
      />
    );
  }

  return (
    <div className="flex-1 flex items-center justify-center px-6 py-10">
      <div className="max-w-md text-sm" style={{ color: 'var(--color-text-secondary)' }}>
        <h1 className="text-lg font-semibold mb-2" style={{ color: 'var(--color-text)' }}>
          {online === null ? 'Connecting to Synapse...' : 'Synapse is not running'}
        </h1>
        {online === false && (
          <p>
            Run <code>node server/server.mjs</code> in your synapse folder. This page connects by
            itself. Energy, savings and traces are under{' '}
            <Link to="/telemetry" className="underline" style={{ color: 'var(--color-accent)' }}>
              Telemetry
            </Link>
            .
          </p>
        )}
      </div>
    </div>
  );
}
