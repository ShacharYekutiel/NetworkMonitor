// [infra-S7] S7-F4: the SharePoint settings that are not plain numbers (architecture § IT.12.12):
// `infra_sharepoint_app_pools_ignore` (owner item 36: application pools left stopped on purpose,
// one per line, at most 100, the count shown with the cap's reason), `infra_sharepoint_app_pool_
// stopped_status` (item 36: warning | down) and `infra_sharepoint_member_auto` (item 35: a switch —
// off = a newly seen server of the farm is offered, on = linked automatically with one event). Each
// row carries its reason; all are written through PUT /api/settings. Shown inside "Limits and
// tuning" while `infra_applications` is ON and the server has the key; the numeric S7 keys are rows
// of InfraLimits.
import { useMemo } from 'react';
import type { Settings, SettingsInput } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { Toggle, useSaveSettings } from '../../features/common';
import { Button, cx, ErrorBox, Select, Textarea } from '../../ui';
import { skipNames } from './SqlSettings';
import { useServerForm } from '../../../hooks/serverForm';
import { ServerChangeNotice } from '../../ServerChangeNotice';

export const SP_POOLS_KEY = 'infra_sharepoint_app_pools_ignore';
export const SP_POOL_STATUS_KEY = 'infra_sharepoint_app_pool_stopped_status';
export const SP_MEMBER_AUTO_KEY = 'infra_sharepoint_member_auto';
/** at most 100 names (IT.12.12) */
export const SP_POOLS_MAX = 100;
const POOLS_DEFAULT = ['SharePoint Web Services Root'];
/** a generous bound on a pool name in the browser (the server checks its own rule) */
export const POOL_NAME_MAX = 256;

function Row({ k, label, why, children }: { k: string; label: string; why: string; children: React.ReactNode }) {
  return (
    <div id={`infra-limit-${k}`} className="grid scroll-mt-24 gap-1.5" data-limit={k}>
      <span className="text-[13.5px] font-medium">{label}</span>
      {children}
      <p className="m-0 text-xs text-ink-muted">{why}</p>
    </div>
  );
}

export function SharePointSettings({ settings }: { settings: Settings }) {
  const ti = useInfraT();
  const s = settings as unknown as Record<string, unknown>;
  const hasPools = SP_POOLS_KEY in s;
  const hasStatus = SP_POOL_STATUS_KEY in s;
  const hasAuto = SP_MEMBER_AUTO_KEY in s;
  const init = useMemo(
    () => ({
      pools: (Array.isArray(s[SP_POOLS_KEY]) ? (s[SP_POOLS_KEY] as string[]) : POOLS_DEFAULT).join('\n'),
      status: s[SP_POOL_STATUS_KEY] === 'warning' ? 'warning' : 'down',
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [settings],
  );
  // [1.9] useServerForm (decision 8): another admin's save never replaces unsaved input (the
  // <ServerChangeNotice> offers to load it); Save sends only what was changed here (vs `form.base`)
  const form = useServerForm(init);
  const [pools, setPools] = form.field('pools');
  const [status, setStatus] = form.field('status');
  const save = useSaveSettings();
  const auto = useSaveSettings({ toast: false });
  if (s.feature_infra_applications_enabled !== true || !(hasPools || hasStatus || hasAuto)) return null;
  const names = skipNames(pools);
  const tooMany = names.length > SP_POOLS_MAX;
  const bad = names.filter((n) => n.length > POOL_NAME_MAX);
  const poolsChanged = hasPools && names.join('\n') !== skipNames(form.base.pools).join('\n');
  const statusChanged = hasStatus && status !== form.base.status;
  const body = {
    ...(poolsChanged ? { [SP_POOLS_KEY]: names } : {}),
    ...(statusChanged ? { [SP_POOL_STATUS_KEY]: status } : {}),
  };
  const autoOn = s[SP_MEMBER_AUTO_KEY] === true;
  return (
    <section className="grid gap-4 border-t border-line pt-4" data-testid="sp-settings">
      <h4 className="m-0 text-[13px] font-semibold text-ink-muted">{ti('s7.settings.title')}</h4>
      <ServerChangeNotice form={form} />
      {hasPools && (
        <Row k={SP_POOLS_KEY} label={ti(`limits.name.${SP_POOLS_KEY}`)} why={ti(`limits.why.${SP_POOLS_KEY}`)}>
          <Textarea
            rows={4}
            value={pools}
            onChange={(e) => setPools(e.target.value)}
            dir="ltr"
            spellCheck={false}
            className="max-w-md font-mono text-[12.5px]"
            aria-label={ti(`limits.name.${SP_POOLS_KEY}`)}
            aria-invalid={tooMany || bad.length > 0 || undefined}
            data-testid="sp-pools"
          />
          <span className={cx('text-xs', tooMany ? 'text-status-down' : 'text-ink-muted')} data-testid="sp-pools-count">
            {ti('s7.settings.poolsCount', { n: names.length, max: SP_POOLS_MAX })}
            {tooMany && <> — {ti('s7.settings.poolsTooMany', { max: SP_POOLS_MAX })}</>}
          </span>
          {bad.length > 0 && (
            <span className="text-xs text-status-down" data-testid="sp-pools-bad">
              {ti('s7.settings.poolsBad', { max: POOL_NAME_MAX })}
            </span>
          )}
        </Row>
      )}
      {hasStatus && (
        <Row k={SP_POOL_STATUS_KEY} label={ti(`limits.name.${SP_POOL_STATUS_KEY}`)} why={ti(`limits.why.${SP_POOL_STATUS_KEY}`)}>
          <Select
            value={status}
            onChange={(e) => setStatus(e.target.value)}
            className="max-w-[16rem]"
            aria-label={ti(`limits.name.${SP_POOL_STATUS_KEY}`)}
            data-testid="sp-pool-status"
          >
            <option value="down">{ti('s7.settings.statusDown')}</option>
            <option value="warning">{ti('s7.settings.statusWarning')}</option>
          </Select>
        </Row>
      )}
      {(hasPools || hasStatus) && (
        <div className="grid gap-2">
          <ErrorBox error={save.error} />
          <div>
            <Button
              variant="primary"
              disabled={(!poolsChanged && !statusChanged) || tooMany || bad.length > 0}
              busy={save.isPending}
              onClick={() => save.mutate(body as unknown as SettingsInput)}
              data-testid="sp-settings-save"
            >
              {ti('limits.save')}
            </Button>
          </div>
        </div>
      )}
      {hasAuto && (
        <Row k={SP_MEMBER_AUTO_KEY} label={ti(`limits.name.${SP_MEMBER_AUTO_KEY}`)} why={ti(`limits.why.${SP_MEMBER_AUTO_KEY}`)}>
          <span className="flex items-center gap-2" data-testid="sp-member-auto" data-on={autoOn}>
            <Toggle
              checked={autoOn}
              onChange={(on) => auto.mutate({ [SP_MEMBER_AUTO_KEY]: on } as unknown as SettingsInput)}
              label={ti(`limits.name.${SP_MEMBER_AUTO_KEY}`)}
              busy={auto.isPending}
            />
            <span className={cx('text-xs', autoOn ? 'text-status-up' : 'text-ink-muted')}>
              {autoOn ? ti('s7.settings.autoOn') : ti('s7.settings.autoOff')}
            </span>
          </span>
          <ErrorBox error={auto.error} />
        </Row>
      )}
    </section>
  );
}
