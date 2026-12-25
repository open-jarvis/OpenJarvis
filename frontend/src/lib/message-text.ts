/** Text helpers shared between the message renderer and voice output. */

/** Remove <think> reasoning blocks so they are neither shown nor spoken. */
export function stripThinkTags(text: string): string {
  let cleaned = text.replace(/<think>[\s\S]*?<\/think>\s*/gi, '');
  cleaned = cleaned.replace(/^[\s\S]*?<\/think>\s*/i, '');
  return cleaned.trim();
}

const LIST_OR_CODE = /^(?: {0,3}(?:[-*+•]|\d{1,9}[.)])[ \t]+\S| {0,3}(?:```|~~~)| {4,}\S|\t\s*\S)/;
// A list marker or fence whose remaining characters have not streamed in yet.
const PARTIAL_LIST_OR_CODE = /^\s*(?:[-*+•]|\d{1,9}[.)]?|`{1,2}|~{1,2})?\s*$/;
const NOT_A_PARAGRAPH = /^(?: {0,3}(?:[-*+•]|\d{1,9}[.)])[ \t]| {0,3}(?:```|~~~|>|\|))/;
const SENTENCE_BREAK =
  /(?<!\b(?:Mr|Mrs|Ms|Dr|St|vs|e\.g|i\.e))[.!?…]+["'”’)*_]*\s+(?!\p{Ll})/gu;

/** The paragraph without its lead-in, or null when nothing would be left. */
function dropLeadIn(paragraph: string): string | null {
  let cut = [...paragraph.matchAll(/,\s+but\b/gi)].pop()?.index;
  if (cut === undefined) {
    const lastBreak = [...paragraph.matchAll(SENTENCE_BREAK)].pop();
    if (lastBreak) cut = lastBreak.index + lastBreak[0].length;
  }
  if (cut === undefined) return null;

  const kept = paragraph.slice(0, cut).trimEnd();
  if (!/[\p{L}\p{N}]/u.test(kept)) return null;
  // End with exactly one period, inside any closing quote or emphasis marker.
  const [, body, closers] = /^([\s\S]*?)[\s.!?…,;:]*(["'”’)*_]*)$/.exec(kept)!;
  // Close bold text that the cut left open.
  const openBold = (kept.match(/\*\*/g)?.length ?? 0) % 2 === 1;
  return `${body}.${closers}${openBold ? '**' : ''}`;
}

/**
 * Remove the lead-in ("..., but here's a list:") from a first paragraph that ends with a colon
 * and is followed by a list or code block. While `streaming`, a possible lead-in is held back
 * until the next block shows whether it is one, so it never flashes up and disappears.
 */
export function stripLeadIn(text: string, streaming = false): string {
  // Headings may precede the first paragraph.
  const start = /^(?:\s*#{1,6}[ \t][^\n]*(?:\n|$))*\s*/.exec(text)![0].length;
  const rest = text.slice(start);
  if (!rest || NOT_A_PARAGRAPH.test(rest)) return text;

  // The paragraph ends at a blank line or where a list or fence interrupts it.
  const end = /\r?\n(?=[ \t]*\r?\n| {0,3}(?:[-*+•]|1[.)])[ \t]+\S| {0,3}(?:```|~~~))/.exec(rest);
  const paragraph = (end ? rest.slice(0, end.index) : rest).trimEnd();
  const after = end ? rest.slice(end.index) : '';
  const next = after.replace(/^(?:[ \t]*\r?\n)+/, '');

  const endsWithColon = /:[*_]*$/.test(paragraph);
  const isLeadIn = endsWithColon && LIST_OR_CODE.test(next);
  const undecided =
    streaming && (!end || (endsWithColon && PARTIAL_LIST_OR_CODE.test(next)));
  if (!isLeadIn && !undecided) return text;

  const kept = dropLeadIn(paragraph);
  return kept === null ? text : text.slice(0, start) + kept + after;
}

/** An assistant reply as it should be shown. */
export function cleanAssistantText(text: string, streaming = false): string {
  return stripLeadIn(stripThinkTags(text), streaming);
}

/**
 * Turn a (usually markdown) answer into text that sounds right when read aloud: no emphasis
 * markers, heading hashes, list bullets, link syntax, bare URLs or emoji, code blocks replaced
 * by a short note, and a pause after lines that lack final punctuation.
 */
export function toSpeakableText(text: string): string {
  let t = cleanAssistantText(text);
  t = t.replace(/```[\s\S]*?```/g, ' (code block omitted). ');
  t = t.replace(/`([^`]*)`/g, '$1');
  t = t.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1');
  t = t.replace(/https?:\/\/\S+/g, '');
  t = t.replace(/^\s{0,3}#{1,6}\s*/gm, '');
  t = t.replace(/^\s*(?:[-*•]|\d+[.)])\s+/gm, '');
  t = t.replace(/\*{1,3}|~~/g, '');
  t = t.replace(/(?<![\p{L}\p{N}])_+|_+(?![\p{L}\p{N}])/gu, '');
  t = t.replace(/[\p{Extended_Pictographic}️‍]/gu, '');
  const lines = t
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  // Only separate multiple lines; a single line is spoken as written.
  const sentences =
    lines.length > 1 ? lines.map((l) => (/[.!?:;]$/.test(l) ? l : `${l}.`)) : lines;
  return sentences.join(' ').replace(/\s{2,}/g, ' ').trim();
}
