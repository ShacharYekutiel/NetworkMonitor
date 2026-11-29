// [if-noise] Device page: where the device's effective SNMP credentials come from, naming the group
// they are inherited from (a link), and a warning for the built-in default while SNMP sensors use it.
// [profiles] The text follows the credential origin (own profile / manual, inherited group with its
// profile or manual data) and carries the effective SNMP version when it is known.
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { Device, Sensor, SnmpVersion } from '../api/types';
import { useSensorTypes, useTree } from '../hooks/queries';
import { originText } from '../lib/credentials';
import { snmpSourceInfo } from '../lib/noise';
import { flattenGroups } from '../lib/tree';
import { BANNER, BANNER_TONE, cx } from './ui';

export function SnmpSourceLine({
  device,
  sensors,
  version,
}: {
  device: Device;
  sensors: Sensor[];
  /** [profiles] the effective SNMP version (useSnmpOriginVersion), null when not known */
  version?: SnmpVersion | null;
}) {
  const { t } = useTranslation();
  const tree = useTree();
  const types = useSensorTypes();
  const info = snmpSourceInfo(device, sensors, types.data);
  const origin = device.effective_snmp;
  const groupId =
    origin?.source === 'group'
      ? (origin.group_id ?? info.groupId)
      : info.source === 'group'
        ? info.groupId
        : null;
  const groupName =
    (origin?.source === 'group' ? origin.group_name : null) ??
    (groupId !== null
      ? flattenGroups(tree.data?.groups ?? []).find((x) => x.group.id === groupId)?.group.name
      : undefined);
  const versionText = version ? ` (${version})` : '';
  if (info.warn)
    return (
      <span
        className={cx(BANNER, BANNER_TONE.warning, 'py-1 text-xs')}
        data-testid="snmp-source"
        data-source="default"
        role="note"
      >
        <b className="font-semibold">{t('snmp.label')}:</b> {t('snmp.defaultWarning')}
      </span>
    );
  return (
    <span className="text-xs text-ink-muted" data-testid="snmp-source" data-source={info.source}>
      {t('snmp.label')}:{' '}
      {groupId !== null ? (
        <>
          {t('snmp.inheritedFrom')}{' '}
          <Link
            to={`/groups/${groupId}`}
            className="font-medium text-accent-ink hover:underline"
            data-testid="snmp-source-group"
          >
            <bdi dir="auto">{groupName ?? `#${groupId}`}</bdi>
          </Link>
          {origin?.mode === 'profile' && (
            <>
              {' · '}
              <bdi>
                {t('credMode.origin.profileSuffix', { profile: origin.profile_name ?? '' })}
              </bdi>
            </>
          )}
          {origin?.mode === 'manual' && <> · {t('credMode.origin.manualSuffix')}</>}
        </>
      ) : origin ? (
        <bdi>{originText(origin, t)}</bdi>
      ) : (
        t(`snmp.source.${info.source}`)
      )}
      {versionText}
    </span>
  );
}
