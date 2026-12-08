// [infra-S3] S3-F6: the editor of an `object_list` template parameter (architecture § IT.8.5a): one
// row per item with the item's typed fields, add / remove / move up / move down, the item id
// (`item_key`) proposed from the first text field while untouched, per-field errors at their row
// (client checks and the server's `["body","params",key,index,field]`), and the cap — min(the
// file's `max_items`, the setting `infra_param_list_max_items`) — said with the setting to raise
// (linked for admins). Changing an id is said to be "remove + add" (history follows the id).
// [infra-S7] `extras`: a template's own additions to one list (a header, a part on top of each row,
// a hint under a field, item checks the generic list does not know) — e.g. the SharePoint farm's
// web applications (paste a URL, the vhost explained, "0 = the setting").
import { useId, type ComponentType } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../../api/endpoints';
import type { ObjectListField, TemplateParam } from '../../../api/infra';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { l10n } from '../../dash/widgetUtil';
import { StatusGlyph } from '../../Status';
import { Button, Checkbox, cx, Input, Select, Textarea } from '../../ui';
import { limitAnchor } from '../settings/InfraLimits';
import {
  editRow,
  LIST_SETTING,
  listCap,
  listErrors,
  moveRow,
  newRow,
  rowsOf,
  rowsText,
  serverListErrors,
  type ObjectRow,
} from './objectList';

/** [infra-S7] A template's additions to one `object_list` editor (all optional). */
export type ListExtras = {
  /** above the rows */
  Header?: ComponentType<{ rows: ObjectRow[] }>;
  /** on top of each row (it may change any row) */
  RowTop?: ComponentType<{ rows: ObjectRow[]; index: number; onRows: (r: ObjectRow[]) => void }>;
  /** under one field of a row (replaces nothing: shown with the field's error) */
  FieldHint?: ComponentType<{ field: string; row: ObjectRow }>;
  /** more item checks: field → infra i18n key of the message (they block saving) */
  rowErrors?: (row: ObjectRow) => Record<string, string>;
};

/** [infra-S7] The extra checks of every row, by index (only rows with an error). */
export function extraErrors(
  rows: ObjectRow[],
  extras: ListExtras | undefined,
): Record<number, Record<string, string>> {
  const out: Record<number, Record<string, string>> = {};
  if (!extras?.rowErrors) return out;
  rows.forEach((r, i) => {
    const e = extras.rowErrors!(r);
    if (Object.keys(e).length) out[i] = e;
  });
  return out;
}

/** The setting's value (admins read the settings; others get the default). */
function useListSetting(): number | null {
  const { isAdmin } = useAuth();
  const q = useQuery({
    queryKey: qk.settings,
    queryFn: endpoints.settings,
    enabled: isAdmin,
    staleTime: 30_000,
  });
  const v = (q.data as Record<string, unknown> | undefined)?.[LIST_SETTING];
  return typeof v === 'number' ? v : null;
}

function FieldInput({
  f,
  value,
  onChange,
  invalid,
  label,
  testId,
}: {
  f: ObjectListField;
  value: string;
  onChange: (v: string) => void;
  invalid: boolean;
  label: string;
  testId: string;
}) {
  const { i18n } = useTranslation();
  if (f.type === 'boolean')
    return (
      <Checkbox
        label={label}
        checked={value === 'true'}
        onChange={(c) => onChange(c ? 'true' : 'false')}
      />
    );
  if (f.type === 'enum')
    return (
      <Select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-label={label}
        aria-invalid={invalid || undefined}
        data-testid={testId}
      >
        {!f.required && <option value="">—</option>}
        {(f.values ?? []).map((x) => {
          const v = typeof x === 'string' ? x : x.value;
          return (
            <option key={v} value={v}>
              {typeof x === 'string' ? x : l10n(x.label, i18n.language) || v}
            </option>
          );
        })}
      </Select>
    );
  if (f.type === 'string_list')
    return (
      <Textarea
        rows={2}
        dir="ltr"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-label={label}
        aria-invalid={invalid || undefined}
        className="font-mono text-[12.5px]"
        data-testid={testId}
      />
    );
  const num = f.type === 'integer' || f.type === 'number';
  return (
    <Input
      dir="ltr"
      type={num ? 'number' : 'text'}
      inputMode={f.type === 'integer' ? 'numeric' : f.type === 'number' ? 'decimal' : undefined}
      step={f.type === 'integer' ? 1 : num ? 'any' : undefined}
      min={f.min ?? undefined}
      max={f.max ?? undefined}
      maxLength={f.type === 'string' ? (f.max_len ?? 256) : undefined}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      aria-label={label}
      aria-invalid={invalid || undefined}
      data-testid={testId}
    />
  );
}

