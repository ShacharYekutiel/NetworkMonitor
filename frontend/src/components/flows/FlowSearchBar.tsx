// [1.10.0 search] The ONE search bar of the Flows page, AWS scope (architecture § 15.2.29): chips
// for the simple top-level conjuncts (✕ removes, click edits), "Add filter" (field list → value with
// autocomplete), the free expression (AND / OR / NOT / parentheses) with the server's error marked
// on the exact characters, ambiguous names offered as buttons, and autocomplete over everything for
// a typed word (`web` → web-1, web-2, Subnet web-a). The frontend never parses: every candidate
// expression is checked by GET /api/flows/search/filter?source=cloud before it is applied.
// [1.10.0 search, on-prem] `scope="device"`: the same bar for the on-prem flows (NetFlow / IPFIX /
// sFlow), with the device scope's fields, checks and suggestions (GET /api/flows/search/filter?source=device,
// /suggest) and its texts (`flows.search.*`, falling back to the shared `awsFlow.search.*`).
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { flowSearchApi, qkFlowSearch } from '../../api/endpointsFlowSearch';
import type {
  FilterError,
  FilterField,
  FilterInfo,
  FlowSearchScope,
  FlowSuggestItem,
} from '../../api/types';
import { DEVICE_FILTER_FIELDS, FILTER_FIELDS } from '../../api/types';
import {
  addTerms,
  compose,
  cpSlice,
  cpToUtf16,
  partsOf,
  quote,
  removeChip,
  replaceSpan,
  typedWord,
  type Chip,
  type Span,
} from '../../lib/flowFilter';
import { useDebounced } from '../alerts/ExistingProblems';
import { PlusIcon, SearchIcon, XIcon } from '../icons';
import { Button, cx, ErrorBox, Spinner } from '../ui';

/** The details of a `422 filter_invalid`, else null. */
export function filterErrors(e: unknown): FilterError[] | null {
  if (!isApiError(e) || e.code !== 'filter_invalid') return null;
  return (e.details ?? []) as unknown as FilterError[];
}

/** The fields a scope's bar offers (Add filter). */
export const fieldsOf = (scope: FlowSearchScope): readonly FilterField[] =>
  scope === 'device' ? DEVICE_FILTER_FIELDS : FILTER_FIELDS;

/**
 * A text of the scope: the device scope's own key (`flows.search.…`) first, else the shared AWS
 * scope key; the AWS scope reads its keys as before.
 */
export function scopeText(
  t: TFunction,
  scope: FlowSearchScope,
  cloudKey: string,
  deviceKey: string | null,
  opts?: Record<string, unknown>,
): string {
  const keys = scope === 'device' && deviceKey ? [deviceKey, cloudKey] : [cloudKey];
  return t(keys, opts ?? {});
}

/** A field's name or description in the scope's words. */
export function fieldText(
  t: TFunction,
  scope: FlowSearchScope,
  f: FilterField,
  part: 'name' | 'desc',
): string {
  return scopeText(
    t,
    scope,
    `awsFlow.search.fields.${f}.${part}`,
    `flows.search.fields.${f}.${part}`,
  );
}

/** The translated message of one filter error (by code; the server's English is the fallback). */
export function useFilterErrorText(scope: FlowSearchScope = 'cloud') {
  const { t } = useTranslation();
  return (e: FilterError): string => {
    const field = e.field ? fieldText(t, scope, e.field, 'name') : '';
    const keys =
      scope === 'device'
        ? [`flows.search.err.${e.code}`, `awsFlow.filter.err.${e.code}`]
        : [`awsFlow.filter.err.${e.code}`];
    const base = t(keys, {
      defaultValue: e.message,
      field,
      rule: e.field ? fieldText(t, scope, e.field, 'desc') : '',
      expected: (e.expected ?? []).join(', ') || '—',
      setting: e.setting ?? '',
    });
    const extra: string[] = [];
    if (e.code === 'unknown_field' && e.suggestion)
      extra.push(t('awsFlow.filter.err.didYouMean', { suggestion: e.suggestion }));
    if (e.hint === 'inventory') extra.push(t('awsFlow.filter.err.inventoryHint'));
    return [base, ...extra].join(' ');
  };
}

