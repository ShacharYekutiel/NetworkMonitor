// [infra-S7] S7-F1: the `binding_list` template parameter (data-model § [infra-S7] Schema-2
// additions, api.md § [infra-S7] `Param`): a list of binding ids of one template (`template`), picked
// from the S5 / IT-X20 binding picker (`GET /api/bindings?template=`), shown with the server's
// labels (`GET /api/bindings?ids=`), removable, at most `max_items` (default 16, set by the template —
// said with that reason). The server checks each id at bind / params change: a `422` at
// `["body","params",key,index]` ("binding N is not a <template> binding") is shown on that entry; an
// id the reader cannot see is never named. Nothing is requested while the target template's feature
// is OFF (the field says so instead).
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { endpoints, qk } from '../../../api/endpoints';
import {
  infraApi,
  isRetiredInfraFeature,
  type BindingListItem,
  type TemplateParam,
} from '../../../api/infra';
import { infraFeatureOn, type InfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { BindingListPicker, useBindingList } from '../../dash/pickers/BindingListPicker';
import { StatusGlyph } from '../../Status';
import { cx } from '../../ui';

export const BINDING_LIST_MAX_DEFAULT = 16;

/** The form's text (one id per line) as unique positive ids, in order. */
export function bindingIdsOf(t: string | undefined): number[] {
  const out: number[] = [];
  for (const x of (t ?? '').split(/[\n,]/)) {
    const n = Number(x.trim());
    if (x.trim() && Number.isInteger(n) && n > 0 && !out.includes(n)) out.push(n);
  }
  return out;
}
export const bindingIdsText = (ids: number[]) => ids.join('\n');

/** The server's 422 for one binding list: messages per index, and one for the whole list. */
export function serverBindingListErrors(
  e: unknown,
  key: string,
): { items: Record<number, string>; list: string | null } {
  const out = { items: {} as Record<number, string>, list: null as string | null };
  if (!isApiError(e) || !e.details) return out;
  for (const d of e.details as { loc?: unknown[]; msg?: string }[]) {
    const loc = d.loc;
    if (!Array.isArray(loc) || loc[0] !== 'body' || loc[1] !== 'params' || loc[2] !== key) continue;
    if (typeof loc[3] === 'number') out.items[loc[3]] = d.msg ?? e.message;
    else if (loc.length === 3) out.list = d.msg ?? e.message;
  }
  return out;
}

/**
 * Whether bindings of `template` may be requested: its feature (from the template list, already
 * cached by the bind dialog) is ON in the public settings. Unknown template → false.
 */
export function useTemplateFeatureOn(template: string | undefined): {
  on: boolean;
  feature: string | null;
  loaded: boolean;
} {
  const tpls = useQuery({
    queryKey: ['infra', 'templates'],
    queryFn: infraApi.templates,
    enabled: !!template,
    staleTime: 60_000,
  });
  const pub = useQuery({
    queryKey: qk.publicSettings,
    queryFn: endpoints.publicSettings,
    staleTime: 60_000,
  });
  const t = tpls.data?.items.find((x) => x.id === template);
  // [1.11 F] an empty `requires.feature` needs nothing (as the server's Features.enabled(''))
  const feature = t?.requires?.feature || null;
  const loaded = !!tpls.data && !!pub.data;
  // [1.11 stage D] an area is always available (no switch any more)
  const on =
    !!t &&
    (feature === null ||
      isRetiredInfraFeature(feature) ||
      infraFeatureOn(pub.data?.features, feature as InfraFeature));
  return { on: loaded && on, feature, loaded };
}

/** Adds one binding (the picker's own queries run only while this is mounted). */
function Adder({
  template,
  taken,
  onAdd,
  label,
}: {
  template: string;
  taken: number[];
  onAdd: (id: number) => void;
  label: string;
}) {
  const ti = useInfraT();
  const list = useBindingList({ template });
  return (
    <div className="sm:max-w-md" data-testid="blist-add">
      <BindingListPicker
        list={list}
        template={template}
        value={null}
        onChange={(id) => {
          if (id !== null && !taken.includes(id)) onAdd(id);
        }}
        testId="blist-picker"
        label={ti('s7.blist.addLabel', { label })}
        emptyOption={ti('s7.blist.add')}
      />
    </div>
  );
}

export function BindingListField({
  param: p,
  label,
  help,
  value,
  onChange,
  error,
  readOnly = false,
}: {
  param: TemplateParam;
  label: string;
  help?: string;
  /** one binding id per line (ParamsForm's value) */
  value: string;
  onChange: (v: string) => void;
  /** the last request's error: per-entry 422s */
  error?: unknown;
  /** viewers: the list only, no add / remove */
  readOnly?: boolean;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const template = p.template ?? '';
  const max = p.max_items ?? BINDING_LIST_MAX_DEFAULT;
  const ids = bindingIdsOf(value);
  const gate = useTemplateFeatureOn(template);
  const labels = useQuery({
    queryKey: ['infra', 'bindingList', 'ids', ids],
    queryFn: () => infraApi.bindingList({ ids }),
    enabled: gate.on && ids.length > 0,
    retry: false,
    staleTime: 30_000,
  });
  const byId = new Map<number, BindingListItem>((labels.data?.items ?? []).map((b) => [b.id, b]));
  const server = serverBindingListErrors(error, p.key);
  const over = ids.length > max;
  const atMax = ids.length >= max;
  const featureName = gate.feature
    ? ti(`features.name.${gate.feature}`, { defaultValue: gate.feature })
    : '';
  return (
    <fieldset className="m-0 grid gap-2 border-0 p-0" data-testid="blist" data-param={p.key}>
      <legend className="mb-1 p-0 text-[13.5px] text-ink-muted">
        {label}{' '}
        <span className="text-xs text-ink-subtle" data-testid="blist-count">
          ({formatNumber(ids.length, 0)} / {formatNumber(max, 0)})
        </span>
      </legend>
      {help && <p className="m-0 text-xs text-ink-subtle">{help}</p>}
      {server.list && (
        <p role="alert" className="m-0 text-xs text-status-down" data-testid="blist-error">
          <bdi dir="auto">{server.list}</bdi>
        </p>
      )}
      {gate.loaded && !gate.on && (
        <p className="m-0 text-[13px] text-ink-muted" data-testid="blist-feature-off">
          {/* [1.11 F] the template is not offered here (not installed, or its collector switch is
              OFF: the list then does not name it), or a switch it needs is OFF */}
          {featureName
            ? ti('s7.blist.featureOff', { feature: featureName })
            : ti('s7.blist.templateUnavailable', { template })}
        </p>
      )}
      {ids.length === 0 ? (
        <p className="m-0 text-sm text-ink-muted" data-testid="blist-empty">
          {ti('s7.blist.empty')}
        </p>
      ) : (
        <ul className="m-0 grid list-none gap-1.5 p-0">
          {ids.map((id, i) => {
            const b = byId.get(id);
            const missing = labels.isSuccess && !b;
            const e = server.items[i];
            return (
              <li
                key={id}
                className={cx(
                  'flex min-w-0 flex-wrap items-center gap-2 rounded-lg border px-3 py-1.5 text-[13.5px]',
                  e || missing ? 'border-status-warning' : 'border-line',
                )}
                data-testid="blist-item"
                data-id={id}
              >
                <bdi dir="auto" className="min-w-0 flex-1 break-words">
                  {b ? b.label : ti('s7.blist.idOnly', { id: formatNumber(id, 0) })}
                </bdi>
                {b && b.state === 'paused' && (
                  <span className="text-xs text-ink-muted">{ti('s7.blist.paused')}</span>
                )}
                {!readOnly && (
                  <button
                    type="button"
                    aria-label={ti('s7.blist.remove', { label: b?.label ?? `#${id}` })}
                    onClick={() => onChange(bindingIdsText(ids.filter((x) => x !== id)))}
                    className="inline-flex h-7 w-7 items-center justify-center rounded-full text-ink-muted hover:bg-surface hover:text-ink"
                    data-testid="blist-remove"
                  >
                    ×
                  </button>
                )}
                {missing && !e && (
                  <span
                    className="basis-full text-xs text-status-warning"
                    data-testid="blist-missing"
                  >
                    {ti('s7.blist.missing')}
                  </span>
                )}
                {e && (
                  <span
                    role="alert"
                    className="basis-full text-xs text-status-down"
                    data-testid="blist-item-error"
                  >
                    <bdi dir="auto">{e}</bdi>
                  </span>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {(atMax || over) && (
        <p
          className={cx(
            'm-0 flex items-start gap-1.5 text-[13px]',
            over ? 'text-status-warning' : 'text-ink-muted',
          )}
          data-testid="blist-cap"
          data-cap={max}
        >
          <span className="mt-0.5 shrink-0">
            <StatusGlyph status="warning" size={14} />
          </span>
          <span>
            {ti('s7.blist.cap', {
              max: new Intl.NumberFormat(i18n.language).format(max),
            })}
          </span>
        </p>
      )}
      {!readOnly && gate.on && !atMax && (
        <Adder
          template={template}
          taken={ids}
          label={label}
          onAdd={(id) => onChange(bindingIdsText([...ids, id]))}
        />
      )}
    </fieldset>
  );
}
