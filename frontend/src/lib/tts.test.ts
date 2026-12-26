import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./api', () => ({
  synthesizeSpeech: vi.fn(),
  fetchTtsHealth: vi.fn(),
}));

import { synthesizeSpeech, fetchTtsHealth } from './api';
import { useTtsStore, __resetTtsForTests, shouldAutoplayFinishedReply } from './tts';

const synth = vi.mocked(synthesizeSpeech);
const health = vi.mocked(fetchTtsHealth);

/** Minimal HTMLAudioElement stand-in; jsdom cannot decode or play real audio. */
class FakeAudio {
  static instances: FakeAudio[] = [];
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  src: string;
  paused = false;
  playCalls = 0;

  constructor(src: string) {
    this.src = src;
    FakeAudio.instances.push(this);
  }

  play(): Promise<void> {
    this.playCalls += 1;
    return Promise.resolve();
  }

  pause(): void {
    this.paused = true;
  }
}

class FakeUtterance {
  onstart: (() => void) | null = null;
  onend: (() => void) | null = null;
  onerror: ((event: { error: string }) => void) | null = null;
  voice: SpeechSynthesisVoice | null = null;

  constructor(readonly text: string) {}
}

const created: string[] = [];
const revoked: string[] = [];
let urlCounter = 0;

