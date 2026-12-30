// [1.10.0 search] Pure model of the Flows search bar (architecture § 15.2.29): the applied
// expression ↔ chips + free text, quoting, adding a value from a table (click / Alt-click), the
// error positions (the server counts Unicode code points, the input UTF-16 units), the page URL
// and the saved filters. The frontend never parses the language: what is simple and where each
// conjunct starts comes from the server's FilterInfo (GET /api/flows/search/filter?source=cloud).
import type {
  CloudAction,
  FilterField,
  FilterInfo,
  FilterTerm,
  FlowSearchScope,
  SavedFlowFilter,
} from '../api/types';
import { CLOUD_ACTIONS, FILTER_FIELDS } from '../api/types';
import { FLOW_PRESETS, presetMs, type FlowPreset } from './flows';

// --- code points ↔ UTF-16 ------------------------------------------------------------------------

/** The UTF-16 index of code point `cp` of `s` (clamped to the end). */
export function cpToUtf16(s: string, cp: number): number {
  let i = 0;
  for (let n = 0; n < cp && i < s.length; n += 1) {
    const c = s.codePointAt(i) ?? 0;
    i += c > 0xffff ? 2 : 1;
  }
  return i;
}

/** The code point index of UTF-16 index `i` of `s`. */
export function utf16ToCp(s: string, i: number): number {
  return Array.from(s.slice(0, i)).length;
}

/** `s[start, end)` in code points. */
export function cpSlice(s: string, start: number, end: number): string {
  return s.slice(cpToUtf16(s, start), cpToUtf16(s, end));
}

export function cpLength(s: string): number {
  return Array.from(s).length;
}

// --- quoting and terms ---------------------------------------------------------------------------

