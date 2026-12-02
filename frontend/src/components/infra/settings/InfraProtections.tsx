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
export type ProtectionKey = (typeof PROTECTIONS)[number]['key'];

/** The stored values; an absent key (an older server) reads as its default. */
export function protectionValues(s: object): Record<ProtectionKey, boolean> {
  const r = s as Record<string, unknown>;
  return Object.fromEntries(
    PROTECTIONS.map((p) => [p.key, typeof r[p.key] === 'boolean' ? (r[p.key] as boolean) : p.def]),
  ) as Record<ProtectionKey, boolean>;
}

export function InfraProtections({ settings }: { settings: Settings }) {
  const ti = useInfraT();
  const v = protectionValues(settings);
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
        {PROTECTIONS.map(({ key }) => (
          <li key={key} className="flex items-start gap-3 px-4 py-3" data-protection={key}>
            <div className="pt-0.5">
              <Toggle checked={v[key]} onChange={(on) => toggle(key, on)} label={ti(`protect.name.${key}`)} busy={pending === key} />
            </div>
            <div className="min-w-0 flex-1 space-y-0.5">
              <div className="flex flex-wrap items-baseline gap-2">
                <span className="font-medium">{ti(`protect.name.${key}`)}</span>
                <span className={cx('text-xs', v[key] ? 'text-status-up' : 'text-ink-muted')}>
                  {v[key] ? ti('protect.on') : ti('protect.off')}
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
