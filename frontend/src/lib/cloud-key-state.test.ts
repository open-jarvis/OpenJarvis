import { beforeEach, describe, expect, it } from 'vitest';
import type { SetupStatus } from './api';
import {
  CLOUD_KEY_RESTART_MESSAGE,
  CLOUD_KEY_STARTING_MESSAGE,
  cloudKeySavedPlaceholder,
  cloudKeyStatusLabel,
  resolveCloudKeyStatus,
  useCloudKeyApplyStore,
} from './cloud-key-state';

const setupStatus = (overrides: Partial<SetupStatus> = {}): SetupStatus => ({
  phase: 'ready',
  detail: 'All systems ready.',
  ollama_ready: true,
  server_ready: true,
  backend_owned: true,
  model_ready: true,
  error: null,
  source: 'ollama',
  requires_source: false,
  ...overrides,
});

beforeEach(() => {
  useCloudKeyApplyStore.getState().reset();
});

describe('resolveCloudKeyStatus', () => {
  it('does not report connected while the API server is still starting', () => {
    const status = resolveCloudKeyStatus(
      true,
      setupStatus({ server_ready: false }),
      null,
    );

    expect(status.state).toBe('pending');
    expect(status.message).toBe(CLOUD_KEY_STARTING_MESSAGE);
    expect(cloudKeyStatusLabel(status.state)).toBe('Pending');
  });

  it('does not report connected when attached to a backend this app does not own', () => {
    const status = resolveCloudKeyStatus(
      true,
      setupStatus({ backend_owned: false }),
      null,
    );

    expect(status.state).toBe('pending');
    expect(status.message).toBe(CLOUD_KEY_RESTART_MESSAGE);
  });

  it('does not report connected before setup status can be verified', () => {
    const status = resolveCloudKeyStatus(true, null, null);

    expect(status.state).toBe('pending');
    expect(status.message).toContain('could not verify');
  });

  it('reports connected for a saved key on a ready backend owned by this app', () => {
    const status = resolveCloudKeyStatus(true, setupStatus(), null);

    expect(status.state).toBe('applied');
    expect(status.message).toBeNull();
    expect(cloudKeyStatusLabel(status.state)).toBe('Connected');
  });

  it('preserves a failed reload result across setup refreshes', () => {
    useCloudKeyApplyStore.getState().setResult('OPENAI_API_KEY', {
      state: 'failed',
      message: 'No cloud models available (check API keys)',
    });

    const result = useCloudKeyApplyStore.getState().results.OPENAI_API_KEY;
    const status = resolveCloudKeyStatus(true, setupStatus(), result);

    expect(status.state).toBe('failed');
    expect(status.message).toBe('No cloud models available (check API keys)');
    expect(cloudKeyStatusLabel(status.state)).toBe('Failed');
    expect(cloudKeySavedPlaceholder(status.state)).toBe('Saved - apply failed');
  });

  it('preserves a pending save result across setup refreshes', () => {
    useCloudKeyApplyStore.getState().setResult('OPENAI_API_KEY', {
      state: 'pending',
      message: 'Saved, but the API server is still starting.',
    });

    const result = useCloudKeyApplyStore.getState().results.OPENAI_API_KEY;
    const status = resolveCloudKeyStatus(true, setupStatus(), result);

    expect(status.state).toBe('pending');
    expect(status.message).toBe('Saved, but the API server is still starting.');
    expect(cloudKeyStatusLabel(status.state)).toBe('Pending');
    expect(cloudKeySavedPlaceholder(status.state)).toBe('Saved - apply pending');
  });

  it('drops a stale failure once the key is removed', () => {
    useCloudKeyApplyStore.getState().setResult('OPENAI_API_KEY', {
      state: 'failed',
      message: 'rejected',
    });
    const result = useCloudKeyApplyStore.getState().results.OPENAI_API_KEY;

    const status = resolveCloudKeyStatus(false, setupStatus(), result);

    expect(status).toEqual({ state: 'unconfigured', message: null });
    expect(cloudKeyStatusLabel(status.state)).toBeNull();
  });

  it('isolates stored apply results per provider', () => {
    const store = useCloudKeyApplyStore.getState();
    store.setResult('OPENAI_API_KEY', { state: 'failed', message: 'rejected' });
    store.setResult('ANTHROPIC_API_KEY', { state: 'pending', message: 'starting' });

    expect(useCloudKeyApplyStore.getState().results).toEqual({
      OPENAI_API_KEY: { state: 'failed', message: 'rejected' },
      ANTHROPIC_API_KEY: { state: 'pending', message: 'starting' },
    });

    useCloudKeyApplyStore.getState().clearResult('OPENAI_API_KEY');

    expect(useCloudKeyApplyStore.getState().results).toEqual({
      ANTHROPIC_API_KEY: { state: 'pending', message: 'starting' },
    });
  });
});