type Failed = { expr: string; errors: FilterError[]; other: unknown; spans: Span[] };

const SUGGEST_MS = 200;

const detailOf = (x: FlowSuggestItem) =>
  [x.id && x.id !== x.label ? x.id : null, x.detail].filter(Boolean).join(' · ');

/** One combobox list of suggestions (shared by the bar's input and the Add filter value input). */
function SuggestList({
  scope,
  id,
  items,
  active,
  onPick,
  truncated,
}: {
  scope: FlowSearchScope;
  id: string;
  items: FlowSuggestItem[];
  active: number;
  onPick: (x: FlowSuggestItem) => void;
  truncated: boolean;
}) {
  const { t } = useTranslation();
  return (
    <ul
      id={id}
      role="listbox"
      aria-label={t('awsFlow.search.suggestions')}
      className="absolute inset-x-0 top-full z-40 mt-1 max-h-72 overflow-auto rounded-md border border-line bg-surface py-1 text-sm shadow-card"
      data-testid="filter-suggest"
    >
      {items.map((x, i) => (
        <li
          key={`${x.field}:${x.value}`}
          id={`${id}-${i}`}
          role="option"
          aria-selected={i === active}
          data-suggest={`${x.field}=${x.value}`}
          title={[x.label, detailOf(x)].filter(Boolean).join(' · ')}
          className={cx(
            'flex cursor-pointer items-baseline gap-2 px-3 py-1.5',
            i === active && 'bg-chip',
          )}
          // mousedown: before the input's blur
          onMouseDown={(e) => {
            e.preventDefault();
            onPick(x);
          }}
        >
          <span className="shrink-0 text-xs text-ink-muted">
            {fieldText(t, scope, x.field, 'name')}
          </span>
          {/* the name keeps its width (only an absurdly long one is cut, at 70%); the id and
              detail take what is left and are the part that truncates (QA, 390 px RTL) */}
          <bdi
            dir="ltr"
            className="max-w-[70%] shrink-0 truncate font-medium"
            data-testid="suggest-label"
          >
            {x.label}
          </bdi>
          {(x.id && x.id !== x.label) || x.detail ? (
            <bdi
              dir="ltr"
              className="min-w-0 flex-1 truncate text-xs text-ink-muted"
              data-testid="suggest-detail"
            >
              {detailOf(x)}
            </bdi>
          ) : null}
        </li>
      ))}
      {truncated && (
        <li className="px-3 py-1 text-xs text-ink-muted">{t('awsFlow.search.truncated')}</li>
      )}
    </ul>
  );
}

/** Keyboard of a combobox: ↑ ↓ move, Enter picks the active item (else submits), Escape closes. */
function useCombo(items: FlowSuggestItem[], open: boolean) {
  const [active, setActive] = useState(-1);
  const count = items.length;
  useEffect(() => setActive(-1), [count, open]);
  const onKey = (
    e: KeyboardEvent<HTMLInputElement>,
    pick: (x: FlowSuggestItem) => void,
    submit: () => void,
    close: () => void,
  ) => {
    if (e.key === 'ArrowDown' && open && count) {
      e.preventDefault();
      setActive((a) => (a + 1) % count);
    } else if (e.key === 'ArrowUp' && open && count) {
      e.preventDefault();
      setActive((a) => (a <= 0 ? count - 1 : a - 1));
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (open && active >= 0 && items[active]) pick(items[active]);
      else submit();
    } else if (e.key === 'Escape' && open) {
      e.preventDefault();
      close();
    }
  };
  return { active, onKey };
}

function useSuggest(
  scope: FlowSearchScope,
  field: FilterField | 'any',
  word: string | null,
  enabled: boolean,
) {
  const q = useDebounced(word, SUGGEST_MS);
  const query = { field, q: q ?? '', limit: 20 };
  const s = useQuery({
    queryKey: qkFlowSearch.suggest(scope, query),
    queryFn: () => flowSearchApi(scope).suggest(query),
    enabled: enabled && q !== null && q === word,
    staleTime: 30_000,
  });
  return s.data && enabled && q === word ? s.data : undefined;
}