export function ObjectListParam({
  param: p,
  label,
  help,
  value,
  onChange,
  error,
  extras,
}: {
  param: TemplateParam;
  label: string;
  help?: string;
  /** the rows as JSON text (ParamsForm's value) */
  value: string;
  onChange: (v: string) => void;
  /** the last request's error (item errors, the cap) */
  error?: unknown;
  /** [infra-S7] the template's additions to this list */
  extras?: ListExtras;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const id = useId();
  const setting = useListSetting();
  const cap = listCap(p, setting);
  const rows = rowsOf(value);
  const local = listErrors(p, rows, cap);
  const more = extraErrors(rows, extras);
  const { Header, RowTop, FieldHint } = extras ?? {};
  const server = serverListErrors(error, p.key);
  const fields = p.fields ?? [];
  const put = (r: ObjectRow[]) => onChange(rowsText(r));
  const capNow = server.cap?.cap ?? cap;
  const settingName = ti(`limits.name.${server.cap?.setting ?? LIST_SETTING}`);
  const atCap = rows.length >= cap;
  const capLine = (local.cap || atCap || server.cap) && (
    <p
      className={cx(
        'm-0 flex items-start gap-1.5 text-[13px]',
        local.cap || server.cap ? 'text-status-warning' : 'text-ink-muted',
      )}
      data-testid="olist-cap"
      data-cap={capNow}
    >
      <span className="mt-0.5 shrink-0">
        <StatusGlyph status="warning" size={14} />
      </span>
      <span>
        {ti('s3.olist.cap', { cap: formatNumber(capNow, 0) })}{' '}
        {p.max_items != null && p.max_items <= (setting ?? Infinity) ? (
          ti('s3.olist.capTemplate')
        ) : (
          <>
            {ti('s3.olist.capRaise')}{' '}
            {isAdmin ? (
              <Link
                to={`/settings?tab=features#${limitAnchor(server.cap?.setting ?? LIST_SETTING)}`}
                className="text-accent-ink underline underline-offset-2"
                data-testid="olist-cap-setting"
              >
                {settingName}
              </Link>
            ) : (
              <span className="font-medium">{settingName}</span>
            )}
          </>
        )}
      </span>
    </p>
  );
  return (
    <fieldset
      className="m-0 grid gap-2 border-0 p-0"
      data-testid="olist"
      data-param={p.key}
      aria-describedby={`${id}-h`}
    >
      <legend className="mb-1 p-0 text-[13.5px] text-ink-muted">
        {label}{' '}
        <span className="text-xs text-ink-subtle">
          ({formatNumber(rows.length, 0)} / {formatNumber(cap, 0)})
        </span>
      </legend>
      <p id={`${id}-h`} className="m-0 text-xs text-ink-subtle">
        {[help, ti('s3.olist.idHint')].filter(Boolean).join(' ')}
      </p>
      {server.list && (
        <p role="alert" className="m-0 text-xs text-status-down" data-testid="olist-error">
          <bdi dir="auto">{server.list}</bdi>
        </p>
      )}
      {Header && <Header rows={rows} />}
      {rows.length === 0 && <p className="m-0 text-sm text-ink-muted">{ti('s3.olist.empty')}</p>}
      <ol className="m-0 grid list-none gap-2 p-0">
        {rows.map((r, i) => {
          const errs = local.items[i] ?? {};
          const extra = more[i] ?? {};
          return (
            <li
              key={i}
              className="grid gap-2 rounded-lg border border-line p-3"
              data-testid="olist-item"
              data-index={i}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[13px] font-medium">
                  {ti('s3.olist.item', { n: formatNumber(i + 1, 0) })}
                  {p.item_key && r[p.item_key] && (
                    <>
                      {' · '}
                      <bdi dir="ltr" className="font-mono text-[12.5px]">
                        {r[p.item_key]}
                      </bdi>
                    </>
                  )}
                </span>
                <span className="flex gap-1">
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={i === 0}
                    onClick={() => put(moveRow(rows, i, -1))}
                    aria-label={ti('s3.olist.up', { n: i + 1 })}
                    data-testid="olist-up"
                  >
                    ↑
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={i === rows.length - 1}
                    onClick={() => put(moveRow(rows, i, 1))}
                    aria-label={ti('s3.olist.down', { n: i + 1 })}
                    data-testid="olist-down"
                  >
                    ↓
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => put(rows.filter((_, j) => j !== i))}
                    aria-label={ti('s3.olist.remove', { n: i + 1 })}
                    data-testid="olist-remove"
                  >
                    ×
                  </Button>
                </span>
              </div>
              {RowTop && <RowTop rows={rows} index={i} onRows={put} />}
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {[...fields]
                  .sort((a, b) => (a.key === p.item_key ? -1 : b.key === p.item_key ? 1 : 0))
                  .map((f) => {
                    const fl = l10n(f.label, i18n.language) || f.key;
                    const e =
                      server.items[`${i}.${f.key}`] ??
                      (errs[f.key]
                        ? ti(`s3.olist.err.${errs[f.key]}`, {
                            min: f.min ?? '…',
                            max: f.max ?? '…',
                            len: f.max_len ?? '',
                          })
                        : extra[f.key]
                          ? ti(extra[f.key])
                          : '');
                    return (
                      <div key={f.key} className="grid min-w-0 gap-1" data-field={f.key}>
                        {f.type !== 'boolean' && (
                          <span className="text-xs text-ink-muted">
                            {fl}
                            {(f.required || f.key === p.item_key) && (
                              <span className="ms-0.5 text-status-down">*</span>
                            )}
                          </span>
                        )}
                        <FieldInput
                          f={f}
                          value={r[f.key] ?? ''}
                          onChange={(v) => put(editRow(p, rows, i, f.key, v))}
                          invalid={!!e}
                          label={fl}
                          testId={`olist-field-${f.key}`}
                        />
                        {f.key === p.item_key && !e && (
                          <span className="text-xs text-ink-subtle">{ti('s3.olist.idChange')}</span>
                        )}
                        {FieldHint && <FieldHint field={f.key} row={r} />}
                        {e && (
                          <span
                            role="alert"
                            className="text-xs text-status-down"
                            data-testid="olist-field-error"
                            data-index={i}
                            data-field={f.key}
                          >
                            <bdi dir="auto">{e}</bdi>
                          </span>
                        )}
                      </div>
                    );
                  })}
              </div>
            </li>
          );
        })}
      </ol>
      {capLine}
      <div>
        <Button
          size="sm"
          disabled={atCap}
          onClick={() => put([...rows, newRow(fields)])}
          data-testid="olist-add"
        >
          {ti('s3.olist.add')}
        </Button>
      </div>
    </fieldset>
  );
}
