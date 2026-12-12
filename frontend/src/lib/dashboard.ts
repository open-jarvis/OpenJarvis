// Overview dashboard API: Jarvis's activity journal, host metrics and the
// user-editable layout (<config dir>/dashboard.json).
import { apiFetch } from './api';

export type ActionType = 'navigate' | 'url' | 'run' | 'prefill';

export interface LayoutAction {
  type: ActionType;
  target: string;
}

export interface LayoutItem {
  label: string;
  subtitle?: string;
  icon?: string;
  requires?: string[];
  action?: LayoutAction;
}

export interface DashboardLayout {
  version?: number;
  hero?: { eyebrow?: string; tagline?: string };
  connected_tools?: LayoutItem[];
  quick_launch?: LayoutItem[];
  environments?: LayoutItem[];
  telemetry_refresh_seconds?: number;
  footer?: string;
  [key: string]: unknown;
}

export interface LayoutResponse {
  layout: DashboardLayout;
  path: string;
  error: string | null;
  enabled_tools: string[];
}

export interface ActivityEvent {
  id: number;
  ts: number;
  source: string;
  kind: string;
  level: 'info' | 'success' | 'warning' | 'error';
  message: string;
  task_id: string | null;
}

export interface ActivityTask {
  id: string;
  title: string;
  subtitle: string;
  source: string;
  status: 'active' | 'completed' | 'failed' | 'cancelled';
  progress: number | null;
  step: string;
  summary: string;
  created_at: number;
  updated_at: number;
  stale: boolean;
  log: ActivityEvent[];
}

export interface ActivitySnapshot {
  active_tasks: ActivityTask[];
  tasks: ActivityTask[];
  events: ActivityEvent[];
}

export interface SystemSnapshot {
  available: boolean;
  timestamp?: number;
  cpu_percent?: number;
  cpu_count?: number;
  load_avg?: number[] | null;
  memory_percent?: number;
  memory_used?: number;
  memory_total?: number;
  swap_percent?: number;
  disk_percent?: number | null;
  disk_free?: number | null;
  net_rx_bps?: number | null;
  net_tx_bps?: number | null;
  boot_time?: number;
  server_uptime_seconds?: number;
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `${res.status}`;
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') detail = body.detail;
    } catch {
      /* keep status */
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export const fetchActivity = async (): Promise<ActivitySnapshot> =>
  json(await apiFetch('/v1/dashboard/activity'));

export const fetchSystemSnapshot = async (): Promise<SystemSnapshot> =>
  json(await apiFetch('/v1/dashboard/system'));

export const fetchLayout = async (): Promise<LayoutResponse> =>
  json(await apiFetch('/v1/dashboard/layout'));

export const saveLayout = async (layout: DashboardLayout): Promise<LayoutResponse> =>
  json(
    await apiFetch('/v1/dashboard/layout', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(layout),
    }),
  );

export const resetLayout = async (): Promise<LayoutResponse> =>
  json(await apiFetch('/v1/dashboard/layout/reset', { method: 'POST' }));

export const setTaskStatus = async (taskId: string, status: ActivityTask['status']): Promise<ActivityTask> =>
  json(
    await apiFetch(`/v1/dashboard/tasks/${encodeURIComponent(taskId)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status }),
    }),
  );

/** Tools an item needs that are not enabled in config.toml. */
export function missingTools(item: LayoutItem, enabled: string[]): string[] {
  const on = new Set(enabled);
  return (item.requires ?? []).filter((name) => !on.has(name));
}

export interface UiCommand {
  id: number;
  action: 'navigate' | 'reload_layout';
  target: string;
}

export const fetchUiCommands = async (after: number): Promise<{ commands: UiCommand[]; latest_id: number }> =>
  json(await apiFetch(`/v1/dashboard/ui-commands?after=${after}`));

/** Fired on window when Jarvis changed the dashboard layout. */
export const LAYOUT_CHANGED_EVENT = 'openjarvis:layout-changed';