/** "Add filter": the field list, then the value with autocomplete for that field. */
function AddFilter({
  scope,
  onAdd,
}: {
  scope: FlowSearchScope;
  onAdd: (f: FilterField, v: string, not: boolean, label?: string) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [field, setField] = useState<FilterField | null>(null);
  const [value, setValue] = useState('');
  const [not, setNot] = useState(false);
  const [listOpen, setListOpen] = useState(true);
  const ref = useRef<HTMLDivElement>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const panelId = useId();
  const listId = useId();
  const sugg = useSuggest(scope, field ?? 'any', value.trim(), open && !!field);
  const items = sugg?.items ?? [];
  const combo = useCombo(items, listOpen && items.length > 0);
  const close = () => {
    setOpen(false);
    setField(null);
    setValue('');
    setNot(false);
    btn.current?.focus();
  };
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) close();
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  });
  useEffect(() => {
    if (open && !field) ref.current?.querySelector<HTMLButtonElement>('[data-field]')?.focus();
    if (open && field) ref.current?.querySelector<HTMLInputElement>('input[type="text"]')?.focus();
  }, [open, field]);
  const add = (v: string, label?: string) => {
    if (!field || !v.trim()) return;
    onAdd(field, v.trim(), not, label);
    close();
  };
  return (
    <div ref={ref} className="relative">
      <Button
        ref={btn}
        size="sm"
        onClick={() => (open ? close() : setOpen(true))}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        data-testid="filter-add"
      >
        <PlusIcon size={12} /> {t('awsFlow.search.add')}
      </Button>
      {open && (
        <div
          id={panelId}
          role="dialog"
          aria-label={t('awsFlow.search.add')}
          className="absolute start-0 top-full z-40 mt-1 w-[22rem] max-w-[calc(100vw-2rem)] rounded-md border border-line bg-surface p-2 shadow-card"
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation();
              close();
            }
          }}
          data-testid="filter-add-panel"
        >
          {!field ? (
            <ul className="max-h-80 overflow-auto" aria-label={t('awsFlow.search.pickField')}>
              {fieldsOf(scope).map((f) => (
                <li key={f}>
                  <button
                    type="button"
                    data-field={f}
                    className="w-full rounded px-2 py-1.5 text-start hover:bg-chip focus:bg-chip focus:outline-none"
                    onClick={() => setField(f)}
                    onKeyDown={(e) => {
                      if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
                      e.preventDefault();
                      const all = Array.from(
                        ref.current?.querySelectorAll<HTMLButtonElement>('[data-field]') ?? [],
                      );
                      const i = all.indexOf(e.currentTarget);
                      all[(i + (e.key === 'ArrowDown' ? 1 : all.length - 1)) % all.length]?.focus();
                    }}
                  >
                    <span className="block text-sm font-medium">
                      {fieldText(t, scope, f, 'name')}{' '}
                      <bdi dir="ltr" className="font-mono text-xs text-ink-muted">
                        {f}
                      </bdi>
                    </span>
                    <span className="block text-xs text-ink-muted">
                      {fieldText(t, scope, f, 'desc')}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <form
              className="space-y-2"
              onSubmit={(e) => {
                e.preventDefault();
                add(value);
              }}
            >
              <div className="flex items-center justify-between gap-2 text-sm">
                <span className="font-medium">
                  {fieldText(t, scope, field, 'name')}{' '}
                  <bdi dir="ltr" className="font-mono text-xs text-ink-muted">
                    {field}
                  </bdi>
                </span>
                <button
                  type="button"
                  className="text-xs text-accent-ink hover:underline"
                  onClick={() => setField(null)}
                >
                  {t('awsFlow.search.otherField')}
                </button>
              </div>
              <div className="relative">
                <input
                  type="text"
                  role="combobox"
                  aria-expanded={listOpen && items.length > 0}
                  aria-controls={listId}
                  aria-autocomplete="list"
                  aria-activedescendant={
                    combo.active >= 0 ? `${listId}-${combo.active}` : undefined
                  }
                  aria-label={t('awsFlow.search.valueOf', {
                    field: fieldText(t, scope, field, 'name'),
                  })}
                  placeholder={fieldText(t, scope, field, 'desc')}
                  className="w-full rounded-md border border-line bg-surface px-2 py-1.5 text-sm"
                  dir="ltr"
                  value={value}
                  onChange={(e) => {
                    setValue(e.target.value);
                    setListOpen(true);
                  }}
                  onKeyDown={(e) =>
                    combo.onKey(
                      e,
                      (x) => add(x.value, x.label),
                      () => add(value),
                      () => setListOpen(false),
                    )
                  }
                  data-testid="filter-add-value"
                />
                {listOpen && items.length > 0 && (
                  <SuggestList
                    scope={scope}
                    id={listId}
                    items={items}
                    active={combo.active}
                    truncated={!!sugg?.truncated}
                    onPick={(x) => add(x.value, x.label)}
                  />
                )}
              </div>
              <div className="flex items-center justify-between gap-2">
                <label className="inline-flex items-center gap-1.5 text-sm">
                  <input type="checkbox" checked={not} onChange={(e) => setNot(e.target.checked)} />
                  {t('awsFlow.search.exclude')}
                </label>
                <Button type="submit" size="sm" variant="primary" disabled={!value.trim()}>
                  {t('awsFlow.search.addShort')}
                </Button>
              </div>
            </form>
          )}
        </div>
      )}
    </div>
  );
}

