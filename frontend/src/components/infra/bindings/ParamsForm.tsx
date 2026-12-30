// [infra-F0] F0-F1: the template's parameters as a form (data-model § `params[]`): one labelled field
// per parameter with the control of its type (number with its range, text, one-per-line list, a
// select for an enum, a switch for a boolean), the default pre-filled, required marked, the help
// text under it, and the backend's 422 messages (`loc: ["body","params","<key>"]`) on the field.
// [infra-S7] `binding_list`: binding ids of one template, picked from `GET /api/bindings?template=`
// (BindingListField); `extras`: a template's additions to a param (a list's editor parts, a part
// shown after the field — e.g. the SharePoint farm's live content-database count).
import { useState, type ComponentType } from 'react';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import type { TemplateParam } from '../../../api/infra';
import { useInfraT } from '../../../i18n/infra';
import { l10n } from '../../dash/widgetUtil';
import { isWordUnit, unitText } from '../unitText';
import { Checkbox, Field, Input, Select } from '../../ui';
import {
  hasListErrors,
  isObjectList,
  itemsBody,
  listCap,
  rowsFromValue,
  rowsOf,
  rowsText,
} from './objectList';
import { ObjectListParam, type ListExtras } from './ObjectListParam';
import {
  BINDING_LIST_MAX_DEFAULT,
  BindingListField,
  bindingIdsOf,
} from '../params/BindingListField';

/** The form's text state per key (booleans as "true" / "false"). */
export type ParamValues = Record<string, string>;

/** [infra-S7] A template's additions, per param key. */
export type ParamExtras = Record<
  string,
  {
    /** `object_list`: the list editor's additions */
    list?: ListExtras;
    /** shown right after the field, with every value of the form */
    After?: ComponentType<{ values: ParamValues }>;
  }
>;

const text = (v: unknown): string =>
  v === null || v === undefined ? '' : Array.isArray(v) ? v.join('\n') : String(v);

export function initialParamValues(params: TemplateParam[]): ParamValues {
  return Object.fromEntries(
    params.map((p) => [
      p.key,
      // [infra-S3] a list of objects is kept as the JSON text of its rows
      isObjectList(p) ? rowsText(rowsFromValue(p.fields ?? [], p.default)) : text(p.default),
    ]),
  );
}

/** [infra-S3] The form values of stored params (an existing binding's), defaults for the rest. */
export function paramValuesOf(
  params: TemplateParam[],
  stored: Record<string, unknown>,
): ParamValues {
  return Object.fromEntries(
    params.map((p) => {
      const v = p.key in stored ? stored[p.key] : p.default;
      return [p.key, isObjectList(p) ? rowsText(rowsFromValue(p.fields ?? [], v)) : text(v)];
    }),
  );
}

/** Typed values for the request; an empty optional field is left out (the template default applies). */
export function paramsBody(params: TemplateParam[], v: ParamValues): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const p of params) {
    const raw = (v[p.key] ?? '').trim();
    if (isObjectList(p)) out[p.key] = itemsBody(p, v[p.key]);
    // [infra-S7] binding ids, always sent (an empty list clears it)
    else if (p.type === 'binding_list') out[p.key] = bindingIdsOf(v[p.key]);
    else if (p.type === 'boolean') out[p.key] = raw === 'true';
    else if (raw === '') continue;
    else if (p.type === 'integer' || p.type === 'number') out[p.key] = Number(raw);
    else if (p.type === 'string_list')
      out[p.key] = raw
        .split('\n')
        .map((x) => x.trim())
        .filter(Boolean);
    else out[p.key] = raw;
  }
  return out;
}

/** `required` with no default: the user must give a value (else the default applies). */
export const needsValue = (p: TemplateParam) =>
  !!p.required && (p.default === undefined || p.default === null || p.default === '');

