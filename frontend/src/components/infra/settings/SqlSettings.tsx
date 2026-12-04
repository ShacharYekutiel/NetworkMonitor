// [infra-S5] S5-F4: the SQL Server settings that are not plain numbers (architecture § IT.10.11;
// lead ruling): `infra_sql_backup_skip_databases` (owner item 19: names, one per line, at most 100,
// the count shown with the cap's reason), `infra_sql_job_failed_status` (item 21: warning | down) and
// `infra_sql_ag_device_auto` (item 22: a switch). Each row carries its reason; all are written through
// PUT /api/settings. Shown inside "Limits and tuning" while `infra_applications` is ON and the
// server has the key; the numeric S5 keys are rows of InfraLimits.
import { useMemo, useState } from 'react';
import type { Settings, SettingsInput } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { Toggle, useSaveSettings } from '../../features/common';
import { Button, cx, ErrorBox, Select, Textarea } from '../../ui';

export const SQL_SKIP_KEY = 'infra_sql_backup_skip_databases';
export const SQL_JOB_STATUS_KEY = 'infra_sql_job_failed_status';
export const SQL_AG_AUTO_KEY = 'infra_sql_ag_device_auto';
/** at most 100 names (IT.10.11) */
export const SQL_SKIP_MAX = 100;
const SKIP_DEFAULT = ['model', 'tempdb'];

/** The names of the textarea: one per line, trimmed, empty lines and repeats dropped. */
export function skipNames(text: string): string[] {
  return [
    ...new Set(
      text
        .split('\n')
        .map((x) => x.trim())
        .filter(Boolean),
    ),
  ];
}
/** A database name: up to 128 characters (sysname). */
export const skipNameBad = (n: string) => n.length > 128;

export function sqlSettingsShown(s: Record<string, unknown>): boolean {
  return s.feature_infra_applications_enabled === true;
}

function Row({
  k,
  children,
  label,
  why,
}: {
  k: string;
  label: string;
  why: string;
  children: React.ReactNode;
}) {
  return (
    <div id={`infra-limit-${k}`} className="grid scroll-mt-24 gap-1.5" data-limit={k}>
      <span className="text-[13.5px] font-medium">{label}</span>
      {children}
      <p className="m-0 text-xs text-ink-muted">{why}</p>
    </div>
  );
}

export function SqlSettings({ settings }: { settings: Settings }) {
  const ti = useInfraT();
  const s = settings as unknown as Record<string, unknown>;
  const hasSkip = SQL_SKIP_KEY in s;
  const hasJob = SQL_JOB_STATUS_KEY in s;
  const hasAuto = SQL_AG_AUTO_KEY in s;
  const init = useMemo(
    () => ({
      skip: (Array.isArray(s[SQL_SKIP_KEY]) ? (s[SQL_SKIP_KEY] as string[]) : SKIP_DEFAULT).join(
        '\n',
      ),
      job: s[SQL_JOB_STATUS_KEY] === 'down' ? 'down' : 'warning',
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [settings],
  );
  const [skip, setSkip] = useState(init.skip);
  const [job, setJob] = useState(init.job);
  const save = useSaveSettings();
  const auto = useSaveSettings({ toast: false });
  if (!sqlSettingsShown(s) || !(hasSkip || hasJob || hasAuto)) return null;
  const names = skipNames(skip);
  const tooMany = names.length > SQL_SKIP_MAX;
  const bad = names.filter(skipNameBad);
  const skipChanged = hasSkip && skipNames(skip).join('\n') !== skipNames(init.skip).join('\n');
  const jobChanged = hasJob && job !== init.job;
  const body = {
    ...(skipChanged ? { [SQL_SKIP_KEY]: names } : {}),
    ...(jobChanged ? { [SQL_JOB_STATUS_KEY]: job } : {}),
  };
  const autoOn = s[SQL_AG_AUTO_KEY] === true;
  return (
    <section className="grid gap-4 border-t border-line pt-4" data-testid="sql-settings">
      <h4 className="m-0 text-[13px] font-semibold text-ink-muted">{ti('s5.settings.title')}</h4>
      {hasSkip && (
        <Row
          k={SQL_SKIP_KEY}
          label={ti(`limits.name.${SQL_SKIP_KEY}`)}
          why={ti(`limits.why.${SQL_SKIP_KEY}`)}
        >
          <Textarea
            rows={4}
            value={skip}
            onChange={(e) => setSkip(e.target.value)}
            dir="ltr"
            spellCheck={false}
            className="max-w-md font-mono text-[12.5px]"
            aria-label={ti(`limits.name.${SQL_SKIP_KEY}`)}
            aria-invalid={tooMany || bad.length > 0 || undefined}
            data-testid="sql-skip"
          />
          <span
            className={cx('text-xs', tooMany ? 'text-status-down' : 'text-ink-muted')}
            data-testid="sql-skip-count"
          >
            {ti('s5.settings.skipCount', { n: names.length, max: SQL_SKIP_MAX })}
            {tooMany && <> — {ti('s5.settings.skipTooMany', { max: SQL_SKIP_MAX })}</>}
          </span>
          {bad.length > 0 && (
            <span className="text-xs text-status-down" data-testid="sql-skip-bad">
              {ti('s5.settings.skipBad')}
            </span>
          )}
        </Row>
      )}
      {hasJob && (
        <Row
          k={SQL_JOB_STATUS_KEY}
          label={ti(`limits.name.${SQL_JOB_STATUS_KEY}`)}
          why={ti(`limits.why.${SQL_JOB_STATUS_KEY}`)}
        >
          <Select
            value={job}
            onChange={(e) => setJob(e.target.value)}
            className="max-w-[16rem]"
            aria-label={ti(`limits.name.${SQL_JOB_STATUS_KEY}`)}
            data-testid="sql-job-status"
          >
            <option value="warning">{ti('s5.settings.jobWarning')}</option>
            <option value="down">{ti('s5.settings.jobDown')}</option>
          </Select>
        </Row>
      )}
      {(hasSkip || hasJob) && (
        <div className="grid gap-2">
          <ErrorBox error={save.error} />
          <div>
            <Button
              variant="primary"
              disabled={(!skipChanged && !jobChanged) || tooMany || bad.length > 0}
              busy={save.isPending}
              onClick={() => save.mutate(body as unknown as SettingsInput)}
              data-testid="sql-settings-save"
            >
              {ti('limits.save')}
            </Button>
          </div>
        </div>
      )}
      {hasAuto && (
        <Row
          k={SQL_AG_AUTO_KEY}
          label={ti(`limits.name.${SQL_AG_AUTO_KEY}`)}
          why={ti(`limits.why.${SQL_AG_AUTO_KEY}`)}
        >
          <span className="flex items-center gap-2" data-testid="sql-ag-auto" data-on={autoOn}>
            <Toggle
              checked={autoOn}
              onChange={(on) => auto.mutate({ [SQL_AG_AUTO_KEY]: on } as unknown as SettingsInput)}
              label={ti(`limits.name.${SQL_AG_AUTO_KEY}`)}
              busy={auto.isPending}
            />
            <span className={cx('text-xs', autoOn ? 'text-status-up' : 'text-ink-muted')}>
              {autoOn ? ti('s5.settings.agAutoOn') : ti('s5.settings.agAutoOff')}
            </span>
          </span>
          <ErrorBox error={auto.error} />
        </Row>
      )}
    </section>
  );
}
