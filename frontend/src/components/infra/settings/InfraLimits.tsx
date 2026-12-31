// [infra-F0] IT-X7 / IT-X10: "Limits and tuning", a collapsed "Advanced" subsection of the
// infrastructure section of Settings › Features (data-model § [infra-F0] Settings keys). Every Limits
// key with its range and its reason as help. Automatic keys come from the read-only
// `settings_automatic: {key: {value, active}}` of the settings answer (api.md § [infra-F0] Settings,
// 2308a04): active → empty field, "automatic (N)"; an admin value → that value, "automatic: N" and
// "Use automatic"; an empty field sends `null`. An older server without it → plain numbers.
import { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { Settings, SettingsInput } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { useSaveSettings } from '../../features/common';
import { Button, ErrorBox, Field, Input } from '../../ui';
import { ServerChangeNotice } from '../../ServerChangeNotice';

type Limit = {
  key: string;
  def: number | null;
  min: number | null;
  max: number | null;
  unit?: 's' | 'bytes' | 'ms' | 'h' | 'd' | 'gb';
  /** shown only when the server's settings answer has the key (added after the first F0 build) */
  since?: string;
  /** [1.11 stage E] the (i) help text (`help.infraLimits.<key>`) */
  help?: boolean;
};
/** The automatic signal (local to this component: the shared Settings type is not widened). */
type Automatic = Record<string, { value: number; active: boolean }>;

/** In the contract's order; `def: null` = computed by the server (help text only). */
export const LIMITS: Limit[] = [
  { key: 'infra_auth_backoff_failures', def: 2, min: 1, max: 10 },
  { key: 'infra_auth_backoff_initial_s', def: 3600, min: 60, max: 86_400, unit: 's' },
  { key: 'infra_auth_backoff_max_s', def: 86_400, min: 3600, max: 604_800, unit: 's' },
  { key: 'infra_auth_backoff_targets', def: 5, min: 1, max: 1000 },
  { key: 'infra_auth_backoff_window_s', def: 600, min: 60, max: 86_400, unit: 's' },
  { key: 'infra_collect_concurrency', def: null, min: 1, max: 1024 },
  { key: 'infra_sessions_per_target', def: 1, min: 1, max: 8 },
  { key: 'infra_result_queue_max', def: 10_000, min: 100, max: 1_000_000 },
  { key: 'infra_write_batch_max', def: null, min: 10, max: 5000 },
  { key: 'infra_response_max_bytes', def: 4_194_304, min: 65_536, max: 67_108_864, unit: 'bytes' },
  { key: 'infra_query_max_rows', def: 5000, min: 100, max: 1_000_000 },
  { key: 'infra_set_max_instances', def: 500, min: 1, max: 100_000 },
  { key: 'infra_view_max_rows', def: 5000, min: 100, max: 1_000_000 },
  {
    key: 'infra_binding_snapshot_max_bytes',
    def: 262_144,
    min: 65_536,
    max: 4_194_304,
    unit: 'bytes',
  },
  { key: 'infra_version_probe_interval_s', def: 86_400, min: 3600, max: 604_800, unit: 's' },
  { key: 'infra_instance_event_threshold', def: 5, min: 1, max: 1000 },
  { key: 'infra_lag_warning_s', def: 30, min: 5, max: 3600, unit: 's' },
  { key: 'infra_lag_critical_s', def: 120, min: 10, max: 86_400, unit: 's' },
  // IT-X27 first-collection spread (data-model § Lag measurement "First-collection spread")
  { key: 'infra_first_collection_spread_s', def: 60, min: 0, max: 600, unit: 's', since: 'IT-X27' },
  { key: 'infra_first_collection_burst', def: 10, min: 1, max: 10_000, since: 'IT-X27' },
  // the unbind's bounded lock loop (architecture § IT.3.14), shown when the server has them
  { key: 'infra_unbind_max_rounds', def: 3, min: 1, max: 20, since: 'IT.3.14' },
  { key: 'infra_unbind_max_restarts', def: 3, min: 0, max: 5, since: 'IT.3.14' },
  { key: 'infra_unbind_backoff_ms', def: 50, min: 0, max: 1000, unit: 'ms', since: 'IT.3.14' },
  // 4fdaade: run-soon requests (a bind, a resume, sync now) kept while the collector is starting;
  // shown with any area (the collector start is shared), when the server has the key
  { key: 'infra_soon_queue_max', def: 1000, min: 1, max: 100_000, since: 'F0-soon' },
];

export function automaticOf(settings: object): Automatic | null {
  const a = (settings as { settings_automatic?: unknown }).settings_automatic;
  return a && typeof a === 'object' ? (a as Automatic) : null;
}

/** [infra-S1] data-model § [infra-S1] Settings keys (each shown only when the server has it). */
export const S1_LIMITS: Limit[] = [
  { key: 'infra_collect_threads_vsphere', def: null, min: 1, max: 64, since: 'S1' },
  { key: 'infra_vsphere_update_interval_s', def: 15, min: 5, max: 300, unit: 's', since: 'S1' },
  {
    key: 'infra_vsphere_resync_interval_s',
    def: 86_400,
    min: 3600,
    max: 604_800,
    unit: 's',
    since: 'S1',
  },
  { key: 'infra_vsphere_perf_batch', def: 250, min: 10, max: 5000, since: 'S1' },
  {
    key: 'infra_vsphere_inventory_max_objects',
    def: 100_000,
    min: 1000,
    max: 5_000_000,
    since: 'S1',
  },
  {
    key: 'infra_vsphere_privilege_check_interval_s',
    def: 86_400,
    min: 3600,
    max: 604_800,
    unit: 's',
    since: 'S1',
  },
  { key: 'infra_vsphere_privilege_batch', def: 200, min: 10, max: 2000, since: 'S1' },
  { key: 'infra_vsphere_tags_interval_s', def: 600, min: 60, max: 86_400, unit: 's', since: 'S1' },
  {
    key: 'infra_vsphere_poweroff_lookback_s',
    def: 600,
    min: 60,
    max: 3600,
    unit: 's',
    since: 'S1',
  },
  { key: 'infra_vsphere_host_device_cap', def: 200, min: 0, max: 100_000, since: 'S1' },
  { key: 'infra_vm_autopromote_cap', def: 200, min: 0, max: 100_000, since: 'S1' },
  { key: 'infra_inventory_removed_retention_days', def: 30, min: 1, max: 3650, since: 'S1' },
  { key: 'infra_object_change_debounce_s', def: 60, min: 0, max: 3600, unit: 's', since: 'S1' },
  { key: 'infra_support_end_notice_days', def: 90, min: 0, max: 730, since: 'S1' },
  { key: 'infra_object_picker_max', def: 50, min: 10, max: 1000, since: 'S1' },
  {
    key: 'infra_maintenance_follow_horizon_s',
    def: 3600,
    min: 600,
    max: 86_400,
    unit: 's',
    since: 'S1',
  },
];

/**
 * [infra-S1] keys the storage line uses as well (data-model § [infra-S2] Settings keys "Existing keys
 * S2 uses unchanged"): shown while `infra_virtualization` or `infra_storage` is ON. The forecast keys
 * (data-model § [infra-S1] Settings keys) feed `days_to_full` of both lines.
 */
export const S1_SHARED_LIMITS: Limit[] = [
  { key: 'infra_forecast_window_days', def: 14, min: 7, max: 30, since: 'S1' },
  { key: 'infra_forecast_min_days', def: 3, min: 2, max: 30, since: 'S1' },
  { key: 'infra_forecast_min_r2_pct', def: 50, min: 0, max: 100, since: 'S1' },
  { key: 'infra_forecast_max_days', def: 3650, min: 30, max: 36_500, since: 'S1' },
];

/** [infra-S2] data-model § [infra-S2] Settings keys (each shown only when the server has it). */
export const S2_LIMITS: Limit[] = [
  {
    key: 'infra_storage_privilege_check_interval_s',
    def: 86_400,
    min: 3600,
    max: 604_800,
    unit: 's',
    since: 'S2',
  },
  { key: 'infra_rest_page_size', def: 1000, min: 50, max: 10_000, since: 'S2' },
  { key: 'infra_rest_server_timeout_s', def: 15, min: 1, max: 120, unit: 's', since: 'S2' },
  { key: 'infra_rest_cursor_lookback_s', def: 900, min: 60, max: 86_400, unit: 's', since: 'S2' },
  { key: 'infra_vendor_events_max_per_poll', def: 100, min: 0, max: 10_000, since: 'S2' },
];

/** [infra-S3] data-model § [infra-S3] Settings keys (each shown only when the server has it). */
export const S3_LIMITS: Limit[] = [
  // automatic `min(8, max(2, CPUs))` (settings_automatic)
  { key: 'infra_collect_threads_winrm', def: null, min: 1, max: 64, since: 'S3' },
  {
    key: 'infra_winrm_max_envelope_bytes',
    def: 512_000,
    min: 153_600,
    max: 8_388_608,
    unit: 'bytes',
    since: 'S3',
  },
  { key: 'infra_winrm_max_elements', def: 100, min: 1, max: 10_000, since: 'S3' },
  {
    key: 'infra_winrm_privilege_check_interval_s',
    def: 86_400,
    min: 3600,
    max: 604_800,
    unit: 's',
    since: 'S3',
  },
  { key: 'infra_eventlog_lookback_s', def: 900, min: 60, max: 86_400, unit: 's', since: 'S3' },
  // [win-preview] the WMI performance provider's cold start (owner's Server 2025 + Exchange)
  { key: 'infra_winrm_perf_timeout_s', def: 60, min: 10, max: 120, unit: 's', since: 'S3' },
  { key: 'infra_ad_import_page_size', def: 500, min: 50, max: 5000, since: 'S3' },
  { key: 'infra_ad_import_max', def: 5000, min: 100, max: 1_000_000, since: 'S3' },
  // IT.8.5a (4c9e51a): items of a list-of-objects template parameter
  { key: 'infra_param_list_max_items', def: 64, min: 1, max: 10_000, since: 'S3' },
  // [infra-S4] the failover cluster (same area: infra_servers)
  { key: 'infra_cluster_node_retry_s', def: 300, min: 60, max: 86_400, unit: 's', since: 'S3' },
];
/** [1.11 stage E] the Linux (SSH), Redfish and IPMI collectors (docs/design-1.11.md §13.5). */
export const E_LIMITS: Limit[] = [
  {
    key: 'infra_ssh_connect_timeout_s',
    def: 15,
    min: 1,
    max: 600,
    unit: 's',
    since: 'E',
    help: true,
  },
  {
    key: 'infra_ssh_command_timeout_s',
    def: 30,
    min: 1,
    max: 3600,
    unit: 's',
    since: 'E',
    help: true,
  },
  { key: 'infra_redfish_timeout_s', def: 15, min: 1, max: 600, unit: 's', since: 'E', help: true },
  { key: 'infra_redfish_max_members', def: 256, min: 1, max: 100_000, since: 'E', help: true },
  { key: 'infra_ipmi_timeout_s', def: 10, min: 1, max: 600, unit: 's', since: 'E', help: true },
  { key: 'infra_ipmi_retries', def: 1, min: 0, max: 10, since: 'E', help: true },
  { key: 'infra_ipmi_max_processes', def: 4, min: 1, max: 256, since: 'E', help: true },
];
/**
 * [infra-S6] / [infra-S7] keys that are not one application's collection setting: the probe timeout,
 * the cap of new bindings' first runs (f6edc6b) and the member checks per pass. [1.11 stage D] (H1)
 * the SQL Server, Exchange and SharePoint rows (`infra_sql_*`, `infra_exchange_*`,
 * `infra_sharepoint_*`, `infra_ldap_*`, `infra_psrp_*`) are no longer shown: the keys stay settings
 * of the server (api.md § [1.11 stage D] "What is removed").
 */
export const APP_SHARED_LIMITS: Limit[] = [
  { key: 'infra_probe_timeout_s', def: 10, min: 1, max: 120, unit: 's', since: 'S6' },
  { key: 'infra_first_run_concurrency', def: 4, min: 1, max: 1024, since: 'S6' },
  { key: 'infra_each_member_requests_max', def: 400, min: 1, max: 10_000, since: 'S7' },
];
/** [1.11 stage D] H1: the application settings no longer shown (also when the server lists them). */
export const HIDDEN_LIMIT_PREFIXES = [
  'infra_sql_',
  'infra_exchange_',
  'infra_sharepoint_',
  'infra_ldap_',
  'infra_psrp_',
] as const;
export const isHiddenLimit = (key: string) => HIDDEN_LIMIT_PREFIXES.some((p) => key.startsWith(p));

const KNOWN: Limit[] = [
  ...LIMITS,
  ...S1_LIMITS,
  ...S1_SHARED_LIMITS,
  ...S2_LIMITS,
  ...S3_LIMITS,
  ...E_LIMITS,
  ...APP_SHARED_LIMITS,
];

/** LIMITS (+ [infra-S1], [infra-S2]) plus any automatic key the server lists that this build does not know. */
export function limitsOf(auto: Automatic | null): Limit[] {
  const extra = Object.keys(auto ?? {})
    .filter((k) => !KNOWN.some((l) => l.key === k) && !isHiddenLimit(k))
    .map((key) => ({ key, def: null, min: null, max: null }));
  return [...KNOWN, ...extra];
}

/** The cap of new bindings' first runs (f6edc6b), shown with any area that creates bindings. */
export const FIRST_RUN_KEY = 'infra_first_run_concurrency';

export function limitShown(l: Limit, s: Record<string, unknown>): boolean {
  // [1.11 stage D] no area toggle any more: the section shows while infrastructure is in use, and a
  // row of a later slice is offered when the server has its key
  if (isHiddenLimit(l.key)) return false;
  return !l.since || l.key in s;
}

const fmt = (n: number, lang: string) => new Intl.NumberFormat(lang).format(n);

export function limitErrors(
  values: Record<string, string>,
  auto: Automatic | null = null,
): Record<
  string,
  'number' | 'range' | 'order' | 'orderAge' | 'orderMin' | 'orderMax' | 'required'
> {
  const out: Record<
    string,
    'number' | 'range' | 'order' | 'orderAge' | 'orderMin' | 'orderMax' | 'required'
  > = {};
  for (const l of limitsOf(auto)) {
    if (l.since && !(l.key in values)) continue; // not offered by this server
    const raw = (values[l.key] ?? '').trim();
    if (raw === '') {
      if (!auto?.[l.key]) out[l.key] = 'required';
      continue;
    }
    const n = Number(raw);
    if (!Number.isInteger(n)) out[l.key] = 'number';
    else if ((l.min !== null && n < l.min) || (l.max !== null && n > l.max)) out[l.key] = 'range';
  }
  const w = Number(values.infra_lag_warning_s);
  const c = Number(values.infra_lag_critical_s);
  if (
    !out.infra_lag_critical_s &&
    !out.infra_lag_warning_s &&
    values.infra_lag_critical_s &&
    c <= w
  )
    out.infra_lag_critical_s = 'order';
  return out;
}

/** [infra-S2] The in-page anchor of a limit row (`/settings?tab=features#<anchor>` opens the section). */
export const limitAnchor = (key: string) => `infra-limit-${key}`;

export function InfraLimits({ settings }: { settings: Settings }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const lang = i18n.language;
  const s = settings as unknown as Record<string, unknown>;
  const auto = automaticOf(settings);
  // a key added later is offered only by a server that has it (an older one would refuse it)
  // [infra-S1] / [infra-S2] the rows of a slice follow its area toggle (`limitShown`)
  const limits = limitsOf(auto).filter((l) => limitShown(l, s));
  const initial = useMemo(
    () =>
      Object.fromEntries(
        limits.map((l) => {
          if (auto?.[l.key]?.active) return [l.key, ''];
          const v = s[l.key];
          return [l.key, typeof v === 'number' ? String(v) : l.def !== null ? String(l.def) : ''];
        }),
      ) as Record<string, string>,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [settings],
  );
  // Only the user's unsaved edits are state; every other field shows the current settings answer.
  // (Seeding a full copy once from the first answer left the rows a later area toggle adds without a
  // value, and `values[key].trim()` below threw: the owner's blank page on a second infra switch.)
  const [edits, setEdits] = useState<Record<string, string>>({});
  const values = useMemo(() => ({ ...initial, ...edits }), [initial, edits]);
  // [1.9] decision 8 (as useServerForm): the server value each edited row had when the edit
  // started. Another admin's save of such a row keeps the edit and shows <ServerChangeNotice>
  // ("Load the change" drops the edits); rows not edited here always show the server value and
  // are never sent.
  const [editBase, setEditBase] = useState<Record<string, string>>({});
  const edit = (key: string, v: string) => {
    setEdits((e) => ({ ...e, [key]: v }));
    setEditBase((b) => (key in b ? b : { ...b, [key]: initial[key] ?? '' }));
  };
  const clearEdits = () => {
    setEdits({});
    setEditBase({});
  };
  const conflict = Object.keys(edits).some(
    (k) => k in editBase && (initial[k] ?? '') !== editBase[k] && edits[k] !== (initial[k] ?? ''),
  );
  const save = useSaveSettings();
  // [infra-S2] a link to one limit (`#infra-limit-<key>`) opens the section and scrolls to the row
  const ref = useRef<HTMLDetailsElement>(null);
  const { hash } = useLocation();
  useEffect(() => {
    if (!hash.startsWith('#infra-limit-')) return;
    const el = document.getElementById(hash.slice(1));
    if (!el || !ref.current) return;
    ref.current.open = true;
    el.scrollIntoView?.({ block: 'center' });
  }, [hash]);
  const errors = limitErrors(values, auto);
  const changed = limits.filter((l) => (values[l.key] ?? '') !== (initial[l.key] ?? ''));
  const body = Object.fromEntries(
    changed.map((l) => {
      const v = (values[l.key] ?? '').trim();
      return [l.key, v === '' ? null : Number(v)];
    }),
  );
  const label = (k: string, kind: 'name' | 'why') => {
    const t = ti(`limits.${kind}.${k}`);
    return t === `limits.${kind}.${k}` || t.endsWith(`.${k}`) ? (kind === 'name' ? k : '') : t;
  };
  return (
    <details ref={ref} className="group border-t border-line" data-testid="infra-limits">
      <summary className="cursor-pointer px-4 py-3 text-[13px] font-semibold uppercase tracking-wide text-ink-muted hover:text-ink">
        {ti('limits.title')}
      </summary>
      <div className="grid gap-4 px-4 pb-4">
        <p className="m-0 text-sm text-ink-muted">{ti('limits.intro')}</p>
        <ServerChangeNotice form={{ conflict, load: clearEdits }} />
        <div className="grid gap-4 md:grid-cols-2">
          {limits.map((l) => {
            const a = auto?.[l.key];
            const empty = (values[l.key] ?? '') === '';
            const err = errors[l.key];
            const unit = l.unit ? ti(`limits.unit.${l.unit}`) : '';
            return (
              <div
                key={l.key}
                id={limitAnchor(l.key)}
                className="scroll-mt-24"
                data-limit={l.key}
                data-automatic={a ? String(a.active) : undefined}
              >
                <Field
                  label={label(l.key, 'name')}
                  help={
                    l.help
                      ? { key: `help.infraLimits.${l.key}`, fieldId: `limit-input-${l.key}` }
                      : undefined
                  }
                  hint={
                    <>
                      {label(l.key, 'why')}{' '}
                      {l.min !== null && l.max !== null && (
                        <span className="whitespace-nowrap">
                          ({ti('limits.range', { min: fmt(l.min, lang), max: fmt(l.max, lang) })}
                          {l.def !== null && (
                            <> · {ti('limits.default', { value: fmt(l.def, lang) })}</>
                          )}
                          )
                        </span>
                      )}
                    </>
                  }
                >
                  <span className="flex items-center gap-2">
                    <Input
                      id={l.help ? `limit-input-${l.key}` : undefined}
                      type="number"
                      dir="ltr"
                      inputMode="numeric"
                      min={l.min ?? undefined}
                      max={l.max ?? undefined}
                      step={1}
                      value={values[l.key] ?? ''}
                      placeholder={
                        a ? ti('limits.automaticN', { n: fmt(a.value, lang) }) : undefined
                      }
                      onChange={(e) => edit(l.key, e.target.value)}
                      aria-invalid={!!err || undefined}
                      className="max-w-[12rem]"
                    />
                    {unit && <span className="text-sm text-ink-muted">{unit}</span>}
                  </span>
                </Field>
                {a && empty && (
                  <p className="m-0 mt-1 text-xs text-ink-muted" data-testid="limit-automatic">
                    {ti('limits.automaticN', { n: fmt(a.value, lang) })}
                  </p>
                )}
                {a && !empty && (
                  <p
                    className="m-0 mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-muted"
                    data-testid="limit-pinned"
                  >
                    {ti('limits.automaticIs', { n: fmt(a.value, lang) })}
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => edit(l.key, '')}
                      data-testid="limit-use-automatic"
                    >
                      {ti('limits.useAutomatic')}
                    </Button>
                  </p>
                )}
                {err && (
                  <p
                    role="alert"
                    className="m-0 mt-1 text-xs text-status-down"
                    data-testid="limit-error"
                  >
                    {ti(`limits.err.${err}`, {
                      min: fmt(l.min ?? 0, lang),
                      max: fmt(l.max ?? 0, lang),
                    })}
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
            onClick={() => save.mutate(body as unknown as SettingsInput, { onSuccess: clearEdits })}
            data-testid="limits-save"
          >
            {ti('limits.save')}
          </Button>
          <Button disabled={!changed.length} onClick={clearEdits}>
            {ti('limits.reset')}
          </Button>
        </div>
      </div>
    </details>
  );
}
