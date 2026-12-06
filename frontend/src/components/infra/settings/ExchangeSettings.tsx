// [infra-S6] S6-F4: the Exchange status choices of "Limits and tuning" (architecture § IT.11.13):
// `infra_exchange_db_not_preferred_status` (owner item 26) and `infra_exchange_maintenance_status`
// (item 27), each warning / down / off with its reason, written through PUT /api/settings. Shown while
// `infra_applications` is ON and the server has the key.
import { useMemo } from 'react';
import type { Settings, SettingsInput } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { useSaveSettings } from '../../features/common';
import { Button, ErrorBox, Select } from '../../ui';
import { useServerForm } from '../../../hooks/serverForm';
import { ServerChangeNotice } from '../../ServerChangeNotice';

export const EXCHANGE_STATUS_KEYS = [
  'infra_exchange_db_not_preferred_status',
  'infra_exchange_maintenance_status',
] as const;
const VALUES = ['warning', 'down', 'off'] as const;

export function ExchangeSettings({ settings }: { settings: Settings }) {
  const ti = useInfraT();
  const s = settings as unknown as Record<string, unknown>;
  const keys = EXCHANGE_STATUS_KEYS.filter((k) => k in s);
  const init = useMemo(
    () =>
      Object.fromEntries(
        EXCHANGE_STATUS_KEYS.map((k) => [
          k,
          (VALUES as readonly unknown[]).includes(s[k]) ? (s[k] as string) : 'warning',
        ]),
      ) as Record<string, string>,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [settings],
  );
  // [1.9] useServerForm (decision 8): another admin's save never replaces unsaved input (the
  // <ServerChangeNotice> offers to load it); Save sends only what was changed here (vs `form.base`)
  const form = useServerForm(init);
  const v = form.values;
  const setV = form.setValues;
  const save = useSaveSettings();
  if (s.feature_infra_applications_enabled !== true || keys.length === 0) return null;
  const changed = keys.filter((k) => v[k] !== form.base[k]);
  return (
    <section className="grid gap-4 border-t border-line pt-4" data-testid="exchange-settings">
      <h4 className="m-0 text-[13px] font-semibold text-ink-muted">{ti('s6.settings.title')}</h4>
      <ServerChangeNotice form={form} />
      {keys.map((k) => (
        <div key={k} id={`infra-limit-${k}`} className="grid scroll-mt-24 gap-1.5" data-limit={k}>
          <span className="text-[13.5px] font-medium">{ti(`limits.name.${k}`)}</span>
          <Select
            value={v[k]}
            onChange={(e) => setV({ ...v, [k]: e.target.value })}
            className="max-w-[16rem]"
            aria-label={ti(`limits.name.${k}`)}
            data-testid={`ex-status-${k}`}
          >
            {VALUES.map((x) => (
              <option key={x} value={x}>
                {ti(`s6.settings.status.${x}`)}
              </option>
            ))}
          </Select>
          <p className="m-0 text-xs text-ink-muted">{ti(`limits.why.${k}`)}</p>
        </div>
      ))}
      <ErrorBox error={save.error} />
      <div>
        <Button
          variant="primary"
          disabled={!changed.length}
          busy={save.isPending}
          onClick={() =>
            save.mutate(
              Object.fromEntries(changed.map((k) => [k, v[k]])) as unknown as SettingsInput,
            )
          }
          data-testid="ex-settings-save"
        >
          {ti('limits.save')}
        </Button>
      </div>
    </section>
  );
}
