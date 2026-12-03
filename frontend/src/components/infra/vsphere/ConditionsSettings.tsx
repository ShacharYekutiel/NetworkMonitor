// [infra-S1] S1-F3: inventory conditions of a vCenter (api.md § [infra-S1] `GET / PUT
// /api/infra/vsphere/{binding_id}/conditions`; data-model § Inventory conditions): one row per
// condition with its switch, the objects it flags now, and its parameters typed by `param_defs`
// (integer with range and unit, boolean). "Unexpected power-off" carries the owner's "alert on every
// power-off" switch (decision 3) as its boolean parameter. A `down_*` parameter may not be below its
// `warning_*` twin (checked here; the server answers 422 too).
import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { qkVcenter, vcenterApi, type ConditionInfo } from '../../../api/infraVsphere';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { useToast } from '../../toast';
import { unitText } from '../unitText';
import { Button, Checkbox, ErrorBox, Input, Loading, Switch } from '../../ui';

type Draft = Record<string, string | boolean>;

const draftOf = (c: ConditionInfo): Draft =>
  Object.fromEntries(
    c.param_defs.map((d) => [
      d.key,
      d.type === 'boolean' ? !!c.params[d.key] : String(c.params[d.key] ?? ''),
    ]),
  );

/** Field errors of a draft (i18n keys with values). */
export function conditionErrors(
  c: ConditionInfo,
  draft: Draft,
): Record<string, { key: string; opts: Record<string, unknown> }> {
  const out: Record<string, { key: string; opts: Record<string, unknown> }> = {};
  for (const d of c.param_defs) {
    if (d.type !== 'integer') continue;
    const raw = String(draft[d.key] ?? '').trim();
    const n = Number(raw);
    const min = d.min ?? -Infinity;
    const max = d.max ?? Infinity;
    if (!/^-?\d+$/.test(raw) || n < min || n > max)
      out[d.key] = { key: 's1.condset.rangeErr', opts: { min: d.min, max: d.max } };
  }
  for (const d of c.param_defs) {
    if (!d.key.startsWith('down_')) continue;
    const twin = `warning_${d.key.slice(5)}`;
    const w = c.param_defs.find((x) => x.key === twin);
    if (!w || out[d.key] || out[twin]) continue;
    if (Number(draft[d.key]) < Number(draft[twin]))
      out[d.key] = { key: 's1.condset.orderErr', opts: { twin } };
  }
  return out;
}

function paramsBody(c: ConditionInfo, draft: Draft): Record<string, number | boolean> {
  return Object.fromEntries(
    c.param_defs.map((d) => [
      d.key,
      d.type === 'boolean' ? !!draft[d.key] : Number(String(draft[d.key]).trim()),
    ]),
  );
}

/** 422 messages at ["body","params","<key>"]. */
function serverErrors(e: unknown): Record<string, string> {
  if (!isApiError(e) || e.status !== 422) return {};
  const out: Record<string, string> = {};
  for (const d of (e.details ?? []) as { loc?: unknown[]; msg?: string }[]) {
    const loc = d.loc ?? [];
    if (loc[1] === 'params' && typeof loc[2] === 'string') out[loc[2]] = d.msg ?? '';
  }
  return out;
}