const KEYWORDS = new Set(['and', 'or', 'not', 'in']);
/** A WORD is a run of characters other than whitespace and `( ) , = ! " '` (architecture § 15.2.25). */
const NOT_WORD = /[\s(),=!"']/u;

/** A value as the language reads it: a bare WORD when it is one, else a quoted string. */
export function quote(v: string): string {
  if (v !== '' && !NOT_WORD.test(v) && !KEYWORDS.has(v.toLowerCase())) return v;
  // no newline inside a quoted value: a value from a table never has one
  const s = v.replace(/[\r\n]+/g, ' ');
  return `"${s.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
}

export type PickTerm = readonly [FilterField, string];

/** `field = value` (`NOT field = value`); several terms: each one, or `NOT (a AND b)` excluded. */
export function termExpr(terms: readonly PickTerm[], negated = false): string[] {
  const one = (f: FilterField, v: string) => `${f} = ${quote(v)}`;
  if (!negated) return terms.map(([f, v]) => one(f, v));
  if (terms.length === 1) return [`NOT ${one(terms[0][0], terms[0][1])}`];
  return [`NOT (${terms.map(([f, v]) => one(f, v)).join(' AND ')})`];
}

/** True when the text could hold a top-level OR (wrapped in parentheses before an AND). */
const mayHaveOr = (s: string) => /(^|[\s)"'])or([\s("']|$)/i.test(s);
const wrap = (s: string) => (mayHaveOr(s) ? `(${s})` : s);

// --- chips + text ↔ expression -------------------------------------------------------------------

export type Chip = {
  /** the conjunct as written in the applied expression */
  src: string;
  field: FilterField;
  op: '=' | 'in';
  negated: boolean;
  values: string[];
  /** names of resolved ids (server), else null */
  labels: (string | null)[];
};

export type BarParts = { chips: Chip[]; text: string };

/**
 * The chips (simple top-level conjuncts) and the text (everything else, as written) of the applied
 * expression `q`; without the server's analysis of exactly `q` everything is text.
 */
export function partsOf(q: string, info: FilterInfo | null | undefined): BarParts {
  if (!q.trim()) return { chips: [], text: '' };
  if (!info || info.expr !== q) return { chips: [], text: q };
  const chips: Chip[] = [];
  const rest: string[] = [];
  for (const c of info.conjuncts) {
    const src = cpSlice(q, c.start, c.end).trim();
    if (isChip(c)) {
      chips.push({
        src,
        field: c.field,
        op: c.op,
        negated: c.negated,
        values: c.values,
        labels: c.labels,
      });
    } else rest.push(src);
  }
  return {
    chips,
    text: rest.length === 1 ? rest[0] : rest.map(wrap).join(' AND '),
  };
}

function isChip(c: FilterTerm): c is FilterTerm & { field: FilterField; op: '=' | 'in' } {
  return c.simple && c.field !== null && c.op !== null;
}

export type Span = { kind: 'chip' | 'text'; index: number; start: number; end: number };

/**
 * The applied expression of chips + text: `chip AND chip AND (text)`; `spans` say where each part
 * is in it (code points), so a server error can be shown on the part it belongs to.
 */
export function compose(chips: readonly string[], text: string): { expr: string; spans: Span[] } {
  const parts: { kind: Span['kind']; index: number; src: string }[] = chips
    .map((src, index) => ({ kind: 'chip' as const, index, src: src.trim() }))
    .filter((p) => p.src);
  const t = text.trim();
  if (t) parts.push({ kind: 'text', index: 0, src: t });
  const spans: Span[] = [];
  let expr = '';
  for (const p of parts) {
    if (expr) expr += ' AND ';
    const wrapped = parts.length > 1 && p.kind === 'text' ? wrap(p.src) : p.src;
    const offset = wrapped === p.src ? 0 : 1;
    const start = cpLength(expr) + offset;
    spans.push({ kind: p.kind, index: p.index, start, end: start + cpLength(p.src) });
    expr += wrapped;
  }
  return { expr, spans };
}

const sameTerm = (c: Chip, field: FilterField, value: string) =>
  c.field === field && c.op === '=' && c.values.length === 1 && c.values[0] === value;

/**
 * The expression after adding `field = value` (or `NOT …`). A chip of the same value is kept once:
 * the same sign is a no-op, the opposite sign replaces it (click then Alt-click excludes it).
 */
export function addTerms(
  q: string,
  info: FilterInfo | null | undefined,
  terms: readonly PickTerm[],
  negated = false,
): string {
  const add = termExpr(terms, negated);
  if (!q.trim()) return compose(add, '').expr;
  if (!info || info.expr !== q) return `${wrap(q)} AND ${add.join(' AND ')}`;
  const { chips, text } = partsOf(q, info);
  let keep = chips;
  const extra: string[] = [];
  if (terms.length === 1) {
    const [f, v] = terms[0];
    const same = chips.find((c) => sameTerm(c, f, v));
    if (same && same.negated === negated) return q;
    keep = chips.filter((c) => !sameTerm(c, f, v));
    extra.push(...add);
  } else extra.push(...add);
  return compose([...keep.map((c) => c.src), ...extra], text).expr;
}

/** The expression without chip `index`. */
export function removeChip(q: string, info: FilterInfo | null | undefined, index: number): string {
  const { chips, text } = partsOf(q, info);
  return compose(
    chips.filter((_, i) => i !== index).map((c) => c.src),
    text,
  ).expr;
}

/** The expression with the free text replaced. */
export function withText(q: string, info: FilterInfo | null | undefined, text: string): string {
  const { chips } = partsOf(q, info);
  return compose(
    chips.map((c) => c.src),
    text,
  ).expr;
}

/** The text with `[start, end)` (code points) replaced by `by` (an ambiguous name → its id). */
export function replaceSpan(s: string, start: number, end: number, by: string): string {
  return s.slice(0, cpToUtf16(s, start)) + by + s.slice(cpToUtf16(s, end));
}

/** The expression pins `action` (the Action control then sends `all`). */
export function hasActionTerm(q: string): boolean {
  return /(^|[\s(])action\s*(=|!=|not\s|in[\s(])/i.test(q);
}

/** A single word being typed (offered to the autocomplete), else null. */
export function typedWord(s: string): string | null {
  const t = s.trim();
  return t && !/[\s(),=!"']/.test(t) && !KEYWORDS.has(t.toLowerCase()) ? t : null;
}

export const isFilterField = (v: string): v is FilterField =>
  (FILTER_FIELDS as readonly string[]).includes(v);

// --- the page URL (api.md "URL of the Flows page") ------------------------------------------------

export type FlowRangeKey = FlowPreset | 'custom';
export const FLOW_RANGES: readonly FlowRangeKey[] = [...FLOW_PRESETS, 'custom'];

export type FlowUrl = {
  scope: 'cloud' | 'device' | null;
  q: string;
  range: FlowRangeKey | null;
  since: string | null;
  until: string | null;
  action: CloudAction | null;
  sym: boolean;
  rr: 'in' | 'out' | null;
  tab: string | null;
};

const isoOk = (v: string | null): v is string => !!v && !Number.isNaN(Date.parse(v));

/** The search state of `/flows?…` (anything that does not fit reads as not set). */
export function readFlowUrl(p: URLSearchParams): FlowUrl {
  const pick = <T extends string>(v: string | null, all: readonly T[]): T | null =>
    v !== null && (all as readonly string[]).includes(v) ? (v as T) : null;
  let range = pick(p.get('range'), FLOW_RANGES);
  const since = p.get('since');
  const until = p.get('until');
  const custom = range === 'custom' && isoOk(since) && isoOk(until) && since < until;
  if (range === 'custom' && !custom) range = null;
  return {
    scope: pick(p.get('scope'), ['cloud', 'device'] as const),
    q: p.get('q') ?? '',
    range,
    since: custom ? since : null,
    until: custom ? until : null,
    action: pick(p.get('action'), CLOUD_ACTIONS),
    sym: p.get('sym') === '1',
    rr: pick(p.get('rr'), ['in', 'out'] as const),
    tab: p.get('tab'),
  };
}

/** `p` with `patch` applied (null / '' / false removes a parameter; custom only with its range). */
export function writeFlowUrl(p: URLSearchParams, patch: Partial<FlowUrl>): URLSearchParams {
  const cur = readFlowUrl(p);
  const n = { ...cur, ...patch };
  const out = new URLSearchParams();
  if (n.scope) out.set('scope', n.scope);
  if (n.tab) out.set('tab', n.tab);
  if (n.q.trim()) out.set('q', n.q);
  if (n.range) out.set('range', n.range);
  if (n.range === 'custom' && n.since && n.until) {
    out.set('since', n.since);
    out.set('until', n.until);
  } else if (n.range === 'custom') out.delete('range');
  if (n.action) out.set('action', n.action);
  if (n.sym) out.set('sym', '1');
  if (n.rr) out.set('rr', n.rr);
  return out;
}

/** The range of the page: a preset anchored to `minuteMs`, or the custom one. */
export function rangeOf(
  u: Pick<FlowUrl, 'range' | 'since' | 'until'>,
  minuteMs: number,
  fallback: FlowPreset = '1h',
): { since: string; until: string; ms: number } {
  if (u.range === 'custom' && u.since && u.until) {
    const since = new Date(u.since).toISOString();
    const until = new Date(u.until).toISOString();
    return { since, until, ms: Date.parse(until) - Date.parse(since) };
  }
  const preset = u.range && u.range !== 'custom' ? u.range : fallback;
  const until = Math.floor(minuteMs / 60_000) * 60_000;
  const ms = presetMs(preset);
  return { since: new Date(until - ms).toISOString(), until: new Date(until).toISOString(), ms };
}

/** ISO ↔ the value of an `<input type="datetime-local">` (local time, minutes). */
export function toLocalInput(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
export function fromLocalInput(v: string): string | null {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(v)) return null;
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

// --- saved filters (account preference `flows_saved_filters`) ------------------------------------

export const SAVED_FILTERS_MAX = 25;
export const SAVED_NAME_MAX = 64;
export const SAVED_EXPR_MAX = 1000;
/** The whole preferences object, JSON-encoded as the server measures it (api.md [prefs]). */
export const PREFS_MAX_BYTES = 32 * 1024;

export function normalizeSavedFilters(v: unknown): SavedFlowFilter[] | undefined {
  if (!Array.isArray(v)) return undefined;
  return v
    .filter(
      (x): x is SavedFlowFilter =>
        !!x &&
        typeof x === 'object' &&
        typeof (x as SavedFlowFilter).name === 'string' &&
        typeof (x as SavedFlowFilter).expr === 'string',
    )
    .map((x) =>
      // [1.10.0 search, on-prem] the scope marker is kept; an entry without one is the AWS scope's
      x.scope === 'device' || x.scope === 'cloud'
        ? { name: x.name, expr: x.expr, scope: x.scope }
        : { name: x.name, expr: x.expr },
    );
}

/** [1.10.0 search, on-prem] The scope a saved filter belongs to (none: the AWS scope). */
export const savedScope = (x: SavedFlowFilter): FlowSearchScope => x.scope ?? 'cloud';

/**
 * The size of `v` as the server counts it: `json.dumps(v, separators=(",", ":"))`, which writes
 * every non-ASCII UTF-16 unit as a six-character `\uXXXX` escape.
 */
export function serverJsonSize(v: unknown): number {
  const s = JSON.stringify(v) ?? '';
  let n = 0;
  for (let i = 0; i < s.length; i += 1) n += s.charCodeAt(i) < 0x80 ? 1 : 6;
  return n;
}

export type SaveFilterError =
  | { code: 'name' }
  | { code: 'duplicate' }
  | { code: 'expr' }
  | { code: 'count'; max: number }
  | { code: 'size'; max: number; size: number };

/**
 * The list after saving `{name, expr}` (in place of the entry named `replacing`: a rename or a
 * new expression), or why it cannot be saved (a name already used by another entry is refused). Nothing is ever dropped or cut to fit: a list that would not
 * fit the 32 KiB preferences is refused with the limit named. [1.10.0 search, on-prem] One shared
 * list: names are unique within a `scope`, and the entries of the other scope are kept as they are.
 */
export function saveFilter(
  list: readonly SavedFlowFilter[],
  entry: SavedFlowFilter,
  prefs: Record<string, unknown> | undefined,
  replacing: string | null = null,
  scope: FlowSearchScope = 'cloud',
): { list: SavedFlowFilter[] } | { error: SaveFilterError } {
  const name = entry.name.trim();
  const expr = entry.expr.trim();
  if (!name || cpLength(name) > SAVED_NAME_MAX) return { error: { code: 'name' } };
  if (!expr || cpLength(expr) > SAVED_EXPR_MAX) return { error: { code: 'expr' } };
  const lower = name.toLowerCase();
  const old = replacing?.toLowerCase() ?? null;
  const mine = (x: SavedFlowFilter) => savedScope(x) === scope;
  if (list.some((x) => mine(x) && x.name.toLowerCase() === lower && x.name.toLowerCase() !== old))
    return { error: { code: 'duplicate' } };
  const next = list.filter((x) => !(mine(x) && x.name.toLowerCase() === (old ?? lower)));
  const at = old === null ? -1 : list.findIndex((x) => mine(x) && x.name.toLowerCase() === old);
  // the AWS scope's entries keep their shape ({name, expr}); the device scope's carry the marker
  const item: SavedFlowFilter = scope === 'device' ? { name, expr, scope } : { name, expr };
  if (at >= 0) next.splice(Math.min(at, next.length), 0, item);
  else next.push(item);
  if (next.length > SAVED_FILTERS_MAX) return { error: { code: 'count', max: SAVED_FILTERS_MAX } };
  const size = serverJsonSize({ ...(prefs ?? {}), flows_saved_filters: next });
  if (size > PREFS_MAX_BYTES) return { error: { code: 'size', max: PREFS_MAX_BYTES, size } };
  return { list: next };
}
