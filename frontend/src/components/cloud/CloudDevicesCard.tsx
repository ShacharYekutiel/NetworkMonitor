// [1.11 stage I, H12] Settings → Cloud → *Cloud devices* (shown while `cloud_inventory` is ON):
// the setting `cloud_inventory_devices_enabled` (OFF by default: the device list as in 1.10) and
// the matches waiting for approval. Machines (instances) and gateways (NAT, transit, VPN) join an
// existing device by themselves only when both the address and the name match one device; any
// other match waits here: *Same device* joins it to the chosen candidate, *Separate device* gives
// the cloud resource a device of its own. No sensor is ever created for a cloud device.
import { useState, type FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import type { Settings, SettingsInput } from '../../api/types';
import type { CloudDevice } from '../../api/typesAwsInventory';
import { useAuth } from '../../hooks/auth';
import { cardAnchor } from '../../lib/settingsIndex';
import { useSettingsForm } from '../features/common';
import { ServerChangeNotice } from '../ServerChangeNotice';
import { useToast } from '../toast';
import { Button, Card, Checkbox, Empty, ErrorBox, Loading, Select, Table, td, th } from '../ui';

const PENDING_PAGE = 50;

function devicesOn(s: Settings): boolean {
  return (s as unknown as Record<string, unknown>).cloud_inventory_devices_enabled === true;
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
      <td className={td}>{t(`cloudDevices.reason.${d.reason ?? 'ambiguous'}`)}</td>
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
  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    submit((v) => ({ cloud_inventory_devices_enabled: v.on }) as unknown as SettingsInput);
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
