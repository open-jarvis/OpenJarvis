import { afterEach, describe, expect, it, vi } from 'vitest';

class MemoryStorage {
  private values = new Map<string, string>();

  getItem(key: string): string | null {
    return this.values.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    this.values.set(key, value);
  }

  removeItem(key: string): void {
    this.values.delete(key);
  }

  clear(): void {
    this.values.clear();
  }
}

async function loadStore(matchesDesktop: boolean) {
  vi.resetModules();
  vi.stubGlobal('localStorage', new MemoryStorage());
  vi.stubGlobal('window', {
    matchMedia: vi.fn().mockImplementation((query: string) => ({
      matches: query.includes('768') ? matchesDesktop : false,
      media: query,
    })),
  });
  const { useAppStore } = await import('./store');
  return useAppStore;
}

describe('responsive panel defaults', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('defaults side panels closed on mobile', async () => {
    const useAppStore = await loadStore(false);
    expect(useAppStore.getState().sidebarOpen).toBe(false);
    expect(useAppStore.getState().systemPanelOpen).toBe(false);
  });

  it('defaults side panels open on desktop', async () => {
    const useAppStore = await loadStore(true);
    expect(useAppStore.getState().sidebarOpen).toBe(true);
    expect(useAppStore.getState().systemPanelOpen).toBe(true);
  });
});
