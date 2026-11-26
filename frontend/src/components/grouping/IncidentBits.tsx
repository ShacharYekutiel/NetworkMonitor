// [grouping] Small pieces of the device-incident UI: state / situation tags, the device banner,
// the sensor's "covered by device incident #12" line and the tree badge.
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../api/endpoints';
import type {
  DeviceIncidentCloseReason,
  DeviceIncidentKind,
  DeviceIncidentRef,
  DeviceIncidentState,
  Sensor,
} from '../../api/types';
import { coverage, incidentKindTone, incidentStateTone, isCollecting } from '../../lib/grouping';
import { IncidentIcon } from '../icons';
import { BANNER, BANNER_TONE, TAG, TAG_TONE, cx } from '../ui';

export function IncidentStateTag({
  state,
  closeReason,
}: {
  state: DeviceIncidentState;
  closeReason?: DeviceIncidentCloseReason | null;
}) {
  const { t } = useTranslation();
  return (
    <span
      className={cx(TAG, TAG_TONE[incidentStateTone(state)])}
      title={closeReason ? t(`di.closeReason.${closeReason}`) : undefined}
      data-testid="incident-state"
      data-state={state}
    >
      {t(`di.state.${state}`)}
    </span>
  );
}

export function IncidentKindTag({ kind }: { kind: DeviceIncidentKind | null }) {
  const { t } = useTranslation();
  return (
    <span
      className={cx(TAG, TAG_TONE[incidentKindTone(kind)])}
      data-testid="incident-kind"
      data-kind={kind ?? 'none'}
    >
      {t(`di.kind.${kind ?? 'none'}`)}
    </span>
  );
}

/** Device page: the device's accepting (else newest active) incident, a link to it. */
export function DeviceIncidentBanner({
  incident,
  linked,
}: {
  incident: DeviceIncidentRef | null | undefined;
  /** `?incident=12` of a notification link: that incident when it is not the active one */
  linked?: number | null;
}) {
  const { t } = useTranslation();
  if (!incident && !linked) return null;
  return (
    <div className="grid gap-2">
      {incident && (
        <div
          className={cx(
            BANNER,
            isCollecting(incident.state) ? BANNER_TONE.info : BANNER_TONE.error,
            'flex flex-wrap items-center gap-x-3 gap-y-1.5',
          )}
          data-testid="device-incident-banner"
          data-incident-id={incident.id}
        >
          <IncidentIcon size={16} className="shrink-0" />
          <span className="min-w-0 flex-1">
            {isCollecting(incident.state)
              ? t('di.bannerCollecting', { id: incident.id })
              : t('di.banner', {
                  id: incident.id,
                  kind: t(`di.kind.${incident.kind ?? 'none'}`),
                  failing: incident.failing_count,
                  count: incident.member_count,
                  state: t(`di.state.${incident.state}`),
                })}
          </span>
          <Link
            to={`/device-incidents/${incident.id}`}
            className="font-medium text-accent-ink hover:underline"
            data-testid="device-incident-open"
          >
            {t('di.open')}
          </Link>
        </div>
      )}
      {linked && linked !== incident?.id && (
        <div className={cx(BANNER, BANNER_TONE.neutral, 'flex flex-wrap items-center gap-3')}>
          <span className="min-w-0 flex-1">{t('di.fromLink', { id: linked })}</span>
          <Link
            to={`/device-incidents/${linked}`}
            className="font-medium text-accent-ink hover:underline"
            data-testid="device-incident-linked"
          >
            {t('di.open')}
          </Link>
        </div>
      )}
    </div>
  );
}

/**
 * Sensor page: "Covered by device incident #12" (a listed member of an active incident), or
 * "Covered by the incident acknowledgement" when the incident is acknowledged and the sensor's
 * own acknowledgement is not set.
 */
export function SensorIncidentLine({ sensor }: { sensor: Sensor }) {
  const { t } = useTranslation();
  const id = sensor.device_incident_id ?? null;
  const inc = useQuery({
    queryKey: qk.deviceIncident(id ?? 0),
    queryFn: () => endpoints.deviceIncident(id as number),
    enabled: !!id,
  });
  if (!id) return null;
  const c = coverage(sensor, inc.data);
  return (
    <p
      className="m-0 inline-flex flex-wrap items-center gap-1.5 text-[13.5px] text-ink-muted"
      data-testid="sensor-incident"
      data-coverage={c}
    >
      <IncidentIcon size={14} className="shrink-0 text-accent-ink" />
      <Link to={`/device-incidents/${id}`} className="font-medium text-accent-ink hover:underline">
        {c === 'incidentAck' ? t('di.coveredAck', { id }) : t('di.covered', { id })}
      </Link>
    </p>
  );
}

/** Tree device row: a small stack icon while the device has an active incident. */
export function TreeIncidentBadge({
  incident,
}: {
  incident: DeviceIncidentRef | null | undefined;
}) {
  const { t } = useTranslation();
  if (!incident) return null;
  const label = t('di.treeBadge', { id: incident.id, state: t(`di.state.${incident.state}`) });
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      data-testid="tree-incident-badge"
      className={cx(
        'inline-flex shrink-0',
        isCollecting(incident.state) ? 'text-accent-ink' : 'text-status-down',
      )}
    >
      <IncidentIcon size={12} />
    </span>
  );
}