function chipText(c: Chip, labels: Record<string, string>): string {
  const vals = c.values.map((v, i) => c.labels[i] ?? labels[v] ?? v);
  const body =
    c.op === 'in' ? `${c.field} IN (${vals.join(', ')})` : `${c.field} = ${vals[0] ?? ''}`;
  return c.negated ? `NOT ${body}` : body;
}

/** The submitted expression with `[start, end)` marked (code points). */
function Marked({ expr, e }: { expr: string; e: FilterError }) {
  const before = cpSlice(expr, 0, e.start);
  const bad = cpSlice(expr, e.start, e.end);
  const after = cpSlice(expr, e.end, Number.MAX_SAFE_INTEGER);
  return (
    <code
      dir="ltr"
      className="block whitespace-pre-wrap break-all font-mono text-xs"
      data-testid="filter-error-expr"
    >
      {before}
      <mark
        className="rounded-sm bg-status-down-soft text-status-down underline decoration-wavy"
        data-testid="filter-error-mark"
      >
        {bad || ' '}
      </mark>
      {after}
    </code>
  );
}

export function FlowSearchBar({
  scope = 'cloud',
  q,
  info,
  infoError,
  onApply,
  actions,
  below,
}: {
  /** [1.10.0 search, on-prem] which flows: AWS (default) or the on-prem device scope */
  scope?: FlowSearchScope;
  /** the applied expression (the URL's `q`) */
  q: string;
  /** the server's analysis of `q` */
  info: FilterInfo | undefined;
  infoError: unknown;
  onApply: (expr: string) => void;
  /** Action control, saved filters, copy link, export */
  actions?: ReactNode;
  /** under the bar (the limits link) */
  below?: ReactNode;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const errText = useFilterErrorText(scope);
  const [draft, setDraft] = useState<string | null>(null);
  const [editing, setEditing] = useState<number | null>(null);
  const [failed, setFailed] = useState<Failed | null>(null);
  const [busy, setBusy] = useState(false);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [listOpen, setListOpen] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const listId = useId();
  const parts = partsOf(q, info);
  const text = draft ?? parts.text;
  const word = draft !== null && editing === null ? typedWord(draft) : null;
  const sugg = useSuggest(scope, 'any', word, listOpen && word !== null);
  const items = sugg?.items ?? [];
  const combo = useCombo(items, listOpen && items.length > 0);

  // a new applied expression (a link, a click in a table, back / forward) resets the editing
  useEffect(() => {
    setDraft(null);
    setEditing(null);
    setFailed(null);
  }, [q]);

  const urlErrors = filterErrors(infoError);
  const shown: Failed | null =
    failed ??
    (urlErrors
      ? { expr: q, errors: urlErrors, other: null, spans: [] }
      : infoError
        ? { expr: q, errors: [], other: infoError, spans: [] }
        : null);

  const apply = async (expr: string, spans: Span[] = []) => {
    const e = expr.trim();
    setListOpen(false);
    if (e === q.trim()) {
      setDraft(null);
      setEditing(null);
      setFailed(null);
      return;
    }
    if (!e) {
      onApply('');
      return;
    }
    setBusy(true);
    try {
      await qc.fetchQuery({
        queryKey: qkFlowSearch.filterCheck(scope, e),
        queryFn: () => flowSearchApi(scope).filterCheck(e),
        staleTime: 30_000,
      });
      setFailed(null);
      onApply(e);
    } catch (err) {
      const errors = filterErrors(err) ?? [];
      setFailed({ expr: e, errors, other: errors.length ? null : err, spans });
      // the first error inside the text: select exactly those characters in the input
      const first = errors[0];
      const span =
        first &&
        spans.find((s) => s.kind === 'text' && first.start >= s.start && first.start <= s.end);
      if (span && input.current) {
        const local = cpSlice(e, span.start, span.end);
        const a = cpToUtf16(local, first.start - span.start);
        const b = cpToUtf16(local, Math.min(first.end, span.end) - span.start);
        input.current.focus();
        input.current.setSelectionRange(a, Math.max(a, b));
      }
    } finally {
      setBusy(false);
    }
  };

  const chipsKept = () => parts.chips.filter((_, i) => i !== editing).map((c) => c.src);
  const submitText = () => {
    const r = compose(chipsKept(), text);
    void apply(r.expr, r.spans);
  };
  const pickSuggestion = (x: FlowSuggestItem) => {
    setLabels((l) => ({ ...l, [x.value]: x.label }));
    // the typed word was the whole text: it is replaced by the chosen chip
    const r = compose([...chipsKept(), `${x.field} = ${quote(x.value)}`], '');
    void apply(r.expr, r.spans);
  };
  const editChip = (i: number) => {
    const c = parts.chips[i];
    setEditing(i);
    setDraft(parts.text ? `${parts.text} AND ${c.src}` : c.src);
    setFailed(null);
    setTimeout(() => input.current?.focus(), 0);
  };
  const err = shown?.errors[0];

  return (
    <section
      className="rounded-xl bg-surface p-3 shadow-card"
      aria-label={scopeText(t, scope, 'awsFlow.search.label', 'flows.search.label')}
      data-testid="flow-search"
      data-scope={scope}
    >
      <div className="flex flex-wrap items-center gap-2">
        <ul className="contents" aria-label={t('awsFlow.search.chips')}>
          {parts.chips.map((c, i) =>
            i === editing ? null : (
              <li
                key={`${i}:${c.src}`}
                className={cx(
                  'inline-flex h-7 max-w-full items-center gap-1 rounded-full border ps-2.5 pe-1 text-[13px]',
                  c.negated
                    ? 'border-status-down/40 bg-status-down-soft text-status-down'
                    : 'border-line bg-chip text-ink',
                )}
                data-chip={c.src}
                title={c.values.join(', ')}
              >
                <button
                  type="button"
                  className="min-w-0 truncate font-mono text-xs"
                  dir="ltr"
                  onClick={() => editChip(i)}
                  aria-label={t('awsFlow.search.editChip', { term: chipText(c, labels) })}
                >
                  {chipText(c, labels)}
                </button>
                <button
                  type="button"
                  className="grid h-5 w-5 place-items-center rounded-full hover:bg-surface"
                  onClick={() => {
                    const r = removeChip(q, info, i);
                    void apply(r);
                  }}
                  aria-label={t('awsFlow.search.removeChip', { term: chipText(c, labels) })}
                  data-testid="chip-remove"
                >
                  <XIcon size={10} />
                </button>
              </li>
            ),
          )}
        </ul>
        <div className="relative min-w-[14rem] flex-1">
          <SearchIcon
            size={14}
            className="pointer-events-none absolute start-2.5 top-1/2 -translate-y-1/2 text-ink-subtle"
          />
          <input
            ref={input}
            type="text"
            role="combobox"
            aria-expanded={listOpen && items.length > 0}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={combo.active >= 0 ? `${listId}-${combo.active}` : undefined}
            aria-label={scopeText(t, scope, 'awsFlow.search.label', 'flows.search.label')}
            aria-invalid={!!shown}
            aria-describedby={shown ? `${listId}-err` : undefined}
            placeholder={scopeText(
              t,
              scope,
              'awsFlow.search.placeholder',
              'flows.search.placeholder',
            )}
            dir="ltr"
            spellCheck={false}
            autoComplete="off"
            className={cx(
              'h-9 w-full rounded-md border bg-surface pe-2 ps-8 font-mono text-[13px]',
              shown ? 'border-status-down' : 'border-line',
            )}
            value={text}
            onChange={(e) => {
              setDraft(e.target.value);
              setFailed(null);
              setListOpen(true);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Backspace' && !text && editing === null && parts.chips.length) {
                e.preventDefault();
                void apply(removeChip(q, info, parts.chips.length - 1));
                return;
              }
              if (
                e.key === 'Escape' &&
                !(listOpen && items.length) &&
                (draft !== null || editing !== null)
              ) {
                e.preventDefault();
                setDraft(null);
                setEditing(null);
                setFailed(null);
                return;
              }
              combo.onKey(e, pickSuggestion, submitText, () => setListOpen(false));
            }}
            onBlur={() => {
              setListOpen(false);
              if (draft !== null && draft.trim() !== parts.text.trim()) submitText();
            }}
            data-testid="filter-input"
          />
          {listOpen && items.length > 0 && (
            <SuggestList
              scope={scope}
              id={listId}
              items={items}
              active={combo.active}
              truncated={!!sugg?.truncated}
              onPick={pickSuggestion}
            />
          )}
        </div>
        {busy && <Spinner className="h-4 w-4" />}
        <AddFilter
          scope={scope}
          onAdd={(f, v, not, label) => {
            if (label) setLabels((l) => ({ ...l, [v]: label }));
            void apply(addTerms(q, info, [[f, v]], not));
          }}
        />
        {q && (
          <Button
            size="sm"
            variant="ghost"
            onClick={() => void apply('')}
            data-testid="filter-clear"
          >
            {t('awsFlow.search.clear')}
          </Button>
        )}
        {actions}
      </div>
      {shown && (
        <div
          id={`${listId}-err`}
          role="alert"
          className="mt-2 space-y-1.5 text-sm"
          data-testid="filter-error"
        >
          {err && <Marked expr={shown.expr} e={err} />}
          <ul className="space-y-1">
            {shown.errors.map((x, i) => (
              <li key={i} data-code={x.code} className="text-status-down">
                {errText(x)}
                {x.code === 'ambiguous_name' && x.candidates?.length ? (
                  <span className="mt-1 flex flex-wrap gap-1.5" data-testid="filter-candidates">
                    {x.candidates.map((c) => (
                      <Button
                        key={c.id}
                        size="sm"
                        onClick={() => {
                          if (c.name) setLabels((l) => ({ ...l, [c.id]: c.name as string }));
                          void apply(replaceSpan(shown.expr, x.start, x.end, quote(c.id)));
                        }}
                        title={[c.name, c.account_id, c.region, c.vpc_id]
                          .filter(Boolean)
                          .join(' · ')}
                      >
                        {t('awsFlow.search.useId', { id: c.id })}
                        {c.name ? ` (${c.name})` : ''}
                      </Button>
                    ))}
                  </span>
                ) : null}
              </li>
            ))}
          </ul>
          {shown.other ? <ErrorBox error={shown.other} /> : null}
        </div>
      )}
      {info?.warnings.length ? (
        <ul className="mt-2 text-xs text-status-warning" data-testid="filter-warnings">
          {info.warnings.map((w, i) => (
            <li key={i}>
              {scopeText(t, scope, `awsFlow.filter.warn.${w.code}`, `flows.search.warn.${w.code}`, {
                term: cpSlice(q, w.start, w.end),
                defaultValue: w.message,
              })}
            </li>
          ))}
        </ul>
      ) : null}
      {below}
    </section>
  );
}
