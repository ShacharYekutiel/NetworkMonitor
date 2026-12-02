// [infra-F0] IT-X7: "Limits and tuning", a collapsed "Advanced" subsection of the infrastructure
// section of Settings › Features (data-model § [infra-F0] Settings keys, 5842131). Every Limits key
// with its range and its reason as help; adaptive keys show "automatic (N)" while unset and an
// emptied field sends `null` (back to automatic). The keys are writable once IT-X6 lands.
import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { Settings, SettingsInput } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { useSaveSettings } from '../../features/common';
import { Button, ErrorBox, Field, Input } from '../../ui';

type Limit = { key: string; def: number | null; min: number; max: number; unit?: 's' | 'bytes'; adaptive?: boolean };

/** In the contract's order; `def: null` = adaptive (computed by the server at start-up). */
export const LIMITS: Limit[] = [
  { key: 'infra_auth_backoff_failures', def: 2, min: 1, max: 10 },
  { key: 'infra_auth_backoff_initial_s', def: 3600, min: 60, max: 86_400, unit: 's' },
  { key: 'infra_auth_backoff_max_s', def: 86_400, min: 3600, max: 604_800, unit: 's' },
  { key: 'infra_auth_backoff_targets', def: 5, min: 1, max: 1000 },
  { key: 'infra_auth_backoff_window_s', def: 600, min: 60, max: 86_400, unit: 's' },
  { key: 'infra_collect_concurrency', def: null, min: 1, max: 1024, adaptive: true },
  { key: 'infra_sessions_per_target', def: 1, min: 1, max: 8 },
  { key: 'infra_result_queue_max', def: 10_000, min: 100, max: 1_000_000 },
  { key: 'infra_write_batch_max', def: null, min: 10, max: 5000, adaptive: true },
  { key: 'infra_response_max_bytes', def: 4_194_304, min: 65_536, max: 67_108_864, unit: 'bytes' },
  { key: 'infra_query_max_rows', def: 5000, min: 100, max: 1_000_000 },
  { key: 'infra_set_max_instances', def: 500, min: 1, max: 100_000 },
  { key: 'infra_view_max_rows', def: 5000, min: 100, max: 1_000_000 },
  { key: 'infra_binding_snapshot_max_bytes', def: 262_144, min: 65_536, max: 4_194_304, unit: 'bytes' },
  { key: 'infra_version_probe_interval_s', def: 86_400, min: 3600, max: 604_800, unit: 's' },
  { key: 'infra_instance_event_threshold', def: 5, min: 1, max: 1000 },
  { key: 'infra_lag_warning_s', def: 30, min: 5, max: 3600, unit: 's' },
  { key: 'infra_lag_critical_s', def: 120, min: 10, max: 86_400, unit: 's' },
];

/**
 * The automatic value of an adaptive key, if the server says it. READING (reported): the contract
 * does not say where N comes from; a number in `<key>_automatic` is read when present.
 */
function automaticOf(s: Record<string, unknown>, key: string): number | null {
  const v = s[`${key}_automatic`];
  return typeof v === 'number' ? v : null;
}

const fmt = (n: number, lang: string) => new Intl.NumberFormat(lang).format(n);

export function limitErrors(values: Record<string, string>): Record<string, 'number' | 'range' | 'order' | 'required'> {
  const out: Record<string, 'number' | 'range' | 'order' | 'required'> = {};
  for (const l of LIMITS) {
    const raw = (values[l.key] ?? '').trim();
    if (raw === '') {
      if (!l.adaptive) out[l.key] = 'required';
      continue;
    }
    const n = Number(raw);
    if (!Number.isInteger(n)) out[l.key] = 'number';
    else if (n < l.min || n > l.max) out[l.key] = 'range';
  }
  const w = Number(values.infra_lag_warning_s);
  const c = Number(values.infra_lag_critical_s);
  if (!out.infra_lag_critical_s && !out.infra_lag_warning_s && c <= w) out.infra_lag_critical_s = 'order';
  return out;
}

