// [1.11 stage E] The device's pinned SSH host key on the device page while the Linux collector is ON and
// config backup is OFF (with config backup ON the Config tab shows the same card): the Linux collector
// refuses a changed key until an administrator accepts it here (api.md § [1.11 stage E]).
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints3 } from '../../../api/endpoints3';
import type { Device } from '../../../api/types';
import { useFeatures } from '../../../hooks/features';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { HostKeyCard } from '../../configbackup/ConfigTab';
import { Card } from '../../ui';

export function LinuxHostKeyCard({ device }: { device: Device }) {
  const { t } = useTranslation();
  const linux = useInfraFeature('linux_ssh').on;
  const { features } = useFeatures();
  const show = linux && !features.config_backup;
  const key = ['ssh-host-key', device.id] as const;
  const q = useQuery({
    queryKey: key,
    queryFn: () => endpoints3.sshHostKey(device.id),
    enabled: show,
    retry: false,
  });
  if (!show || !q.data?.host_key) return null;
  return (
    <div data-testid="linux-host-key">
      <Card title={t('hostKey.title')}>
        <HostKeyCard
          device={device}
          s={q.data}
          queryKey={key}
          changedTextKey="hostKey.changedTextLinux"
        />
      </Card>
    </div>
  );
}
