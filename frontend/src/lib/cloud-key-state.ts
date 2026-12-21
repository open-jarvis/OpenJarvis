import { create } from 'zustand';
import type { CloudKeyApplyState, CloudKeySaveResult, SetupStatus } from './api';

export const CLOUD_KEY_STARTING_MESSAGE =
  'Saved in secure storage, but the API server is still starting. Restart OpenJarvis if the key is not picked up.';
export const CLOUD_KEY_RESTART_MESSAGE =
  'Saved in secure storage, but the current API server was not started by this app. Restart OpenJarvis to apply cloud keys.';
export const CLOUD_KEY_UNVERIFIED_MESSAGE =
  'Saved in secure storage, but the app could not verify that the API server accepted it. Restart OpenJarvis to apply cloud keys.';
export const CLOUD_KEY_PENDING_MESSAGE =
  'Saved in secure storage, but it has not been applied to the running API server yet.';
export const CLOUD_KEY_FAILED_MESSAGE =
  'Saved in secure storage, but the API server did not accept it. Restart OpenJarvis to apply cloud keys.';

export type CloudKeyDisplayState = 'unconfigured' | CloudKeyApplyState;

export interface CloudKeyDisplayStatus {
  state: CloudKeyDisplayState;
  message: string | null;
}

export type CloudKeyStatusTone = 'success' | 'warning' | 'error' | 'tertiary';

function statusFromSetup(setup: SetupStatus | null): CloudKeyDisplayStatus {
  if (!setup) {
    return { state: 'pending', message: CLOUD_KEY_UNVERIFIED_MESSAGE };
  }
  if (!setup.server_ready) {
    return { state: 'pending', message: CLOUD_KEY_STARTING_MESSAGE };
  }
  if (!setup.backend_owned) {
    return { state: 'pending', message: CLOUD_KEY_RESTART_MESSAGE };
  }
  return { state: 'applied', message: null };
}

export function resolveCloudKeyStatus(
  hasKey: boolean,
  setup: SetupStatus | null,
  result?: CloudKeySaveResult | null,
): CloudKeyDisplayStatus {
  if (!hasKey) {
    return { state: 'unconfigured', message: null };
  }
  if (result?.state === 'failed') {
    return { state: 'failed', message: result.message || CLOUD_KEY_FAILED_MESSAGE };
  }
  if (result?.state === 'pending') {
    return { state: 'pending', message: result.message || CLOUD_KEY_PENDING_MESSAGE };
  }
  if (result?.state === 'applied') {
    if (setup && (!setup.server_ready || !setup.backend_owned)) {
      return statusFromSetup(setup);
    }
    return { state: 'applied', message: null };
  }
  return statusFromSetup(setup);
}

export function cloudKeyStatusLabel(state: CloudKeyDisplayState): string | null {
  if (state === 'applied') return 'Connected';
  if (state === 'pending') return 'Pending';
  if (state === 'failed') return 'Failed';
  return null;
}

export function cloudKeySavedPlaceholder(state: CloudKeyDisplayState): string {
  if (state === 'pending') return 'Saved - apply pending';
  if (state === 'failed') return 'Saved - apply failed';
  return 'Saved in secure storage';
}

export function cloudKeyStatusTone(state: CloudKeyDisplayState): CloudKeyStatusTone {
  if (state === 'applied') return 'success';
  if (state === 'pending') return 'warning';
  if (state === 'failed') return 'error';
  return 'tertiary';
}

interface CloudKeyApplyStore {
  results: Record<string, CloudKeySaveResult>;
  setResult: (keyName: string, result: CloudKeySaveResult) => void;
  clearResult: (keyName: string) => void;
  reset: () => void;
}

export const useCloudKeyApplyStore = create<CloudKeyApplyStore>((set) => ({
  results: {},
  setResult: (keyName, result) =>
    set((state) => ({
      results: { ...state.results, [keyName]: result },
    })),
  clearResult: (keyName) =>
    set((state) => {
      const results = { ...state.results };
      delete results[keyName];
      return { results };
    }),
  reset: () => set({ results: {} }),
}));