export function InfraLimits({ settings }: { settings: Settings }) {
  const ti = useInfraT();
  const lang = useTranslation().i18n.language;
  const s = settings as unknown as Record<string, unknown>;
  const initial = useMemo(
    () =>
      Object.fromEntries(
        LIMITS.map((l) => {
          const v = s[l.key];
          return [l.key, typeof v === 'number' ? String(v) : l.def !== null ? String(l.def) : ''];
        }),
      ) as Record<string, string>,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [settings],
  );
  const [values, setValues] = useState(initial);
  const save = useSaveSettings();
  const errors = limitErrors(values);
  const changed = LIMITS.filter((l) => (values[l.key] ?? '') !== (initial[l.key] ?? ''));
  const body = Object.fromEntries(
    changed.map((l) => [l.key, values[l.key].trim() === '' ? null : Number(values[l.key])]),
  );
  return (
    <details className="group border-t border-line" data-testid="infra-limits">
      <summary className="cursor-pointer px-4 py-3 text-[13px] font-semibold uppercase tracking-wide text-ink-muted hover:text-ink">
        {ti('limits.title')}
      </summary>
      <div className="grid gap-4 px-4 pb-4">
        <p className="m-0 text-sm text-ink-muted">{ti('limits.intro')}</p>
        <div className="grid gap-4 md:grid-cols-2">
          {LIMITS.map((l) => {
            const auto = l.adaptive ? automaticOf(s, l.key) : null;
            const err = errors[l.key];
            const unit = l.unit ? ti(`limits.unit.${l.unit}`) : '';
            return (
              <div key={l.key} data-limit={l.key}>
                <Field
                  label={ti(`limits.name.${l.key}`)}
                  hint={
                    <>
                      {ti(`limits.why.${l.key}`)}{' '}
                      <span className="whitespace-nowrap">
                        ({ti('limits.range', { min: fmt(l.min, lang), max: fmt(l.max, lang) })}
                        {l.def !== null && <> · {ti('limits.default', { value: fmt(l.def, lang) })}</>})
                      </span>
                    </>
                  }
                >
                  <span className="flex items-center gap-2">
                    <Input
                      type="number"
                      dir="ltr"
                      inputMode="numeric"
                      min={l.min}
                      max={l.max}
                      step={1}
                      value={values[l.key] ?? ''}
                      placeholder={
                        l.adaptive
                          ? auto !== null
                            ? ti('limits.automaticN', { n: fmt(auto, lang) })
                            : ti('limits.automatic')
                          : undefined
                      }
                      onChange={(e) => setValues((v) => ({ ...v, [l.key]: e.target.value }))}
                      aria-invalid={!!err || undefined}
                      className="max-w-[12rem]"
                    />
                    {unit && <span className="text-sm text-ink-muted">{unit}</span>}
                  </span>
                </Field>
                {l.adaptive && (values[l.key] ?? '') === '' && (
                  <p className="m-0 mt-1 text-xs text-ink-muted" data-testid="limit-automatic">
                    {auto !== null ? ti('limits.automaticN', { n: fmt(auto, lang) }) : ti('limits.automatic')}
                  </p>
                )}
                {err && (
                  <p role="alert" className="m-0 mt-1 text-xs text-status-down" data-testid="limit-error">
                    {ti(`limits.err.${err}`, { min: fmt(l.min, lang), max: fmt(l.max, lang) })}
                  </p>
                )}
              </div>
            );
          })}
        </div>
        <ErrorBox error={save.error} />
        <div className="flex gap-2">
          <Button
            variant="primary"
            disabled={!changed.length || Object.keys(errors).length > 0}
            busy={save.isPending}
            onClick={() => save.mutate(body as unknown as SettingsInput)}
            data-testid="limits-save"
          >
            {ti('limits.save')}
          </Button>
          <Button disabled={!changed.length} onClick={() => setValues(initial)}>
            {ti('limits.reset')}
          </Button>
        </div>
      </div>
    </details>
  );
}