/** One value per chip; Enter (or a comma) adds the typed value. Stored as lines. */
function TagsInput({
  value,
  onChange,
  max,
  label,
}: {
  value: string;
  onChange: (v: string) => void;
  max: number;
  label: string;
}) {
  const ti = useInfraT();
  const [draft, setDraft] = useState('');
  const tags = value
    .split('\n')
    .map((x) => x.trim())
    .filter(Boolean);
  const add = () => {
    const v = draft.trim().replace(/,$/, '');
    if (v && !tags.includes(v) && tags.length < max) onChange([...tags, v].join('\n'));
    setDraft('');
  };
  return (
    <div className="grid gap-1.5" data-testid="param-tags">
      {tags.length > 0 && (
        <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0">
          {tags.map((x) => (
            <li
              key={x}
              className="inline-flex items-center gap-1 rounded-full bg-chip py-0.5 pe-1 ps-2.5 text-[13px]"
            >
              <bdi dir="ltr">{x}</bdi>
              <button
                type="button"
                aria-label={ti('f0.bind.tagRemove', { value: x })}
                onClick={() => onChange(tags.filter((y) => y !== x).join('\n'))}
                className="inline-flex h-6 w-6 items-center justify-center rounded-full text-ink-muted hover:bg-surface hover:text-ink"
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
      <Input
        dir="ltr"
        aria-label={label}
        value={draft}
        placeholder={ti('f0.bind.tagsHint')}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ',') {
            e.preventDefault();
            add();
          }
        }}
        onBlur={add}
        className="max-w-xs"
      />
    </div>
  );
}

/** Client-side checks (the server's messages win when it answers). */
export function paramErrors(
  params: TemplateParam[],
  v: ParamValues,
  listSetting?: number | null,
  /** [infra-S7] a template's extra item checks */
  extras?: ParamExtras,
): Record<string, 'required' | 'number' | 'range' | 'items'> {
  const out: Record<string, 'required' | 'number' | 'range' | 'items'> = {};
  for (const p of params) {
    const raw = (v[p.key] ?? '').trim();
    if (p.type === 'boolean') continue;
    // [infra-S7] at most `max_items` bindings (BindingListField says it)
    if (p.type === 'binding_list') {
      const n = bindingIdsOf(v[p.key]).length;
      if (n > (p.max_items ?? BINDING_LIST_MAX_DEFAULT)) out[p.key] = 'items';
      else if (needsValue(p) && n === 0) out[p.key] = 'required';
      continue;
    }
    // [infra-S3] a list of objects: its own per-item checks (shown by ObjectListParam)
    if (isObjectList(p)) {
      if (hasListErrors(p, v[p.key], listCap(p, listSetting), extras?.[p.key]?.list?.rowErrors))
        out[p.key] = 'items';
      else if (needsValue(p) && rowsOf(v[p.key]).length === 0) out[p.key] = 'required';
      continue;
    }
    if (raw === '') {
      if (needsValue(p)) out[p.key] = 'required';
      continue;
    }
    if (p.type === 'integer' || p.type === 'number') {
      const n = Number(raw);
      if (!Number.isFinite(n) || (p.type === 'integer' && !Number.isInteger(n)))
        out[p.key] = 'number';
      else if ((p.min != null && n < p.min) || (p.max != null && n > p.max)) out[p.key] = 'range';
    }
  }
  return out;
}

/** The backend's 422 detail for a param, by key. */
export function serverParamErrors(e: unknown): Record<string, string> {
  if (!isApiError(e) || !e.details) return {};
  const out: Record<string, string> = {};
  for (const d of e.details as { loc?: unknown[]; msg?: string }[]) {
    // [infra-S3] item errors (`[…, key, index, field]`) and the list cap are shown by the list itself
    if (
      Array.isArray(d.loc) &&
      d.loc[0] === 'body' &&
      d.loc[1] === 'params' &&
      typeof d.loc[2] === 'string' &&
      d.loc.length === 3 &&
      !('cap' in d)
    )
      out[d.loc[2]] = d.msg ?? e.message;
  }
  return out;
}

export function ParamsForm({
  params,
  values,
  onChange,
  serverErrors,
  error,
  extras,
}: {
  params: TemplateParam[];
  values: ParamValues;
  onChange: (v: ParamValues) => void;
  serverErrors: Record<string, string>;
  /** [infra-S3] the last request's error: item errors and the cap of a list */
  error?: unknown;
  /** [infra-S7] a template's additions, per param key */
  extras?: ParamExtras;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const lang = i18n.language;
  const local = paramErrors(params, values);
  const set = (k: string, x: string) => onChange({ ...values, [k]: x });
  if (!params.length)
    return <p className="m-0 text-sm text-ink-muted">{ti('f0.bind.paramsNone')}</p>;
  return (
    <fieldset className="m-0 grid gap-3 border-0 p-0" data-testid="bind-params">
      <legend className="mb-1 p-0 text-[13px] font-semibold text-ink-muted">
        {ti('f0.bind.params')}
      </legend>
      {params.map((p) => {
        const label = l10n(p.label, lang) || p.key;
        const help = p.help ? l10n(p.help, lang) : '';
        const range =
          (p.type === 'integer' || p.type === 'number') && (p.min != null || p.max != null)
            ? ti('f0.bind.range', { min: p.min ?? '…', max: p.max ?? '…' })
            : '';
        const err =
          serverErrors[p.key] ??
          (local[p.key]
            ? ti(`f0.bind.paramErr.${local[p.key]}`, { min: p.min ?? '…', max: p.max ?? '…' })
            : undefined);
        const hint = [help, range].filter(Boolean).join(' · ') || undefined;
        const id = `param-${p.key}`;
        const After = extras?.[p.key]?.After;
        const after = After ? <After values={values} /> : null;
        if (isObjectList(p))
          return (
            <div key={p.key} data-param={p.key}>
              <ObjectListParam
                param={p}
                label={label}
                help={help}
                value={values[p.key] ?? '[]'}
                onChange={(x) => set(p.key, x)}
                error={error}
                extras={extras?.[p.key]?.list}
              />
              {after}
            </div>
          );
        if (p.type === 'binding_list')
          return (
            <div key={p.key} data-param={p.key}>
              <BindingListField
                param={p}
                label={label}
                help={help}
                value={values[p.key] ?? ''}
                onChange={(x) => set(p.key, x)}
                error={error}
              />
              {after}
            </div>
          );
        if (p.type === 'boolean')
          return (
            <div key={p.key} data-param={p.key}>
              <Checkbox
                label={label}
                checked={values[p.key] === 'true'}
                onChange={(c) => set(p.key, c ? 'true' : 'false')}
              />
              {hint && <p className="m-0 ms-7 text-xs text-ink-muted">{hint}</p>}
            </div>
          );
        return (
          <div key={p.key} data-param={p.key}>
            <Field label={label} hint={hint} required={needsValue(p)}>
              {p.type === 'enum' ? (
                <Select
                  id={id}
                  value={values[p.key] ?? ''}
                  onChange={(e) => set(p.key, e.target.value)}
                >
                  {(p.default === undefined || p.default === null) && <option value="">—</option>}
                  {(p.values ?? []).map((x) => {
                    const v = typeof x === 'string' ? x : x.value;
                    return (
                      <option key={v} value={v}>
                        {typeof x === 'string' ? x : l10n(x.label, lang) || v}
                      </option>
                    );
                  })}
                </Select>
              ) : p.type === 'string_list' ? (
                <TagsInput
                  value={values[p.key] ?? ''}
                  onChange={(x) => set(p.key, x)}
                  max={p.max_items ?? 64}
                  label={label}
                />
              ) : (
                <span className="flex items-center gap-2">
                  <Input
                    id={id}
                    dir="ltr"
                    type={p.type === 'integer' || p.type === 'number' ? 'number' : 'text'}
                    inputMode={
                      p.type === 'integer' ? 'numeric' : p.type === 'number' ? 'decimal' : undefined
                    }
                    min={p.min ?? undefined}
                    max={p.max ?? undefined}
                    step={p.type === 'integer' ? 1 : 'any'}
                    maxLength={p.type === 'string' ? (p.max_len ?? 128) : undefined}
                    value={values[p.key] ?? ''}
                    onChange={(e) => set(p.key, e.target.value)}
                    aria-invalid={!!err || undefined}
                    className="max-w-xs"
                  />
                  {p.unit && (
                    // [infra-S1] word units translated (days, seconds, …); symbols as they come
                    <bdi
                      dir={isWordUnit(p.unit) ? 'auto' : 'ltr'}
                      className="text-sm text-ink-muted"
                    >
                      {unitText(ti, p.unit)}
                    </bdi>
                  )}
                </span>
              )}
            </Field>
            {err && (
              <p
                role="alert"
                className="m-0 mt-1 text-xs text-status-down"
                data-testid="param-error"
              >
                <bdi dir="auto">{err}</bdi>
              </p>
            )}
            {after}
          </div>
        );
      })}
    </fieldset>
  );
}
