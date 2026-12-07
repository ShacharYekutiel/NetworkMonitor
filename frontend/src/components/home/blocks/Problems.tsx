// [dash-D1] Block `problems`: the problems list with the severity chips and the `?rule=` filter.
// Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { useEffect } from 'react';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { Sensor } from '../../../api/types';
import { ExplainButton } from '../../assistant/ExplainButton';
import { AckAction } from '../../Acknowledge';
import { IncidentIcon } from '../../icons';
import { SeverityTag } from '../../kit';
import { SeverityCountChips, SeverityMappingInfo } from '../../severity/Severity';
import { useEntityMenu } from '../../treemenu/TreeContextMenu';
import { PendingLine, showsPending } from '../../alerts/PendingNotification';
import { cx, ErrorBox, GroupList, GroupTitle, ListRow } from '../../ui';
import { useAuth } from '../../../hooks/auth';
import { useLocalizeMessage } from '../../../hooks/localize';
import { elapsed } from '../../../lib/homeMap';
import { STATUS_DOT, statusClass } from '../../../lib/status';
import { toggleSeverity } from '../../../lib/severity';
import { Section } from './Section';
import { useHomeDashboard, useNow, useProblemFilters } from './shared';

export function ProblemRow({ s, now, severity }: { s: Sensor; now: number; severity?: boolean }) {
  const { t } = useTranslation();
  const menu = useEntityMenu();
  const { isAdmin } = useAuth();
  const localize = useLocalizeMessage();
  const e = elapsed(s.last_status_change_at, now);
  return (
    <li
      {...menu({ kind: 'sensor', id: s.id })}
      className="flex items-center gap-3.5 px-5 py-3.5"
      data-testid="problem-row"
    >
      <span
        aria-label={t(`status.${s.status}`)}
        title={t(`status.${s.status}`)}
        className={cx('h-2.5 w-2.5 shrink-0 rounded-full', statusClass(s.status, STATUS_DOT))}
      />
      {/* the status word with the colour (status never by colour alone) */}
      <span className="sr-only">{t(`status.${s.status}`)}</span>
      <span className="grid min-w-0 flex-1">
        <span className="flex min-w-0 items-baseline gap-1.5 text-[15.5px]">
          <Link
            {...menu({ kind: 'device', id: s.device_id })}
            to={`/devices/${s.device_id}`}
            dir="ltr"
            className="truncate font-medium text-ink no-underline hover:underline [font-family:var(--font-display)]"
          >
            {s.device_name}
          </Link>
          <span className="text-ink-subtle">·</span>
          <Link to={`/sensors/${s.id}`} className="truncate text-ink no-underline hover:underline">
            {s.name}
          </Link>
        </span>
        <span dir="auto" className="truncate text-[13.5px] text-ink-muted">
          {localize(s.status_message, s.status_message_l10n) || t(`status.${s.status}`)}
        </span>
        {/* [grouping] held notification with its countdown */}
        {showsPending(s) && <PendingLine pending={s.pending_notification} compact />}
      </span>
      {severity && <SeverityTag severity={s.severity} />}
      {/* [grouping] covered by a device incident */}
      {s.device_incident_id ? (
        <Link
          to={`/device-incidents/${s.device_incident_id}`}
          className="inline-flex shrink-0 text-accent-ink"
          title={t('di.covered', { id: s.device_incident_id })}
          aria-label={t('di.covered', { id: s.device_incident_id })}
          data-testid="problem-incident"
        >
          <IncidentIcon size={15} />
        </Link>
      ) : null}
      {e && (
        <span className="num shrink-0 text-[13px] font-medium text-ink-muted" dir="ltr">
          {'clock' in e ? e.clock : t('home.days', { count: e.days })}
        </span>
      )}
      {isAdmin && (
        <span className="inline-flex shrink-0 items-center gap-1">
          <ExplainButton sensorId={s.id} />
          <AckAction sensor={s} />
        </span>
      )}
    </li>
  );
}

/**
 * `scrollToRule`: scroll to the list once the `?rule=` problems arrive. Today's page keeps its own
 * effect for that (same timing as before the split) and passes false.
 */
export function Problems({ scrollToRule = true }: { scrollToRule?: boolean }) {
  const { t } = useTranslation();
  const now = useNow();
  const { data } = useHomeDashboard();
  const { sevCounts, sevFilter, setSevFilter, filtered, ruleFilter, ruleProblems, clearRule } =
    useProblemFilters(data);
  useEffect(() => {
    if (scrollToRule && ruleFilter !== null && ruleProblems.data)
      document.getElementById('nm-problems')?.scrollIntoView({ block: 'start' });
  }, [scrollToRule, ruleFilter, ruleProblems.data]);
  if (!data) return null;
  const n = data.problem_sensors.length;
  return (
    <Section id="nm-problems">
      <GroupTitle
        action={
          <span className="inline-flex items-center gap-3">
            {sevCounts && n > 0 && <SeverityMappingInfo />}
            <Link to="/events" className="text-ink-muted no-underline hover:text-ink">
              {t('home.all')}
            </Link>
          </span>
        }
      >
        {t('dashboard.problems')}
      </GroupTitle>
      {sevCounts && n > 0 && (
        <SeverityCountChips
          counts={sevCounts}
          countsAll={data.severity_counts}
          selected={sevFilter}
          onToggle={(s) => setSevFilter(toggleSeverity(sevFilter, s))}
          onClear={() => setSevFilter([])}
        />
      )}
      {ruleFilter !== null ? (
        <div data-testid="rule-problems">
          <p className="mb-2 flex flex-wrap items-center gap-2 text-[13px] text-ink-muted">
            <span>{t('existing.dashboardFilter', { id: ruleFilter })}</span>
            <button
              type="button"
              onClick={clearRule}
              className="text-accent-ink underline"
              data-testid="rule-problems-clear"
            >
              {t('existing.clearFilter')}
            </button>
          </p>
          <GroupList>
            {(ruleProblems.data?.items ?? []).map((s) => (
              <ProblemRow key={s.id} s={s} now={now} severity={!!sevCounts} />
            ))}
            {ruleProblems.data && !ruleProblems.data.items.length && (
              <ListRow title={t('existing.none')} />
            )}
            {ruleProblems.isLoading && <ListRow title={t('common.loading')} />}
          </GroupList>
          <ErrorBox error={ruleProblems.error} />
        </div>
      ) : n > 0 && sevFilter.length > 0 ? (
        <GroupList>
          {(filtered.data?.items ?? []).map((s) => (
            <ProblemRow key={s.id} s={s} now={now} severity />
          ))}
          {filtered.data && !filtered.data.items.length && (
            <ListRow title={t('severity.noMatch')} />
          )}
          {filtered.isLoading && <ListRow title={t('common.loading')} />}
        </GroupList>
      ) : n > 0 ? (
        <GroupList>
          {data.problem_sensors.map((s) => (
            <ProblemRow key={s.id} s={s} now={now} severity={!!sevCounts} />
          ))}
        </GroupList>
      ) : (
        <GroupList>
          <ListRow dot="bg-status-up" title={t('home.allGood')} subtitle={t('dashboard.allGood')} />
        </GroupList>
      )}
    </Section>
  );
}
