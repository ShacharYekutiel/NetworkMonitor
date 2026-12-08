// [infra-S3] S3-F6: the `object_list` template parameter, pure (architecture § IT.8.5a, api.md
// § [infra-S3] IT.8.5a rows). The form keeps a list as JSON text of string rows inside the params
// form's values (one text per field, as ParamsForm keeps every other parameter); the body turns each
// row into a typed object. The item id (`item_key` field) is stable (`^[a-z][a-z0-9_]{0,23}$`),
// unique, proposed as a slug of the first text field; the effective cap is
// min(`max_items`, setting `infra_param_list_max_items`).
import { isApiError } from '../../../api/client';
import type { ObjectListField, TemplateParam } from '../../../api/infra';

export const LIST_SETTING = 'infra_param_list_max_items';
export const LIST_SETTING_DEFAULT = 64;
export const ITEM_ID_RE = /^[a-z][a-z0-9_]{0,23}$/;
export const ITEM_ID_MAX = 24;

/** One row of the editor: each field as text (booleans "true" / "false", lists one per line). */
export type ObjectRow = Record<string, string>;
export type ItemError = 'required' | 'number' | 'range' | 'id' | 'duplicate' | 'too_long';

const text = (v: unknown): string =>
  v === null || v === undefined ? '' : Array.isArray(v) ? v.join('\n') : String(v);

export function isObjectList(p: TemplateParam): boolean {
  return p.type === 'object_list';
}

/** The rows kept in the form's text (a broken text reads as no rows). */
export function rowsOf(t: string | undefined): ObjectRow[] {
  if (!t) return [];
  try {
    const v: unknown = JSON.parse(t);
    return Array.isArray(v) ? (v as ObjectRow[]) : [];
  } catch {
    return [];
  }
}
export const rowsText = (rows: ObjectRow[]) => JSON.stringify(rows);

/** A stored / default value (array of objects) as the form's rows. */
export function rowsFromValue(fields: ObjectListField[], v: unknown): ObjectRow[] {
  if (!Array.isArray(v)) return [];
  return v.map((item) => {
    const o = (item ?? {}) as Record<string, unknown>;
    return Object.fromEntries(fields.map((f) => [f.key, text(o[f.key] ?? '')]));
  });
}

/** A new row with the fields' defaults. */
export function newRow(fields: ObjectListField[]): ObjectRow {
  return Object.fromEntries(
    fields.map((f) => [
      f.key,
      f.type === 'boolean' ? (f.default === true ? 'true' : 'false') : text(f.default),
    ]),
  );
}

/** The typed item of a row; an empty optional field is left out (the field's default applies). */
export function itemOf(fields: ObjectListField[], r: ObjectRow): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const f of fields) {
    const raw = (r[f.key] ?? '').trim();
    if (f.type === 'boolean') out[f.key] = raw === 'true';
    else if (raw === '') continue;
    else if (f.type === 'integer' || f.type === 'number') out[f.key] = Number(raw);
    else if (f.type === 'string_list')
      out[f.key] = raw
        .split('\n')
        .map((x) => x.trim())
        .filter(Boolean);
    else out[f.key] = raw;
  }
  return out;
}

export function itemsBody(p: TemplateParam, t: string | undefined): Record<string, unknown>[] {
  return rowsOf(t).map((r) => itemOf(p.fields ?? [], r));
}

/** The effective cap: min(the file's `max_items`, the setting). */
export function listCap(p: TemplateParam, setting: number | null | undefined): number {
  const s = typeof setting === 'number' ? setting : LIST_SETTING_DEFAULT;
  return p.max_items != null ? Math.min(p.max_items, s) : s;
}

/** A slug for an item id from a text ("CPU queue" → "cpu_queue"), unique among `taken`. */
export function proposeId(source: string, taken: string[]): string {
  let s = source
    .toLowerCase()
    .normalize('NFKD')
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^[^a-z]+/, '')
    .replace(/_+$/, '')
    .slice(0, ITEM_ID_MAX);
  if (!s) s = 'item';
  if (!taken.includes(s)) return s;
  for (let i = 2; ; i++) {
    const suffix = `_${i}`;
    const c = s.slice(0, ITEM_ID_MAX - suffix.length) + suffix;
    if (!taken.includes(c)) return c;
  }
}

/** The text field the id is proposed from: the first string field that is not the id. */
export function proposalSource(p: TemplateParam): string | null {
  return (p.fields ?? []).find((f) => f.type === 'string' && f.key !== p.item_key)?.key ?? null;
}

/**
 * A row edited: when the proposal source changed and the id was empty or still the previous
 * proposal, the id follows the new proposal.
 */
