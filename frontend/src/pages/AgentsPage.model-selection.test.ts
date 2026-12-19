import { describe, expect, it, vi } from 'vitest';

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));

import { resolveWizardModel } from './AgentsPage';

describe('resolveWizardModel', () => {
  const localModels = [
    { id: 'bonsai-2-27b' },
    { id: 'qwen3.5:4b' },
  ];

  it('preserves an explicit user model selection over an async recommendation', () => {
    expect(
      resolveWizardModel('bonsai-2-27b', '01-ai/yi-large', localModels, 'qwen3.5:4b'),
    ).toBe('bonsai-2-27b');
  });

  it('prefers the active selectedModel when available in models', () => {
    expect(
      resolveWizardModel('', '01-ai/yi-large', localModels, 'bonsai-2-27b'),
    ).toBe('bonsai-2-27b');
  });

  it('ignores a recommended model that is not in the available models list', () => {
    expect(
      resolveWizardModel('', '01-ai/yi-large', localModels, ''),
    ).toBe('bonsai-2-27b');
  });

  it('uses the recommended model when it is available and no model is selected', () => {
    expect(
      resolveWizardModel('', 'qwen3.5:4b', localModels, ''),
    ).toBe('qwen3.5:4b');
  });

  it('falls back to recommended model before the models list has loaded', () => {
    expect(
      resolveWizardModel('', '01-ai/yi-large', [], ''),
    ).toBe('01-ai/yi-large');
  });

  it('returns empty string when no models or recommendation are available', () => {
    expect(resolveWizardModel('', '', [], '')).toBe('');
  });
});
