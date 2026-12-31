// [dash-D1] Block `problems`: the problems list with the severity chips and the `?rule=` filter.
// Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { useEffect } from 'react';
import { Link } from 'react-router';
import { Trans, useTranslation } from 'react-i18next';
import type { Sensor } from '../../../api/types';
import { ExplainButton } from '../../assistant/ExplainButton';
import { AckAction } from '../../Acknowledge';
import { IncidentIcon } from '../../icons';
import { SeverityTag } from '../../kit';
import { SeverityCountChips, SeverityMappingInfo } from '../../severity/Severity';
import { useEntityMenu } from '../../treemenu/TreeContextMenu';
import { PendingLine, showsPending } from '../../alerts/PendingNotification';
import { cx, ErrorBox, GroupList, GroupTitle, ListRow } from '../../ui';
import { useShell } from '../../shell/shellContext';
import { useAuth } from '../../../hooks/auth';
import { useLocalizeMessage } from '../../../hooks/localize';
import { elapsed } from '../../../lib/homeMap';
import { STATUS_DOT, statusClass } from '../../../lib/status';
import { toggleSeverity } from '../../../lib/severity';
import { Section } from './Section';
import { useHomeDashboard, useNow, useProblemFilters } from './shared';

/**
 * One "needs attention" row: status dot, device · sensor names and the message, then the severity
 * tag, the incident link, the elapsed time and the admin buttons. Below the sm breakpoint those
 * trailing items move to a second line under the text (QA 1.8.1: at 390px they kept their width
 * and squeezed the names to 0-4px and the message to 25px), and the device and sensor names stack
 * (no separator); each is cut with an ellipsis only when it is wider than the whole row.
 */
export function ProblemRow({ s, now, severity }: { s: Sensor; now: number; severity?: boolean }) {
  const { t } = useTranslation();
  const menu = useEntityMenu();
  const { isAdmin } = useAuth();
  const localize = useLocalizeMessage();
  const e = elapsed(s.last_status_change_at, now);
  return (
    <li
      {...menu({ kind: 'sensor', id: s.id })}
      className="flex items-center gap-3.5 px-5 py-3.5 max-sm:flex-wrap max-sm:gap-y-2"
      data-testid="problem-row"
    >
      <span
        aria-label={t(`status.${s.status}`)}
        title={t(`status.${s.status}`)}
        className={cx('h-2.5 w-2.5 shrink-0 rounded-full', statusClass(s.status, STATUS_DOT))}
      />
      {/* the status word with the colour (status never by colour alone) */}
      <span className="sr-only">{t(`status.${s.status}`)}</span>
      {/* narrow: the text takes the whole first line next to the dot (dot 10px + gap 14px) */}
      <span className="grid min-w-0 flex-1 max-sm:basis-[calc(100%-1.5rem)]">
        <span className="flex min-w-0 items-baseline gap-1.5 text-[15.5px] max-sm:flex-col max-sm:gap-0">
          <Link
            {...menu({ kind: 'device', id: s.device_id })}
            to={`/devices/${s.device_id}`}
            dir="ltr"
            className="max-w-full truncate font-medium text-ink no-underline hover:underline [font-family:var(--font-display)]"
          >
            {s.device_name}
          </Link>
          <span aria-hidden="true" className="text-ink-subtle max-sm:hidden">
            ·
          </span>
          <Link
            to={`/sensors/${s.id}`}
            className="max-w-full truncate text-ink no-underline hover:underline"
          >
            {s.name}
          </Link>
        </span>
        <span
          dir="auto"
          className="truncate text-[13.5px] text-ink-muted max-sm:line-clamp-2 max-sm:whitespace-normal max-sm:break-words"
          data-testid="problem-message"
        >
          {localize(s.status_message, s.status_message_l10n, s.status_message_code) ||
            t(`status.${s.status}`)}
        </span>
        {/* [grouping] held notification with its countdown */}
        {showsPending(s) && <PendingLine pending={s.pending_notification} compact />}
      </span>
      {/* narrow: a second line under the text, from the text's start edge */}
      <span className="flex shrink-0 items-center gap-3.5 empty:hidden max-sm:w-full max-sm:ps-6">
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
          <span className="inline-flex shrink-0 items-center gap-1 max-sm:ms-auto">
            <ExplainButton sensorId={s.id} />
            <AckAction sensor={s} />
          </span>
        )}
      </span>
    </li>
  );
}

/**
 * The last row of a capped problem list: "Showing 20 of N", then where the rest are, with the
 * device tree (opens the menu on Inventory, like the Devices quick action) and the Events page as
 * links. Wraps instead of an ellipsis (QA 1.8.1: the English line was cut at 390px).
 */
function ProblemsMore({ shown, total }: { shown: number; total: number }) {
  const { t } = useTranslation();
  const shell = useShell();
  const link = 'font-medium text-accent-ink underline-offset-2 hover:underline';
  return (
    <ListRow
      testId="problems-more"
      wrap
      title={t('home.problemsShown', { shown, total })}
      subtitle={
        <Trans
          i18nKey="home.problemsMore"
          components={{
            tree: (
              <button
                type="button"
                onClick={() => shell.openMenu('inventory')}
                className={cx(link, 'inline p-0 text-start')}
                data-testid="problems-more-tree"
              />
            ),
            events: <Link to="/events" className={link} data-testid="problems-more-events" />,
          }}
        />
      }
    />
  );
}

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
  // [1.8.1] the list holds at most 20: the server's exact count when it sends one
  const n = data.problem_count ?? data.problem_sensors.length;
  const shown = data.problem_sensors.length;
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
          {n > shown && <ProblemsMore shown={shown} total={n} />}
        </GroupList>
      ) : (
        <GroupList>
          <ListRow dot="bg-status-up" title={t('home.allGood')} subtitle={t('dashboard.allGood')} />
        </GroupList>
      )}
    </Section>
  );
}
