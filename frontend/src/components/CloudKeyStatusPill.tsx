import type { CloudKeyDisplayStatus } from '../lib/cloud-key-state';
import { cloudKeyStatusLabel, cloudKeyStatusTone } from '../lib/cloud-key-state';

export function CloudKeyStatusPill({ status }: { status: CloudKeyDisplayStatus }) {
  const label = cloudKeyStatusLabel(status.state);
  if (!label) return null;
  const tone = cloudKeyStatusTone(status.state);
  const color = tone === 'tertiary' ? 'var(--color-text-tertiary)' : `var(--color-${tone})`;
  return (
    <span
      className="text-[10px] px-1.5 py-0.5 rounded-full"
      style={{ color, background: `color-mix(in srgb, ${color} 10%, transparent)` }}
      title={status.message ?? undefined}
    >
      {label}
    </span>
  );
}
