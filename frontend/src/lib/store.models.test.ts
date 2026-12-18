import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ModelInfo } from '../types';

class MemoryStorage {
  private store = new Map<string, string>();

  getItem(key: string): string | null {
    return this.store.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    this.store.set(key, String(value));
  }
}

const model = (id: string): ModelInfo => ({
  id,
  object: 'model',
  created: 0,
  owned_by: 'openjarvis',
});

beforeEach(() => {
  vi.resetModules();
  (globalThis as unknown as { localStorage: MemoryStorage }).localStorage =
    new MemoryStorage();
});

afterEach(() => {
  (globalThis as unknown as { localStorage?: MemoryStorage }).localStorage =
    undefined;
});

describe('setModels', () => {
  it('does not select an embedding-only model', async () => {
    const { useAppStore } = await import('./store');

    useAppStore.getState().setModels([model('nomic-embed-text')]);

    expect(useAppStore.getState().selectedModel).toBe('');
  });

  it('clears a missing selection when no chat fallback exists', async () => {
    const { useAppStore } = await import('./store');
    useAppStore.getState().setSelectedModel('deleted-chat-model');

    useAppStore.getState().setModels([model('nomic-embed-text')]);

    expect(useAppStore.getState().selectedModel).toBe('');
  });

  it('replaces an embedding selection with an available chat model', async () => {
    const { useAppStore } = await import('./store');
    useAppStore.getState().setSelectedModel('all-minilm:latest');

    useAppStore.getState().setModels([
      model('all-minilm:latest'),
      model('qwen3.5:4b'),
    ]);

    expect(useAppStore.getState().selectedModel).toBe('qwen3.5:4b');
  });
});

describe('selected model persistence', () => {
  it('restores the selected model after a store reload', async () => {
    const first = await import('./store');
    first.useAppStore.getState().setSelectedModel('qwen3.5:2b');

    vi.resetModules();
    const second = await import('./store');

    expect(second.useAppStore.getState().selectedModel).toBe('qwen3.5:2b');
  });

  it('keeps the persisted model when it is still available', async () => {
    const first = await import('./store');
    first.useAppStore.getState().setSelectedModel('qwen3.5:2b');

    vi.resetModules();
    const second = await import('./store');
    second.useAppStore
      .getState()
      .setModels([model('qwen3.5:4b'), model('qwen3.5:2b')]);

    expect(second.useAppStore.getState().selectedModel).toBe('qwen3.5:2b');
  });

  it('falls back and persists when the stored model disappears', async () => {
    const first = await import('./store');
    first.useAppStore.getState().setSelectedModel('removed-model');

    vi.resetModules();
    const second = await import('./store');
    second.useAppStore.getState().setModels([model('qwen3.5:4b')]);

    expect(second.useAppStore.getState().selectedModel).toBe('qwen3.5:4b');
    expect(second.useAppStore.getState().settings.defaultModel).toBe(
      'qwen3.5:4b',
    );
  });
});
