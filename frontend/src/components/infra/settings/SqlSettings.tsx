// [infra-S5] S5-F4: the SQL Server settings that are not plain numbers (architecture § IT.10.11;
// lead ruling): `infra_sql_backup_skip_databases` (owner item 19: names, one per line, at most 100,
// the count shown with the cap's reason), `infra_sql_job_failed_status` (item 21: warning | down) and
// `infra_sql_ag_device_auto` (item 22: a switch). Each row carries its reason; all are written through
// PUT /api/settings. Shown inside "Limits and tuning" while `infra_applications` is ON and the
// server has the key; the numeric S5 keys are rows of InfraLimits.
// [infra-S5] owner item 40: `infra_sql_privilege_skip_dbs` — an RE2 rule (≤ 200 characters,
// case-insensitive, searched in the name) of databases the rights check does not enter; "" = every
// database. The server checks the pattern (lookaround / backreferences → 422, shown at the field).
import { useMemo } from 'react';
import { isApiError } from '../../../api/client';
import { SQL_PRIVILEGE_SKIP_KEY, SQL_PRIVILEGE_SKIP_MAX } from '../../../api/infraSql';
import type { Settings, SettingsInput } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { Toggle, useSaveSettings } from '../../features/common';
import { Button, cx, ErrorBox, Input, Select, Textarea } from '../../ui';
import { useServerForm } from '../../../hooks/serverForm';
import { ServerChangeNotice } from '../../ServerChangeNotice';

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

/** The server's 422 message for one settings key (`loc` ending in the key), else null. */
export function settingError(e: unknown, key: string): string | null {
  if (!isApiError(e) || !e.details) return null;
  const d = (e.details as { loc?: unknown[]; msg?: string }[]).find(
    (x) => Array.isArray(x.loc) && x.loc[x.loc.length - 1] === key,
  );
  return d ? (d.msg ?? e.message) : null;
}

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
  const hasRule = SQL_PRIVILEGE_SKIP_KEY in s;
  const init = useMemo(
    () => ({
      skip: (Array.isArray(s[SQL_SKIP_KEY]) ? (s[SQL_SKIP_KEY] as string[]) : SKIP_DEFAULT).join(
        '\n',
      ),
      job: s[SQL_JOB_STATUS_KEY] === 'down' ? 'down' : 'warning',
      rule: typeof s[SQL_PRIVILEGE_SKIP_KEY] === 'string' ? (s[SQL_PRIVILEGE_SKIP_KEY] as string) : '',
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [settings],
  );
  // [1.9] useServerForm (decision 8): another admin's save never replaces unsaved input (the
  // <ServerChangeNotice> offers to load it); Save sends only what was changed here (vs `form.base`)
  const form = useServerForm(init);
  const [skip, setSkip] = form.field('skip');
  const [job, setJob] = form.field('job');
  const [rule, setRule] = form.field('rule');
  const base = form.base;
  const save = useSaveSettings();
  const auto = useSaveSettings({ toast: false });
  if (!sqlSettingsShown(s) || !(hasSkip || hasJob || hasAuto || hasRule)) return null;
  const names = skipNames(skip);
  const tooMany = names.length > SQL_SKIP_MAX;
  const bad = names.filter(skipNameBad);
  const skipChanged = hasSkip && skipNames(skip).join('\n') !== skipNames(base.skip).join('\n');
  const jobChanged = hasJob && job !== base.job;
  const ruleChanged = hasRule && rule.trim() !== base.rule.trim();
  const ruleTooLong = rule.trim().length > SQL_PRIVILEGE_SKIP_MAX;
  const ruleError = settingError(save.error, SQL_PRIVILEGE_SKIP_KEY);
  const body = {
    ...(skipChanged ? { [SQL_SKIP_KEY]: names } : {}),
    ...(jobChanged ? { [SQL_JOB_STATUS_KEY]: job } : {}),
    ...(ruleChanged ? { [SQL_PRIVILEGE_SKIP_KEY]: rule.trim() } : {}),
  };
  const autoOn = s[SQL_AG_AUTO_KEY] === true;
  return (
    <section className="grid gap-4 border-t border-line pt-4" data-testid="sql-settings">
      <h4 className="m-0 text-[13px] font-semibold text-ink-muted">{ti('s5.settings.title')}</h4>
      <ServerChangeNotice form={form} />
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
      {hasRule && (
        <Row
          k={SQL_PRIVILEGE_SKIP_KEY}
          label={ti(`limits.name.${SQL_PRIVILEGE_SKIP_KEY}`)}
          why={ti(`limits.why.${SQL_PRIVILEGE_SKIP_KEY}`)}
        >
          <Input
            dir="ltr"
            spellCheck={false}
            value={rule}
            placeholder="^(SharePoint_|WSS_Content|SP_Content)"
            onChange={(e) => setRule(e.target.value)}
            className="max-w-md font-mono text-[12.5px]"
            aria-label={ti(`limits.name.${SQL_PRIVILEGE_SKIP_KEY}`)}
            aria-invalid={ruleTooLong || !!ruleError || undefined}
            data-testid="sql-priv-skip"
          />
          <span
            className={cx('text-xs', ruleTooLong ? 'text-status-down' : 'text-ink-muted')}
            data-testid="sql-priv-skip-len"
          >
            {ti('s5.settings.ruleLen', { n: rule.trim().length, max: SQL_PRIVILEGE_SKIP_MAX })}
            {' · '}
            {rule.trim() === '' ? ti('s5.settings.ruleEmpty') : ti('s5.settings.ruleHow')}
          </span>
          {ruleError && (
            <span role="alert" className="text-xs text-status-down" data-testid="sql-priv-skip-error">
              <bdi dir="auto">{ruleError}</bdi>
            </span>
          )}
        </Row>
      )}
      {(hasSkip || hasJob || hasRule) && (
        <div className="grid gap-2">
          {!ruleError && <ErrorBox error={save.error} />}
          <div>
            <Button
              variant="primary"
              disabled={(!skipChanged && !jobChanged && !ruleChanged) || tooMany || bad.length > 0 || ruleTooLong}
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