beforeEach(() => {
  vi.stubGlobal('Audio', FakeAudio as unknown as typeof Audio);
  vi.stubGlobal('window', undefined);
  vi.stubGlobal('speechSynthesis', undefined);
  vi.stubGlobal('SpeechSynthesisUtterance', undefined);
  vi.stubGlobal('URL', {
    createObjectURL: () => {
      const url = `blob:fake/${++urlCounter}`;
      created.push(url);
      return url;
    },
    revokeObjectURL: (url: string) => {
      revoked.push(url);
    },
  });

  synth.mockReset();
  health.mockReset();

  // Reset the store first: it tears down whatever the previous test left
  // playing, and that teardown revokes a URL. Clearing the ledgers afterwards
  // keeps that bookkeeping out of this test's assertions.
  __resetTtsForTests();
  FakeAudio.instances = [];
  created.length = 0;
  revoked.length = 0;
  urlCounter = 0;
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function installSystemSpeech() {
  const utterances: FakeUtterance[] = [];
  const engine = {
    speak: vi.fn((value: FakeUtterance) => utterances.push(value)),
    cancel: vi.fn(),
    getVoices: () => [{ lang: 'en-US', localService: true } as SpeechSynthesisVoice],
  };
  vi.stubGlobal('window', { speechSynthesis: engine as unknown as SpeechSynthesis });
  vi.stubGlobal('SpeechSynthesisUtterance', FakeUtterance as unknown as typeof SpeechSynthesisUtterance);
  return { engine, utterances };
}

describe('shared voice output', () => {
  it('plays one utterance and reports which message owns it', async () => {
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m1', 'Hallo');

    expect(FakeAudio.instances).toHaveLength(1);
    expect(FakeAudio.instances[0].playCalls).toBe(1);
    expect(useTtsStore.getState().state).toBe('speaking');
    expect(useTtsStore.getState().speakingId).toBe('m1');
  });

  it('starting a second message stops the first instead of overlapping it', async () => {
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m1', 'Erste');
    const first = FakeAudio.instances[0];

    await useTtsStore.getState().speak('m2', 'Zweite');

    expect(first.paused).toBe(true);
    expect(useTtsStore.getState().speakingId).toBe('m2');
    expect(revoked).toContain(created[0]);
  });

  it('aborts a synthesis that is superseded before it resolves', async () => {
    const pending = deferred<Blob>();
    synth.mockReturnValueOnce(pending.promise);
    synth.mockResolvedValueOnce(new Blob(['wav']));

    const firstCall = useTtsStore.getState().speak('m1', 'Erste');
    const signal = synth.mock.calls[0][1]?.signal as AbortSignal;
    expect(signal.aborted).toBe(false);

    await useTtsStore.getState().speak('m2', 'Zweite');
    expect(signal.aborted).toBe(true);

    // The stale response must not start playback or leak its blob URL.
    pending.resolve(new Blob(['stale']));
    await firstCall;

    expect(FakeAudio.instances).toHaveLength(1);
    expect(useTtsStore.getState().speakingId).toBe('m2');
  });

  it('stop() halts playback and revokes the blob URL', async () => {
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m1', 'Hallo');
    useTtsStore.getState().stop();

    expect(FakeAudio.instances[0].paused).toBe(true);
    expect(revoked).toEqual(created);
    expect(useTtsStore.getState().state).toBe('idle');
    expect(useTtsStore.getState().speakingId).toBeNull();
  });

  it('finishing playback leaves no error behind', async () => {
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m1', 'Hallo');
    const el = FakeAudio.instances[0];

    el.onended?.();
    // Clearing src fires a media error; the handler must already be detached.
    el.onerror?.();

    expect(useTtsStore.getState().error).toBeNull();
    expect(useTtsStore.getState().state).toBe('idle');
    expect(revoked).toEqual(created);
  });

  it('surfaces a synthesis failure', async () => {
    synth.mockRejectedValue(new Error('No text-to-speech backend available'));

    await useTtsStore.getState().speak('m1', 'Hallo');

    expect(useTtsStore.getState().error).toBe('No text-to-speech backend available');
    expect(useTtsStore.getState().errorId).toBe('m1');
    expect(useTtsStore.getState().state).toBe('idle');
  });

  it('uses the installed system voice when server synthesis fails', async () => {
    const { engine, utterances } = installSystemSpeech();
    synth.mockRejectedValue(new Error('Kokoro synthesis failed'));
    health.mockResolvedValue({ available: false });

    await useTtsStore.getState().ensureHealth();
    expect(useTtsStore.getState().available).toBe(true);

    const speaking = useTtsStore.getState().speak('m1', 'Hello there');
    await vi.waitFor(() => expect(utterances).toHaveLength(1));
    expect(engine.speak).toHaveBeenCalledTimes(1);
    expect(utterances[0].text).toBe('Hello there');
    expect(utterances[0].voice?.localService).toBe(true);

    utterances[0].onstart?.();
    expect(useTtsStore.getState().state).toBe('speaking');
    utterances[0].onend?.();
    await speaking;

    expect(useTtsStore.getState().state).toBe('idle');
    expect(useTtsStore.getState().error).toBeNull();
    expect(FakeAudio.instances).toHaveLength(0);
  });

  it('falls back when health is available but server synthesis fails', async () => {
    const { utterances } = installSystemSpeech();
    health.mockResolvedValue({ available: true, backend: 'kokoro' });
    synth.mockRejectedValue(new Error('Speech synthesis failed: 500'));

    await useTtsStore.getState().ensureHealth();
    expect(useTtsStore.getState().available).toBe(true);

    const speaking = useTtsStore.getState().speak('m1', 'English reply');
    await vi.waitFor(() => expect(utterances).toHaveLength(1));
    expect(utterances[0].text).toBe('English reply');

    utterances[0].onend?.();
    await speaking;
    expect(useTtsStore.getState().state).toBe('idle');
    expect(useTtsStore.getState().error).toBeNull();
  });

  it('does not use a non-local system voice', async () => {
    const { engine } = installSystemSpeech();
    engine.getVoices = () => [{ lang: 'en-US', localService: false } as SpeechSynthesisVoice];
    synth.mockRejectedValue(new Error('Server synthesis failed'));

    await useTtsStore.getState().speak('m1', 'Hello there');

    expect(engine.speak).not.toHaveBeenCalled();
    expect(useTtsStore.getState().error).toBe(
      'Server synthesis failed. Local system voice fallback failed: No installed local system voice is available',
    );
  });

  it('keeps server audio as the preferred voice output', async () => {
    const { engine } = installSystemSpeech();
    synth.mockResolvedValue(new Blob(['wav']));

    await useTtsStore.getState().speak('m1', 'Hello there');

    expect(FakeAudio.instances).toHaveLength(1);
    expect(engine.speak).not.toHaveBeenCalled();
  });

  it('reports both failures when the system voice fallback also fails', async () => {
    const { utterances } = installSystemSpeech();
    synth.mockRejectedValue(new Error('Server synthesis failed'));

    const speaking = useTtsStore.getState().speak('m1', 'Hello there');
    await vi.waitFor(() => expect(utterances).toHaveLength(1));
    utterances[0].onerror?.({ error: 'voice-unavailable' });
    await speaking;

    expect(useTtsStore.getState().error).toBe(
      'Server synthesis failed. Local system voice fallback failed: System speech failed: voice-unavailable',
    );
    expect(useTtsStore.getState().errorId).toBe('m1');
    expect(useTtsStore.getState().state).toBe('idle');
  });

  it('cancels system speech when the user stops reading', async () => {
    const { engine, utterances } = installSystemSpeech();
    synth.mockRejectedValue(new Error('Server synthesis failed'));

    const speaking = useTtsStore.getState().speak('m1', 'Hello there');
    await vi.waitFor(() => expect(utterances).toHaveLength(1));
    useTtsStore.getState().stop();
    await speaking;

    expect(engine.cancel).toHaveBeenCalledTimes(1);
    expect(useTtsStore.getState().state).toBe('idle');
    expect(useTtsStore.getState().error).toBeNull();
  });

  it('ignores empty text', async () => {
    await useTtsStore.getState().speak('m1', '   ');
    expect(synth).not.toHaveBeenCalled();
  });

  it('probes the backend once no matter how many callers ask', () => {
    health.mockResolvedValue({ available: true });

    useTtsStore.getState().ensureHealth();
    useTtsStore.getState().ensureHealth();
    useTtsStore.getState().ensureHealth();

    expect(health).toHaveBeenCalledTimes(1);
  });

  it('shares a pending health probe so autoplay can wait for model loading', async () => {
    const pending = deferred<{ available: boolean }>();
    health.mockReturnValue(pending.promise);

    const first = useTtsStore.getState().ensureHealth();
    const second = useTtsStore.getState().ensureHealth();
    expect(second).toBe(first);
    expect(health).toHaveBeenCalledTimes(1);

    pending.resolve({ available: true });
    await first;
    expect(useTtsStore.getState().available).toBe(true);
  });

  it('retries health after an unavailable response', async () => {
    health.mockResolvedValueOnce({ available: false });
    health.mockResolvedValueOnce({ available: true });

    await useTtsStore.getState().ensureHealth();
    expect(useTtsStore.getState().available).toBe(false);
    await useTtsStore.getState().ensureHealth();

    expect(health).toHaveBeenCalledTimes(2);
    expect(useTtsStore.getState().available).toBe(true);
  });

  it('retries health after a network error', async () => {
    health.mockRejectedValueOnce(new Error('offline'));
    health.mockResolvedValueOnce({ available: true });

    await useTtsStore.getState().ensureHealth();
    expect(useTtsStore.getState().available).toBe(false);
    await useTtsStore.getState().ensureHealth();

    expect(health).toHaveBeenCalledTimes(2);
    expect(useTtsStore.getState().available).toBe(true);
  });
});

describe('autoplay gating', () => {
  it('stays silent when a finished conversation is merely restored', () => {
    expect(
      shouldAutoplayFinishedReply(null, 'chat-1', false, { role: 'assistant', id: 'old' }, null),
    ).toBe(false);
  });

  it('speaks when a stream finishes', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-1', false, { role: 'assistant', id: 'fresh' }, null),
    ).toBe(true);
  });

  it('stays silent while the reply is still streaming', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-1', true, { role: 'assistant', id: 'fresh' }, null),
    ).toBe(false);
  });

  it('never repeats a message it already spoke', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-1', false, { role: 'assistant', id: 'fresh' }, 'fresh'),
    ).toBe(false);
  });

  it('ignores a trailing user message', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-1', false, { role: 'user', id: 'u1' }, null),
    ).toBe(false);
  });

  it('does not speak an old reply when the user switches conversations mid-stream', () => {
    expect(
      shouldAutoplayFinishedReply('chat-1', 'chat-2', true, { role: 'assistant', id: 'old' }, null),
    ).toBe(false);
  });
});
