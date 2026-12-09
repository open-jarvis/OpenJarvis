import { useEffect } from 'react';
import { useNavigate } from 'react-router';
import { LAYOUT_CHANGED_EVENT, fetchUiCommands } from '../lib/dashboard';

const POLL_MS = 1500;

/**
 * Lets Jarvis drive this open interface: his dashboard_open tool switches
 * pages here, and dashboard_customize makes the Overview reload its layout.
 * Polling also tells the server a tab is open.
 */
export function useJarvisUiCommands() {
  const navigate = useNavigate();
  useEffect(() => {
    let cursor = -1; // first poll only fetches the cursor; nothing is replayed
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const { commands, latest_id } = await fetchUiCommands(cursor);
        if (!alive) return;
        for (const c of commands) {
          if (c.action === 'navigate' && c.target.startsWith('/')) navigate(c.target);
          else if (c.action === 'reload_layout') window.dispatchEvent(new Event(LAYOUT_CHANGED_EVENT));
        }
        cursor = Math.max(cursor, latest_id);
      } catch {
        /* backend down; retry */
      }
      if (alive) timer = setTimeout(poll, document.hidden ? POLL_MS * 4 : POLL_MS);
    };
    void poll();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
  }, [navigate]);
}
