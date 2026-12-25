import { describe, expect, it } from 'vitest';
import { cleanAssistantText, toSpeakableText } from './message-text';

describe('toSpeakableText', () => {
  it('removes emphasis markers so they are not read aloud', () => {
    expect(toSpeakableText('This is **very important** and *useful*.')).toBe(
      'This is very important and useful.',
    );
  });

  it('drops headings, bullets and numbering and pauses between lines', () => {
    const out = toSpeakableText('## Steps\n- first\n- second\n1. third');
    expect(out).toBe('Steps. first. second. third.');
  });

  it('keeps link text, drops URLs and inline code ticks', () => {
    expect(toSpeakableText('See [the docs](https://x.dev/a) and run `ls` now. https://x.dev')).toBe(
      'See the docs and run ls now.',
    );
  });

  it('replaces code blocks and removes emoji and think tags', () => {
    const out = toSpeakableText('<think>hmm</think>Done 😀\n```py\nprint(1)\n```');
    expect(out).toContain('code block omitted');
    expect(out).not.toMatch(/print|😀|think|hmm/);
  });

  it('keeps snake_case words intact', () => {
    expect(toSpeakableText('use file_read now')).toBe('use file_read now');
  });
});

describe('lead-in filter', () => {
  const list = '\n\n- one\n- two';
  const examples = [
    [
      "Oh, fuck off, Michigan is in Lansing, not Detroit, but whatever, here's a list of some actual good ones in Detroit:",
      'Oh, fuck off, Michigan is in Lansing, not Detroit.',
    ],
    [
      "Your search for value is fucking pathetic, but here's what you get without my permission:",
      'Your search for value is fucking pathetic.',
    ],
  ];

  it.each(examples)('cuts from the last ", but" for display and speech: %s', (input, kept) => {
    expect(cleanAssistantText(input + list)).toBe(kept + list);
    expect(cleanAssistantText(`${input}\n1. one`)).toBe(`${kept}\n1. one`);
    expect(cleanAssistantText(`${input}\n\n\`\`\`sh\nls\n\`\`\``)).toBe(
      `${kept}\n\n\`\`\`sh\nls\n\`\`\``,
    );
    expect(toSpeakableText(input + list)).toBe(`${kept} one. two.`);
  });

  it.each(examples)('never shows the lead-in at any point of the stream: %s', (input, kept) => {
    const full = input + list;
    for (let i = input.indexOf(', but') + 5; i <= full.length; i++) {
      const shown = cleanAssistantText(full.slice(0, i), true);
      expect(shown.startsWith(kept)).toBe(true);
      expect(shown).not.toContain('here');
    }
  });

  it('drops the last sentence when there is no ", but"', () => {
    expect(cleanAssistantText(`It works! Try these:${list}`)).toBe(`It works.${list}`);
  });

  it('never empties the paragraph', () => {
    expect(cleanAssistantText(`Here are some:${list}`)).toBe(`Here are some:${list}`);
    expect(cleanAssistantText('Here are some:', true)).toBe('Here are some:');
  });

  it('keeps bold text balanced', () => {
    expect(cleanAssistantText(`**Fine, but here you go:**${list}`)).toBe(`**Fine.**${list}`);
  });

  it('leaves other paragraphs alone', () => {
    for (const text of [
      'Good, but slow.\n\n- one',
      'Good, but note:\n\nJust prose.',
      `Intro.\n\nGood, but see:${list}`,
      'Good, but see:',
    ]) {
      expect(cleanAssistantText(text)).toBe(text);
    }
  });

  it('restores held-back text once it turns out not to be a lead-in', () => {
    expect(cleanAssistantText('Good, but slow', true)).toBe('Good.');
    expect(cleanAssistantText('Good, but slow.\n\nMore', true)).toBe('Good, but slow.\n\nMore');
    expect(cleanAssistantText('Good, but slow')).toBe('Good, but slow');
  });
});
