// [infra-F0] IT-X4: the "Protections" subheading of Settings › Features › "Infrastructure and
// dashboards" (architecture § IT.3.12, api.md [infra-F0] "Infrastructure protections in Settings"),
// shown while any infra_* area toggle is ON. Four switches written through PUT /api/settings; turning
// on user SQL asks for confirmation repeating the warning (the read-only check is not a guarantee).
import { useState } from 'react';
import type { Settings, SettingsInput } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { Toggle, useSaveSettings } from '../../features/common';
import { ConfirmDialog, cx, ErrorBox } from '../../ui';

export const INFRA_PROTECTIONS_ANCHOR = 'infra-protections';
export const PROTECTIONS = [
  { key: 'infra_user_sql_allowed', def: false },
  { key: 'templates_auto_upgrade', def: false },
  { key: 'infra_auth_backoff_enabled', def: true },
  { key: 'infra_unknown_on_collection_failure', def: true },
] as const;
/** [infra-S1] shown only when the server's settings have the key (data-model § [infra-S1] Settings keys) */
export const S1_PROTECTIONS = [
  { key: 'infra_maintenance_follows_host', def: true },
  { key: 'infra_vsphere_block_excess_privileges', def: true },
] as const;
/** [infra-S2] shown only when the server's settings have the key (data-model § [infra-S2] Settings keys) */
export const S2_PROTECTIONS = [{ key: 'infra_storage_block_excess_privileges', def: true }] as const;
/** [infra-S3] shown only when the server's settings have the key (data-model § [infra-S3] Settings keys) */
export const S3_PROTECTIONS = [
  { key: 'infra_winrm_https_only', def: true },
  { key: 'infra_ntlm_allowed', def: false },
  { key: 'infra_winrm_block_excess_privileges', def: true },
] as const;
/** [infra-S5] shown only when the server's settings have the key (architecture § IT.10.11) */
export const S5_PROTECTIONS = [{ key: 'infra_sql_block_excess_privileges', def: true }] as const;
/** [infra-S6] shown only when the server's settings have the key (architecture § IT.11.13) */
export const S6_PROTECTIONS = [
  { key: 'infra_mgmt_cmdlets_block_excess', def: true },
  { key: 'infra_exchange_psrp_https_only', def: true },
] as const;
export type ProtectionKey =
  | (typeof PROTECTIONS)[number]['key']
  | (typeof S1_PROTECTIONS)[number]['key']
  | (typeof S2_PROTECTIONS)[number]['key']
  | (typeof S3_PROTECTIONS)[number]['key']
  | (typeof S5_PROTECTIONS)[number]['key']
  | (typeof S6_PROTECTIONS)[number]['key'];

/** The stored values; an absent key (an older server) reads as its default. */
export function protectionValues(s: object): Record<(typeof PROTECTIONS)[number]['key'], boolean> {
  const r = s as Record<string, unknown>;
  return Object.fromEntries(
    PROTECTIONS.map((p) => [p.key, typeof r[p.key] === 'boolean' ? (r[p.key] as boolean) : p.def]),
  ) as Record<(typeof PROTECTIONS)[number]['key'], boolean>;
}

/**
 * The rows shown: F0's, then the [infra-S1] ones the server has — only while `infra_virtualization`
 * is ON —, then the [infra-S2] ones — only while `infra_storage` is ON —, then the [infra-S3] ones —
 * only while `infra_servers` is ON (their defaults are protective, so nothing needs setting before
 * the toggle is turned on).
 */
function shownProtections(s: object): { key: ProtectionKey; on: boolean }[] {
  const r = s as Record<string, unknown>;
  const virt = r.feature_infra_virtualization_enabled === true;
  const storage = r.feature_infra_storage_enabled === true;
  const servers = r.feature_infra_servers_enabled === true;
  const apps = r.feature_infra_applications_enabled === true;
  return [
    ...PROTECTIONS,
    ...S1_PROTECTIONS.filter((p) => virt && p.key in r),
    ...S2_PROTECTIONS.filter((p) => storage && p.key in r),
    ...S3_PROTECTIONS.filter((p) => servers && p.key in r),
    ...S5_PROTECTIONS.filter((p) => apps && p.key in r),
    ...S6_PROTECTIONS.filter((p) => apps && p.key in r),
  ].map((p) => ({
    key: p.key,
    on: typeof r[p.key] === 'boolean' ? (r[p.key] as boolean) : p.def,
  }));
}

export function InfraProtections({ settings }: { settings: Settings }) {
  const ti = useInfraT();
  const rows = shownProtections(settings);
  const save = useSaveSettings({ toast: false });
  const [pending, setPending] = useState<ProtectionKey | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [errors, setErrors] = useState<Partial<Record<ProtectionKey, unknown>>>({});
  const write = (key: ProtectionKey, on: boolean) => {
    setPending(key);
    setErrors((e) => ({ ...e, [key]: null }));
    save.mutate({ [key]: on } as unknown as SettingsInput, {
      onError: (e) => setErrors((x) => ({ ...x, [key]: e })),
      onSettled: () => {
        setPending(null);
        setConfirm(false);
      },
    });
  };
  const toggle = (key: ProtectionKey, on: boolean) =>
    key === 'infra_user_sql_allowed' && on ? setConfirm(true) : write(key, on);
  return (
    <section id={INFRA_PROTECTIONS_ANCHOR} className="scroll-mt-24 border-t border-line" data-testid="infra-protections">
      <h3 className="m-0 px-4 pb-1 pt-3 text-[13px] font-semibold uppercase tracking-wide text-ink-muted">
        {ti('protect.title')}
      </h3>
      <ul className="divide-y divide-line">
        {rows.map(({ key, on: value }) => (
          <li key={key} className="flex items-start gap-3 px-4 py-3" data-protection={key}>
            <div className="pt-0.5">
              <Toggle checked={value} onChange={(on) => toggle(key, on)} label={ti(`protect.name.${key}`)} busy={pending === key} />
            </div>
            <div className="min-w-0 flex-1 space-y-0.5">
              <div className="flex flex-wrap items-baseline gap-2">
                <span className="font-medium">{ti(`protect.name.${key}`)}</span>
                <span className={cx('text-xs', value ? 'text-status-up' : 'text-ink-muted')}>
                  {value ? ti('protect.on') : ti('protect.off')}
                </span>
              </div>
              <p className={cx('text-sm', key === 'infra_user_sql_allowed' ? 'text-status-warning' : 'text-ink-muted')}>
                {ti(`protect.desc.${key}`)}
              </p>
              {!!errors[key] && <ErrorBox error={errors[key]} className="mt-1" />}
            </div>
          </li>
        ))}
      </ul>
      <ConfirmDialog
        open={confirm}
        title={ti('protect.confirmTitle')}
        message={ti('protect.desc.infra_user_sql_allowed')}
        confirmLabel={ti('protect.confirm')}
        onConfirm={() => write('infra_user_sql_allowed', true)}
        onClose={() => setConfirm(false)}
        busy={pending === 'infra_user_sql_allowed'}
      />
    </section>
  );
}
