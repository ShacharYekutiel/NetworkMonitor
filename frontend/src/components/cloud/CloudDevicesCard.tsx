// [1.11 stage I, H12] Settings → Cloud → *Cloud devices* (shown while `cloud_inventory` is ON):
// the setting `cloud_inventory_devices_enabled` (OFF by default: the device list as in 1.10) and
// the matches waiting for approval. Machines (instances) and gateways (NAT, transit, VPN) join an
// existing device by themselves only when both the address and the name match one device; any
// other match waits here: *Same device* joins it to the chosen candidate, *Separate device* gives
// the cloud resource a device of its own. No sensor is ever created for a cloud device.
// [1.11 cloud fixes] B: a name-only match has one candidate: "Only the name matches", not "Several
// devices match". C: turning the setting ON refreshes the inventory at once (the server queues it);
// the card says "Refreshing…" while it runs, else when the next refresh is due.
import { useEffect, useRef, useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import type { Settings, SettingsInput } from '../../api/types';
import type { CloudDevice, CloudInventoryStatus } from '../../api/typesAwsInventory';
import { useAuth } from '../../hooks/auth';
import { formatDateTime } from '../../lib/format';
import { cardAnchor } from '../../lib/settingsIndex';
import { INVENTORY_POLL_MS, inventoryBusy } from '../aws/AwsInventoryCard';
import { useSettingsForm } from '../features/common';
import { ServerChangeNotice } from '../ServerChangeNotice';
import { useToast } from '../toast';
import { Button, Card, Checkbox, Empty, ErrorBox, Loading, Select, Table, td, th } from '../ui';

const PENDING_PAGE = 50;

function devicesOn(s: Settings): boolean {
  return (s as unknown as Record<string, unknown>).cloud_inventory_devices_enabled === true;
}

/** The reason shown for a pending match: `ambiguous` with one candidate is a name-only match. */
export function reasonKey(d: Pick<CloudDevice, 'reason' | 'candidates'>): string {
  if (d.reason === 'ambiguous' && d.candidates.length === 1) return 'name_only';
  return d.reason ?? 'ambiguous';
}

/** The earliest next timed refresh of the enabled accounts (null when none is known). */
function nextRefresh(s: CloudInventoryStatus | undefined): string | null {
  const all = (s?.accounts ?? [])
    .filter((a) => a.enabled && a.next_refresh)
    .map((a) => a.next_refresh as string)
    .sort();
  return all[0] ?? null;
}

function PendingRow({ d }: { d: CloudDevice }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [pick, setPick] = useState<string>(d.candidates[0] ? String(d.candidates[0].id) : '');
  const done = (key: string) => {
    toast.push('success', t(key));
    void qc.invalidateQueries({ queryKey: ['cloud-devices'] });
  };
  const approve = useMutation({
    mutationFn: () => endpointsAwsInventory.approveDevice(d.id, Number(pick)),
    onSuccess: () => done('cloudDevices.approved'),
  });
  const reject = useMutation({
    mutationFn: () => endpointsAwsInventory.rejectDevice(d.id),
    onSuccess: () => done('cloudDevices.rejected'),
  });
  const selectId = `cd-pick-${d.id}`;
  return (
    <tr data-testid={`cloud-device-pending-${d.id}`}>
      <td className={td}>
        <bdi>{d.name || d.resource_id}</bdi>
        <div className="text-xs text-ink-muted" dir="ltr">
          {d.resource_id} · {d.account_id} · {d.location}
        </div>
      </td>
      <td className={td}>{t(`cloudDevices.type.${d.type}`, { defaultValue: d.type })}</td>
      <td className={td} dir="ltr">
        {d.ips.join(', ') || '—'}
      </td>
      <td className={td} data-reason={reasonKey(d)}>
        {t(`cloudDevices.reason.${reasonKey(d)}`)}
      </td>
      <td className={td}>
        <label htmlFor={selectId} className="sr-only">
          {t('cloudDevices.col.candidate')}
        </label>
        <Select
          id={selectId}
          value={pick}
          onChange={(e) => setPick(e.target.value)}
          data-testid={`cloud-device-pick-${d.id}`}
        >
          {d.candidates.map((c) => (
            <option key={c.id} value={String(c.id)}>
              {c.name ?? `#${c.id}`}
            </option>
          ))}
        </Select>
        <ErrorBox error={approve.error ?? reject.error} className="mt-1" />
      </td>
      <td className={td}>
        <div className="flex flex-wrap justify-end gap-2">
          <Button
            size="sm"
            variant="primary"
            onClick={() => approve.mutate()}
            busy={approve.isPending}
            disabled={!pick || reject.isPending}
            data-testid={`cloud-device-approve-${d.id}`}
          >
            {t('cloudDevices.approve')}
          </Button>
          <Button
            size="sm"
            onClick={() => reject.mutate()}
            busy={reject.isPending}
            disabled={approve.isPending}
            data-testid={`cloud-device-reject-${d.id}`}
          >
            {t('cloudDevices.reject')}
          </Button>
        </div>
      </td>
    </tr>
  );
}

export function CloudDevicesCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const { form, save, submit } = useSettingsForm(settings, (s) => ({ on: devicesOn(s) }));
  const q = useQuery({
    queryKey: qkAwsInventory.devices({ link: 'pending' }),
    queryFn: () => endpointsAwsInventory.devices({ link: 'pending', page_size: PENDING_PAGE }),
    enabled: isAdmin,
  });
  const all = useQuery({
    queryKey: qkAwsInventory.devices({}),
    queryFn: () => endpointsAwsInventory.devices({ page_size: 1 }),
    enabled: isAdmin,
  });
  const qc = useQueryClient();
  const on = devicesOn(settings);
  const status = useQuery({
    queryKey: qkAwsInventory.status,
    queryFn: endpointsAwsInventory.status,
    enabled: on,
    refetchInterval: (query) => (inventoryBusy(query.state.data) ? INVENTORY_POLL_MS : false),
  });
  const busy = on && inventoryBusy(status.data);
  // a refresh that just ended linked new machines / matches: reread the lists
  // the list is re-read when a refresh ends: busy → idle, or a newer last refresh (a fast refresh
  // can begin and end between two status polls)
  const lastRefresh = (status.data?.accounts ?? [])
    .map((a) => a.last_refresh ?? '')
    .reduce((m, v) => (v > m ? v : m), '');
  const wasBusy = useRef(false);
  const seen = useRef<string | null>(null);
  useEffect(() => {
    const ended = wasBusy.current && !busy;
    const newer = seen.current !== null && lastRefresh !== seen.current;
    if (ended || newer) void qc.invalidateQueries({ queryKey: ['cloud-devices'] });
    wasBusy.current = busy;
    if (status.data) seen.current = lastRefresh;
  }, [busy, lastRefresh, status.data, qc]);
  const next = on ? nextRefresh(status.data) : null;
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    submit((v) => ({ cloud_inventory_devices_enabled: v.on }) as unknown as SettingsInput, {
      // turned ON: the server queued a refresh of every enabled account
      onSuccess: () => void qc.invalidateQueries({ queryKey: qkAwsInventory.status }),
    });
  };
  const pending = q.data?.items ?? [];
  return (
    <Card title={t('cloudDevices.title')} anchor={cardAnchor('cloudDevices')} bodyClassName="p-0">
      <div data-testid="cloud-devices-card">
        <form onSubmit={onSubmit} className="space-y-3 px-[22px] pb-4">
          <ServerChangeNotice form={form} />
          <p className="m-0 text-xs text-ink-muted">{t('cloudDevices.intro')}</p>
          <div data-anchor="setting-cloud_inventory_devices_enabled">
            <Checkbox
              label={t('cloudDevices.settingLabel')}
              checked={form.values.on}
              onChange={(v) => form.setValues({ on: v })}
              disabled={!isAdmin}
              help="help.cloud.devicesEnabled"
            />
          </div>
          {on && (busy || next) && (
            <p
              className="m-0 text-xs text-ink-muted"
              data-testid="cloud-devices-refresh"
              data-state={busy ? 'refreshing' : 'idle'}
              aria-live="polite"
            >
              {busy
                ? t('cloudDevices.refreshing')
                : t('cloudDevices.nextRefresh', { time: formatDateTime(next) })}
            </p>
          )}
          <ErrorBox error={save.error} />
          {isAdmin && (
            <div className="flex justify-end">
              <Button type="submit" variant="primary" busy={save.isPending}>
                {t('common.save')}
              </Button>
            </div>
          )}
        </form>
        {isAdmin && (
          <>
            <h3 className="m-0 px-[22px] pb-2 text-[14px] font-semibold text-ink">
              {t('cloudDevices.pendingTitle', { n: q.data?.pending ?? 0 })}
            </h3>
            {all.data && (
              <p
                className="m-0 px-[22px] pb-2 text-xs text-ink-muted"
                data-testid="cloud-devices-total"
              >
                {t('cloudDevices.total', { n: Math.max(0, all.data.total - all.data.pending) })}
              </p>
            )}
            {q.isLoading && <Loading />}
            <ErrorBox error={q.error} className="m-4" />
            {q.data && pending.length === 0 && <Empty>{t('cloudDevices.noPending')}</Empty>}
            {pending.length > 0 && (
              <Table>
                <thead>
                  <tr>
                    <th className={th}>{t('cloudDevices.col.resource')}</th>
                    <th className={th}>{t('cloudDevices.col.type')}</th>
                    <th className={th}>{t('cloudDevices.col.addresses')}</th>
                    <th className={th}>{t('cloudDevices.col.reason')}</th>
                    <th className={th}>{t('cloudDevices.col.candidate')}</th>
                    <th className={th} />
                  </tr>
                </thead>
                <tbody>
                  {pending.map((d) => (
                    <PendingRow key={d.id} d={d} />
                  ))}
                </tbody>
              </Table>
            )}
          </>
        )}
      </div>
    </Card>
  );
}