export function editRow(
  p: TemplateParam,
  rows: ObjectRow[],
  index: number,
  field: string,
  value: string,
): ObjectRow[] {
  const src = proposalSource(p);
  const idKey = p.item_key;
  const old = rows[index];
  const next = { ...old, [field]: value };
  if (idKey && src && field === src) {
    const taken = rows.filter((_, i) => i !== index).map((r) => r[idKey] ?? '');
    const before = old[src] ? proposeId(old[src], taken) : '';
    if (!old[idKey] || old[idKey] === before)
      next[idKey] = value.trim() ? proposeId(value, taken) : '';
  }
  return rows.map((r, i) => (i === index ? next : r));
}

/** Moves a row up (-1) or down (+1). */
export function moveRow(rows: ObjectRow[], index: number, by: -1 | 1): ObjectRow[] {
  const j = index + by;
  if (j < 0 || j >= rows.length) return rows;
  const out = [...rows];
  [out[index], out[j]] = [out[j], out[index]];
  return out;
}

/** Per row and field, what blocks saving; `cap` when there are more rows than allowed. */
export function listErrors(
  p: TemplateParam,
  rows: ObjectRow[],
  cap: number,
): { items: Record<number, Record<string, ItemError>>; cap: boolean } {
  const items: Record<number, Record<string, ItemError>> = {};
  const idKey = p.item_key;
  const ids = rows.map((r) => (idKey ? (r[idKey] ?? '').trim() : ''));
  rows.forEach((r, i) => {
    const e: Record<string, ItemError> = {};
    for (const f of p.fields ?? []) {
      const raw = (r[f.key] ?? '').trim();
      if (f.type === 'boolean') continue;
      if (raw === '') {
        if (f.required || f.key === idKey) e[f.key] = 'required';
        continue;
      }
      if (f.key === idKey) {
        if (!ITEM_ID_RE.test(raw)) e[f.key] = 'id';
        else if (ids.indexOf(raw) !== i) e[f.key] = 'duplicate';
        continue;
      }
      if (f.type === 'integer' || f.type === 'number') {
        const n = Number(raw);
        if (!Number.isFinite(n) || (f.type === 'integer' && !Number.isInteger(n)))
          e[f.key] = 'number';
        else if ((f.min != null && n < f.min) || (f.max != null && n > f.max)) e[f.key] = 'range';
      } else if (f.type === 'string' && f.max_len != null && raw.length > f.max_len)
        e[f.key] = 'too_long';
    }
    if (Object.keys(e).length) items[i] = e;
  });
  return { items, cap: rows.length > cap };
}

export function hasListErrors(
  p: TemplateParam,
  t: string | undefined,
  cap: number,
  /** [infra-S7] a template's extra item checks (ObjectListParam `extras.rowErrors`) */
  rowErrors?: (r: ObjectRow) => Record<string, string>,
): boolean {
  const rows = rowsOf(t);
  const e = listErrors(p, rows, cap);
  return (
    e.cap ||
    Object.keys(e.items).length > 0 ||
    (!!rowErrors && rows.some((r) => Object.keys(rowErrors(r)).length > 0))
  );
}

/**
 * The server's 422 for one list: messages per `<index>.<field>` (`["body","params",key,i,field]`)
 * and the cap detail (`{loc: ["body","params",key], cap, setting}`).
 */
export function serverListErrors(
  e: unknown,
  key: string,
): {
  items: Record<string, string>;
  cap: { cap: number; setting: string } | null;
  list: string | null;
} {
  const out = {
    items: {} as Record<string, string>,
    cap: null as { cap: number; setting: string } | null,
    list: null as string | null,
  };
  if (!isApiError(e) || !e.details) return out;
  for (const d of e.details as {
    loc?: unknown[];
    msg?: string;
    cap?: number;
    setting?: string;
  }[]) {
    const loc = d.loc;
    if (!Array.isArray(loc) || loc[0] !== 'body' || loc[1] !== 'params' || loc[2] !== key) continue;
    if (typeof loc[3] === 'number' && typeof loc[4] === 'string')
      out.items[`${loc[3]}.${loc[4]}`] = d.msg ?? e.message;
    else if (typeof d.cap === 'number')
      out.cap = { cap: d.cap, setting: d.setting ?? LIST_SETTING };
    else if (loc.length === 3) out.list = d.msg ?? e.message;
  }
  return out;
}

/** Item ids of each `object_list` param in `before` that are gone in `after`. */
export function removedItems(
  params: TemplateParam[],
  before: Record<string, unknown>,
  after: Record<string, unknown>,
): { key: string; ids: string[] }[] {
  const out: { key: string; ids: string[] }[] = [];
  for (const p of params) {
    if (!isObjectList(p) || !p.item_key) continue;
    const ids = (v: unknown) =>
      Array.isArray(v)
        ? v.map((x) => String((x as Record<string, unknown>)?.[p.item_key!] ?? ''))
        : [];
    const now = new Set(ids(after[p.key]));
    const gone = ids(before[p.key]).filter((x) => x && !now.has(x));
    if (gone.length) out.push({ key: p.key, ids: gone });
  }
  return out;
}
