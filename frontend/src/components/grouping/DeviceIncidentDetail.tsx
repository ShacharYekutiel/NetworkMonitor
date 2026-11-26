// [grouping] One device incident (GET /api/device-incidents/{id}): facts, members with their roles
// and statuses, "joins until", the messages timeline, and acknowledge / unacknowledge for admins.
// Viewers see the same page read-only (no buttons that would answer 403).
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../api/endpoints';
import type { DeviceIncident, DeviceIncidentMember } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { errorMessage } from '../../lib/errors';
import { useFeature } from '../../hooks/features';
import { formatDateTime, formatLogTime, formatRelative, formatShortTime } from '../../lib/format';
import {
  canAcknowledgeIncident,
  isCollecting,
  isListed,
  memberPhase,
  secondsText,
  sortMembers,
} from '../../lib/grouping';
import { AckDetails } from '../Acknowledge';
import { EventKindLabel, StatusTransition, useEventMessage } from '../EventList';
import { CheckIcon } from '../icons';
import { SeverityTag, Timeline, TimelineEntry } from '../kit';
import { ColumnsMenu, DataTable, labelOf, useDataTable, type DataColumn } from '../kitTable';
import { StatusBadge } from '../Status';
import { useToast } from '../toast';
import {
  Button,
  Card,
  Empty,
  ErrorBox,
  Field,
  KeyValue,
  Modal,
  Notice,
  TAG,
  TAG_TONE,
  Textarea,
  cx,
} from '../ui';
import { IncidentKindTag, IncidentStateTag } from './IncidentBits';
import { useNow } from '../alerts/PendingNotification';
import { groupingValueText } from './GroupingOverride';

function invalidate(qc: ReturnType<typeof useQueryClient>, i: DeviceIncident) {
  qc.setQueryData(qk.deviceIncident(i.id), i);
  void qc.invalidateQueries({ queryKey: ['device-incidents'] });
  void qc.invalidateQueries({ queryKey: qk.device(i.device_id) });
  void qc.invalidateQueries({ queryKey: ['sensors'] });
  void qc.invalidateQueries({ queryKey: ['sensor'] });
  void qc.invalidateQueries({ queryKey: qk.dashboard });
  void qc.invalidateQueries({ queryKey: qk.tree });
  void qc.invalidateQueries({ queryKey: ['events'] });
}

