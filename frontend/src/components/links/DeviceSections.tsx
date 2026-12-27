// [1.11 stage D] What the device page shows (api.md § [1.11 stage D] `GET /api/devices/{id}/sections`):
// the tabs with matching data, the server cards by link, what the upgrade paused (holds) and the
// risks accepted on the device's sensors.
//  - Holds: "Paused on upgrade: the area switch was removed" per held link / sensor, with "Resume"
//    (admin). A link resumes through its ordinary state change (PATCH /api/bindings/{id}
//    {state: "active"}, which ends the hold); a detached sensor by enabling it.
//  - Risk acceptances: the sensor, who accepted and when (the upgrade or a user), linked to the
//    sensor's page where it is withdrawn.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { endpoints, qk } from '../../api/endpoints';
import { infraApi, qkInfra } from '../../api/infra';
import { qkLinks } from '../../api/links';
import { qkStageD, stageDApi, type DeviceHold, type DeviceSections } from '../../api/fewerToggles';
import { useAuth } from '../../hooks/auth';
import { formatDateTime } from '../../lib/format';
import { HelpTip } from '../HelpTip';
import { Banner } from '../kit';
import { useToast } from '../toast';
import { Button, ErrorBox } from '../ui';

export function useDeviceSections(deviceId: number) {
  return useQuery({
    queryKey: qkStageD.sections(deviceId),
    queryFn: () => stageDApi.sections(deviceId),
    retry: false,
    staleTime: 15_000,
  });
}

function HoldRow({
  hold,
  deviceId,
  name,
}: {
  hold: DeviceHold;
  deviceId: number;
  name: string | null;
}) {
  const { t, i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const resume = useMutation({
    mutationFn: async (): Promise<unknown> =>
      hold.kind === 'binding'
        ? infraApi.patchBinding(hold.id, { state: 'active' })
        : endpoints.updateSensor(hold.id, { enabled: true }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkStageD.sections(deviceId) });
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(deviceId) });
      void qc.invalidateQueries({ queryKey: qkLinks.links(deviceId) });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
      void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
      toast.push('success', t('links.hold.resumed'));
    },
  });
  const msg = hold.message_l10n?.[i18n.language.startsWith('he') ? 'he' : 'en'];
  const btnId = `hold-resume-${hold.kind}-${hold.id}`;
  return (
    <li className="grid gap-1" data-testid="device-hold" data-kind={hold.kind} data-id={hold.id}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-medium">
          {hold.kind === 'binding' ? (
            <bdi dir="auto">{name ?? t('links.hold.link', { id: hold.id })}</bdi>
          ) : (
            <Link to={`/sensors/${hold.id}`} className="text-accent-ink hover:underline">
              <bdi dir="auto">{name ?? t('links.hold.sensor', { id: hold.id })}</bdi>
            </Link>
          )}
        </span>
        <span className="text-[13px] text-ink-muted">
          {msg || t('links.hold.reason')}
          {hold.since && <> · {t('links.hold.since', { time: formatDateTime(hold.since) })}</>}
        </span>
        {isAdmin && (
          <span className="ms-auto inline-flex items-center gap-1">
            <Button
              size="sm"
              id={btnId}
              busy={resume.isPending}
              onClick={() => resume.mutate()}
              data-testid="hold-resume"
            >
              {t('links.hold.resume')}
            </Button>
            <HelpTip helpKey="help.device.holdResume" fieldId={btnId} />
          </span>
        )}
      </div>
      <ErrorBox error={resume.error} />
    </li>
  );
}

/** The links / sensors the 1.11 upgrade paused that are still paused. Nothing when there is none. */
export function HoldsBanner({
  sections,
  deviceId,
  nameOf,
}: {
  sections: DeviceSections | undefined;
  deviceId: number;
  nameOf: (h: DeviceHold) => string | null;
}) {
  const { t } = useTranslation();
  const holds = sections?.holds ?? [];
  if (!holds.length) return null;
  return (
    <section
      role="status"
      className="grid gap-2 rounded-lg bg-status-warning-soft px-4 py-3.5 text-[14.5px] text-ink"
      data-testid="device-holds"
    >
      <b className="inline-flex items-center gap-2 font-semibold">
        <span aria-hidden="true" className="text-status-warning">
          ▲
        </span>
        {t('links.hold.title', { count: holds.length })}
      </b>
      <p className="m-0 text-[13.5px] text-ink-muted">{t('links.hold.intro')}</p>
      <ul className="m-0 grid list-none gap-2 p-0 text-[14px]">
        {holds.map((h) => (
          <HoldRow key={`${h.kind}-${h.id}`} hold={h} deviceId={deviceId} name={nameOf(h)} />
        ))}
      </ul>
    </section>
  );
}

/** The risks accepted on this device's sensors (the Exchange management cmdlets). */
export function RiskAcceptanceList({ sections }: { sections: DeviceSections | undefined }) {
  const { t } = useTranslation();
  const items = (sections?.risk_acceptances ?? []).filter((r) => r.accepted);
  if (!items.length) return null;
  return (
    <Banner tone="down" title={t('risk.deviceTitle', { count: items.length })}>
      <span className="flex flex-col gap-1" data-testid="device-risks">
        {items.map((r) => (
          <span key={r.sensor_id} data-testid="device-risk" data-sensor={r.sensor_id}>
            <Link
              to={`/sensors/${r.sensor_id}`}
              className="font-medium text-accent-ink hover:underline"
            >
              <bdi dir="auto">{r.sensor_name}</bdi>
            </Link>
            {': '}
            {t(`risk.name.${r.risk}`)}
            {' · '}
            {r.origin === 'upgrade'
              ? t('risk.byUpgrade')
              : t('risk.by', {
                  user: r.accepted_by ?? '—',
                  time: r.accepted_at ? formatDateTime(r.accepted_at) : '—',
                })}
          </span>
        ))}
      </span>
    </Banner>
  );
}
