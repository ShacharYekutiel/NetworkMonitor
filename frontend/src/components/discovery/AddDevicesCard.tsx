// [1.11 stage G] "Add devices" in one place (dup 6; design-1.11 §11.2 item 3): the Discovery page opens
// with one card that lists every way to add devices, each with one line on when to use it — one device
// (the device form), scan a network (the scan form below), import from Active Directory (the AD import
// dialog, while infrastructure is in use), vCenter virtual machines (the VM list, while in use), and
// devices seen on the network (New devices, while that feature is ON). The contextual shortcuts
// (home, tree, group page, topology) stay and open the same device form.
import { useState, type ReactNode } from 'react';
import { Link, useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../../hooks/auth';
import { useFeatures } from '../../hooks/features';
import { useInfraFeature } from '../../hooks/infraFeatures';
import { DeviceFormModal } from '../EntityForms';
import { AdImportDialog } from '../infra/adimport/AdImportDialog';
import { Button, Card } from '../ui';

/** The ways offered, in order (pure: which are shown). */
export function addDeviceWays(o: {
  admin: boolean;
  servers: boolean;
  vms: boolean;
  newDevices: boolean;
}): ('device' | 'scan' | 'ad' | 'vms' | 'seen')[] {
  return [
    'device',
    'scan',
    ...(o.admin && o.servers ? (['ad'] as const) : []),
    ...(o.vms ? (['vms'] as const) : []),
    ...(o.newDevices ? (['seen'] as const) : []),
  ];
}

/** The id of the scan form's card on the Discovery page (the "Scan a network" way scrolls to it). */
export const NEW_SCAN_ANCHOR = 'new-scan';

export function AddDevicesCard() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { isAdmin } = useAuth();
  const { features } = useFeatures();
  const servers = useInfraFeature('infra_servers').on;
  const vms = useInfraFeature('infra_virtualization').on;
  const [device, setDevice] = useState(false);
  const [ad, setAd] = useState(false);
  const ways = addDeviceWays({
    admin: isAdmin,
    servers,
    vms,
    newDevices: features.new_device_alerts === true,
  });
  const action: Record<(typeof ways)[number], ReactNode> = {
    device: (
      <Button size="sm" onClick={() => setDevice(true)} data-testid="add-devices-device">
        {t('addDevices.device.action')}
      </Button>
    ),
    scan: (
      <Button
        size="sm"
        onClick={() =>
          document
            .getElementById(NEW_SCAN_ANCHOR)
            ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
        }
        data-testid="add-devices-scan"
      >
        {t('addDevices.scan.action')}
      </Button>
    ),
    ad: (
      <Button size="sm" onClick={() => setAd(true)} data-testid="ad-import-open">
        {t('addDevices.ad.action')}
      </Button>
    ),
    vms: (
      <Link
        to="/infra/vms"
        className="text-[13.5px] text-accent-ink hover:underline"
        data-testid="add-devices-vms"
      >
        {t('addDevices.vms.action')}
      </Link>
    ),
    seen: (
      <Link
        to="/new-devices"
        className="text-[13.5px] text-accent-ink hover:underline"
        data-testid="add-devices-seen"
      >
        {t('addDevices.seen.action')}
      </Link>
    ),
  };
  return (
    <Card title={t('addDevices.title')}>
      <ul className="m-0 grid list-none gap-0 divide-y divide-line p-0" data-testid="add-devices">
        {ways.map((w) => (
          <li
            key={w}
            className="flex flex-wrap items-center gap-x-4 gap-y-2 py-2.5"
            data-testid={`add-devices-${w}-row`}
          >
            <div className="min-w-0 flex-1">
              <div className="text-[14px] font-medium">{t(`addDevices.${w}.title`)}</div>
              <div className="text-[13px] text-ink-muted">{t(`addDevices.${w}.when`)}</div>
            </div>
            <div className="shrink-0">{action[w]}</div>
          </li>
        ))}
      </ul>
      <DeviceFormModal
        open={device}
        onClose={() => setDevice(false)}
        onCreated={(d) => navigate(`/devices/${d.id}`)}
      />
      {ad && <AdImportDialog onClose={() => setAd(false)} />}
    </Card>
  );
}