/** Admins: acknowledge (with a comment) / remove the acknowledgement. */
function IncidentAckActions({ incident }: { incident: DeviceIncident }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [comment, setComment] = useState('');
  const ack = useMutation({
    mutationFn: () => endpoints.acknowledgeDeviceIncident(incident.id, comment.trim()),
    onSuccess: (i) => {
      invalidate(qc, i);
      toast.push('success', t('di.acknowledged'));
      setOpen(false);
    },
  });
  const unack = useMutation({
    mutationFn: () => endpoints.unacknowledgeDeviceIncident(incident.id),
    onSuccess: (i) => invalidate(qc, i),
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });
  return (
    <>
      {canAcknowledgeIncident(incident) && (
        <Button
          variant="primary"
          onClick={() => {
            setComment('');
            ack.reset();
            setOpen(true);
          }}
          data-testid="incident-ack"
        >
          <CheckIcon size={14} /> {t('di.ack')}
        </Button>
      )}
      {incident.acknowledgement && incident.active && (
        <Button busy={unack.isPending} onClick={() => unack.mutate()} data-testid="incident-unack">
          {t('di.unack')}
        </Button>
      )}
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={t('di.ackTitle', { id: incident.id })}
        testId="incident-ack-dialog"
        footer={
          <>
            <Button onClick={() => setOpen(false)}>{t('common.cancel')}</Button>
            <Button
              variant="primary"
              busy={ack.isPending}
              onClick={() => ack.mutate()}
              data-testid="incident-ack-confirm"
            >
              {t('di.ack')}
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <p className="m-0 text-sm text-ink-muted">{t('di.ackHint')}</p>
          <Field label={t('di.ackComment')}>
            <Textarea
              rows={2}
              maxLength={1000}
              value={comment}
              dir="auto"
              onChange={(e) => setComment(e.target.value)}
              data-testid="incident-ack-comment"
            />
          </Field>
          <ErrorBox error={ack.error} />
        </div>
      </Modal>
    </>
  );
}

/** "join silently until 12:00" / "no longer accepts new sensors" */
function JoinsText({ i }: { i: DeviceIncident }) {
  const { t } = useTranslation();
  if (!i.accepting) return <span data-testid="incident-joins">{t('di.notAccepting')}</span>;
  if (isCollecting(i.state))
    return <span data-testid="incident-joins">{t('di.joinsCollecting')}</span>;
  return (
    <span data-testid="incident-joins">
      {i.joins_until
        ? t('di.joinsUntil', { time: formatDateTime(i.joins_until) })
        : t('di.joinsNoLimit')}
    </span>
  );
}

/** Collecting: the countdown to the decision. */
function DecideCountdown({ at }: { at: string }) {
  const { t } = useTranslation();
  const now = useNow();
  const left = Math.ceil((Date.parse(at) - now) / 1000);
  return (
    <span className="num" data-testid="incident-decide">
      {formatLogTime(at)}
      {left > 0 && <span className="text-ink-muted"> · {secondsText(t, left)}</span>}
    </span>
  );
}

function MembersCard({ members }: { members: DeviceIncidentMember[] }) {
  const { t } = useTranslation();
  const severityOn = useFeature('alert_severity');
  const cols: DataColumn<DeviceIncidentMember>[] = [
    {
      id: 'sensor',
      label: t('di.member.sensor'),
      minWidth: 150,
      title: (m) => m.sensor_name,
      cell: (m) =>
        m.exists ? (
          <Link
            to={`/sensors/${m.sensor_id}`}
            className="font-medium text-accent-ink hover:underline"
          >
            <bdi dir="auto">{m.sensor_name}</bdi>
          </Link>
        ) : (
          <span className="text-ink-muted">
            <bdi dir="auto">{m.sensor_name}</bdi> ({t('di.deleted')})
          </span>
        ),
    },
    {
      id: 'role',
      label: t('di.member.role'),
      width: 190,
      wrap: true,
      cell: (m) => (
        <span
          className={cx(TAG, isListed(m) ? TAG_TONE.accent : TAG_TONE.neutral)}
          data-testid="member-role"
          data-role={m.role}
        >
          {t(`di.role.${m.role}`)}
        </span>
      ),
    },
    {
      id: 'problem',
      label: t('di.member.problem'),
      width: 130,
      cell: (m) => <StatusBadge status={m.problem_status} />,
    },
    {
      id: 'now',
      label: t('di.member.now'),
      width: 170,
      wrap: true,
      cell: (m) =>
        memberPhase(m) === 'handedOver' ? (
          <Link
            to={`/device-incidents/${m.handed_over_to}`}
            className="text-accent-ink hover:underline"
          >
            {t('di.handedOver', { id: m.handed_over_to })}
          </Link>
        ) : m.status ? (
          <StatusBadge status={m.status} />
        ) : (
          '—'
        ),
    },
    ...(severityOn
      ? [
          {
            id: 'severity',
            label: t('severity.label'),
            width: 110,
            cell: (m: DeviceIncidentMember) => <SeverityTag severity={m.severity} />,
          },
        ]
      : []),
    {
      id: 'since',
      label: t('di.member.since'),
      width: 110,
      title: (m) => formatDateTime(m.problem_since),
      cell: (m) => <span className="num">{formatShortTime(m.problem_since)}</span>,
    },
    {
      id: 'recovered',
      label: t('di.member.recovered'),
      width: 110,
      title: (m) => (m.recovered_at ? formatDateTime(m.recovered_at) : undefined),
      cell: (m) => (
        <span className="num">{m.recovered_at ? formatShortTime(m.recovered_at) : '—'}</span>
      ),
    },
    {
      id: 'ack',
      label: t('di.member.ack'),
      width: 140,
      cell: (m) =>
        m.acknowledged ? (
          <span className="inline-flex items-center gap-1 text-ack" data-testid="member-acked">
            <CheckIcon size={13} />
            {m.acked_via_incident ? t('di.ackedViaIncident') : t('di.yes')}
          </span>
        ) : (
          '—'
        ),
    },
  ];
  const layout = useDataTable('device-incident-members', cols);
  return (
    <Card
      title={t('di.members')}
      bodyClassName="p-0"
      actions={<ColumnsMenu layout={layout} labelOf={(id) => labelOf(cols, id)} />}
    >
      {members.length ? (
        <DataTable
          layout={layout}
          columns={layout.columns}
          rows={sortMembers(members)}
          rowKey={(m) => m.sensor_id}
          testId="incident-members"
          cardsWhenNarrow
        />
      ) : (
        <Empty>{t('sensors.none')}</Empty>
      )}
    </Card>
  );
}

function MessagesCard({ incident }: { incident: DeviceIncident }) {
  const { t } = useTranslation();
  const message = useEventMessage();
  const items = incident.messages ?? [];
  const sent = items.filter((e) => e.kind === 'notification_sent').length;
  return (
    <Card
      title={t('di.messages')}
      actions={
        <span className="text-sm text-ink-muted" data-testid="incident-messages-sent">
          {t('di.messagesSent', { count: sent })}
        </span>
      }
      bodyClassName="px-[22px] pb-1.5 pt-0 max-sm:px-3"
    >
      {items.length ? (
        <Timeline label={t('di.messages')} testId="incident-messages">
          {items.map((ev) => (
            <TimelineEntry
              key={ev.id}
              testId="incident-message"
              time={formatShortTime(ev.time)}
              timeTitle={formatDateTime(ev.time)}
              tone={ev.new_status ?? 'neutral'}
              title={
                <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-1">
                  <EventKindLabel kind={ev.kind} />
                  {ev.sensor_name && ev.sensor_id && (
                    <Link
                      to={`/sensors/${ev.sensor_id}`}
                      className="text-accent-ink hover:underline"
                    >
                      <bdi dir="auto">{ev.sensor_name}</bdi>
                    </Link>
                  )}
                  <StatusTransition ev={ev} />
                </span>
              }
            >
              <span dir="auto">{message(ev)}</span>
            </TimelineEntry>
          ))}
        </Timeline>
      ) : (
        <Empty>{t('di.noMessages')}</Empty>
      )}
    </Card>
  );
}

export function DeviceIncidentDetail({ incident: i }: { incident: DeviceIncident }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const severityOn = useFeature('alert_severity');
  // channel names: admins only (the channel list is an admin endpoint); viewers see the count
  const channels = useQuery({
    queryKey: qk.channels,
    queryFn: endpoints.channels,
    enabled: isAdmin && i.notified_channel_ids.length > 0,
  });
  const chName = (id: number) => channels.data?.items.find((c) => c.id === id)?.name ?? `#${id}`;
  const facts = [
    {
      k: t('di.facts.device'),
      v: (
        <Link to={`/devices/${i.device_id}`} className="text-accent-ink hover:underline">
          <bdi dir="ltr">{i.device_name}</bdi>
        </Link>
      ),
    },
    {
      k: t('di.facts.group'),
      v: (
        <Link to={`/groups/${i.group_id}`} className="text-accent-ink hover:underline">
          <bdi dir="auto">{i.group_name}</bdi>
        </Link>
      ),
    },
    { k: t('di.facts.problemSince'), v: formatDateTime(i.problem_since) },
    { k: t('di.facts.opened'), v: formatDateTime(i.opened_at) },
    ...(i.decide_at && isCollecting(i.state)
      ? [{ k: t('di.facts.decideAt'), v: <DecideCountdown at={i.decide_at} /> }]
      : []),
    ...(i.notified_at ? [{ k: t('di.facts.notifiedAt'), v: formatDateTime(i.notified_at) }] : []),
    ...(i.update_sent_at
      ? [{ k: t('di.facts.updateSentAt'), v: formatDateTime(i.update_sent_at) }]
      : []),
    ...(i.partial_sent_at
      ? [{ k: t('di.facts.partialSentAt'), v: formatDateTime(i.partial_sent_at) }]
      : []),
    ...(i.closed_at
      ? [
          {
            k: t('di.facts.closedAt'),
            v: `${formatDateTime(i.closed_at)}${i.close_reason ? ` · ${t(`di.closeReason.${i.close_reason}`)}` : ''}`,
          },
        ]
      : []),
    { k: t('di.facts.joins'), v: <JoinsText i={i} />, testId: 'incident-joins-row' },
    {
      k: t('di.facts.snapshot'),
      v: t('di.snapshotValue', {
        n: i.min_sensors,
        w: groupingValueText(t, 'window_s', i.window_s),
        a: groupingValueText(t, 'join_max_age_h', i.join_max_age_h),
      }),
    },
    {
      k: t('di.facts.channels'),
      v:
        isAdmin && channels.data
          ? i.notified_channel_ids.map(chName).join(', ') || '—'
          : i.notified_channel_ids.length
            ? t('di.channelsCount', { count: i.notified_channel_ids.length })
            : '—',
    },
    ...(severityOn && i.severity
      ? [{ k: t('di.facts.severity'), v: <SeverityTag severity={i.severity} /> }]
      : []),
  ];
  return (
    <div className="space-y-4" data-testid="device-incident" data-state={i.state}>
      <div className="flex flex-wrap items-center gap-2">
        <IncidentStateTag state={i.state} closeReason={i.close_reason} />
        <IncidentKindTag kind={i.kind} />
        <span className="num text-sm text-ink-muted" data-testid="incident-counts">
          {isCollecting(i.state)
            ? t('di.heldCount', {
                count: (i.members ?? []).filter((m) => m.role === 'held').length,
              })
            : t('di.sensorsCount', { failing: i.failing_count, count: i.member_count })}
        </span>
        {isAdmin && (
          <span className="ms-auto flex flex-wrap gap-2">
            <IncidentAckActions incident={i} />
          </span>
        )}
      </div>
      {i.acknowledgement && (
        <Notice tone="success" className="text-sm">
          <span data-testid="incident-acknowledgement">
            <b className="me-1 font-medium">{t('di.acknowledged')}</b>
            <AckDetails ack={i.acknowledgement} />
          </span>
        </Notice>
      )}
      {isCollecting(i.state) && i.decide_at && (
        <Notice className="text-sm">
          {t('di.collecting', { time: formatShortTime(i.decide_at) })} (
          {formatRelative(i.decide_at)})
        </Notice>
      )}
      <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]">
        <Card>
          <KeyValue items={facts} />
        </Card>
        <MembersCard members={i.members ?? []} />
      </div>
      <MessagesCard incident={i} />
    </div>
  );
}