function ConditionRow({
  bindingId,
  c,
  admin,
}: {
  bindingId: number;
  c: ConditionInfo;
  admin: boolean;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [draft, setDraft] = useState<Draft>(draftOf(c));
  const key = JSON.stringify(c.params);
  useEffect(() => setDraft(draftOf(c)), [key]); // eslint-disable-line react-hooks/exhaustive-deps
  const put = useMutation({
    mutationFn: (body: { enabled?: boolean; params?: Record<string, number | boolean> }) =>
      vcenterApi.putCondition(bindingId, c.condition, body),
    onSuccess: (n) => {
      qc.setQueryData(
        qkVcenter.conditions(bindingId),
        (old: { items: ConditionInfo[] } | undefined) => ({
          items: (old?.items ?? []).map((x) => (x.condition === n.condition ? n : x)),
        }),
      );
      toast.push('success', ti('s1.condset.saved'));
    },
  });
  const name = serverText(c.condition, c.name, i18n.language);
  const errs = conditionErrors(c, draft);
  const srv = serverErrors(put.error);
  const dirty = JSON.stringify(paramsBody(c, draft)) !== JSON.stringify(paramsBody(c, draftOf(c)));
  const labelOf = (k: string) => {
    const d = c.param_defs.find((x) => x.key === k);
    return d ? serverText(k, d.label, i18n.language) : k;
  };
  return (
    <li
      className="grid gap-2 rounded-lg border border-line px-3 py-2.5"
      data-testid="vc-cond"
      data-condition={c.condition}
      data-enabled={c.enabled}
    >
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <span className="min-w-0">
          <span className="block text-[14px] font-medium">{name}</span>
          <span className="block text-xs text-ink-muted" data-testid="vc-cond-objects">
            {ti('s1.condset.objects', {
              down: formatNumber(c.objects.down, 0),
              warning: formatNumber(c.objects.warning, 0),
            })}
          </span>
        </span>
        <Switch
          checked={c.enabled}
          label={name}
          disabled={!admin || put.isPending}
          onChange={(v) => put.mutate({ enabled: v })}
        />
      </div>
      {!c.enabled && <p className="m-0 text-xs text-ink-muted">{ti('s1.condset.offNote')}</p>}
      {c.param_defs.length > 0 && (
        <div className="flex flex-wrap items-end gap-3">
          {c.param_defs.map((d) => {
            const label = serverText(d.key, d.label, i18n.language);
            if (d.type === 'boolean')
              return (
                <span key={d.key} data-testid="vc-cond-param" data-key={d.key}>
                  <Checkbox
                    label={label}
                    checked={!!draft[d.key]}
                    disabled={!admin}
                    onChange={(v) => setDraft({ ...draft, [d.key]: v })}
                  />
                </span>
              );
            const err = errs[d.key];
            const msg = err
              ? err.key === 's1.condset.orderErr'
                ? ti(err.key, { other: labelOf(String(err.opts.twin)) })
                : ti(err.key, err.opts)
              : srv[d.key];
            return (
              <label
                key={d.key}
                className="block w-40 min-w-0"
                data-testid="vc-cond-param"
                data-key={d.key}
              >
                <span className="mb-1 block text-[13px] text-ink-muted">
                  {label}
                  {d.unit ? ` (${unitText(ti, d.unit)})` : ''}
                </span>
                <Input
                  type="number"
                  inputMode="numeric"
                  value={String(draft[d.key] ?? '')}
                  min={d.min ?? undefined}
                  max={d.max ?? undefined}
                  disabled={!admin}
                  dir="ltr"
                  aria-invalid={!!msg}
                  onChange={(e) => setDraft({ ...draft, [d.key]: e.target.value })}
                />
                <span
                  className={
                    msg
                      ? 'mt-1 block text-xs text-status-down'
                      : 'mt-1 block text-xs text-ink-subtle'
                  }
                  data-testid={msg ? 'vc-cond-error' : undefined}
                >
                  {msg ||
                    (d.min !== null && d.max !== null
                      ? ti('s1.condset.range', { min: d.min, max: d.max })
                      : '')}
                </span>
              </label>
            );
          })}
          {admin && (
            <Button
              size="sm"
              disabled={!dirty || Object.keys(errs).length > 0}
              busy={put.isPending}
              onClick={() => put.mutate({ params: paramsBody(c, draft) })}
              data-testid="vc-cond-save"
            >
              {ti('s1.condset.save')}
            </Button>
          )}
        </div>
      )}
      {!Object.keys(srv).length && <ErrorBox error={put.error} />}
    </li>
  );
}

export function ConditionsSettings({ bindingId, admin }: { bindingId: number; admin: boolean }) {
  const ti = useInfraT();
  const q = useQuery({
    queryKey: qkVcenter.conditions(bindingId),
    queryFn: () => vcenterApi.conditions(bindingId),
  });
  return (
    <section className="grid gap-2" data-testid="vc-conditions">
      <h3 className="m-0 text-[15px] font-semibold">{ti('s1.condset.title')}</h3>
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      <ul className="m-0 grid list-none gap-2 p-0">
        {(q.data?.items ?? []).map((c) => (
          <ConditionRow key={c.condition} bindingId={bindingId} c={c} admin={admin} />
        ))}
      </ul>
    </section>
  );
}
