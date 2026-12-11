// [1.10.0] Owner item 8: Settings → General → New versions. OFF by default (no request of any kind
// while OFF); ON: at most one check per interval of the release page (or an internal mirror). A failed
// check is quiet: only the status line below says why, in plain language.
import { type FormEvent } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { Settings } from '../../api/types';
import { qkUpdateCheck, updateCheckApi, type UpdateCheckStatus } from '../../api/updateCheck';
import { formatDateTime } from '../../lib/format';
import { cardAnchor } from '../../lib/settingsIndex';
import { rangeProps, SETTING_RANGES } from '../../lib/settingsRanges';
import { useAuthOptional } from '../../hooks/auth';
import { useSettingsForm } from '../features/common';
import { ServerChangeNotice } from '../ServerChangeNotice';
import { Button, Card, ErrorBox, Field, Input, Switch } from '../ui';

export const UPDATE_CHECK_DEFAULT_URL =
  'https://api.github.com/repos/shacharyekutiel/networkmonitor/releases/latest';

/** The URL rules of the server (https, a host, no user name / password, no #fragment). */
export function updateUrlError(v: string): boolean {
  const s = v.trim();
  if (!s || /\s/.test(s)) return true;
  let u: URL;
  try {
    u = new URL(s);
  } catch {
    return true;
  }
  return u.protocol !== 'https:' || !u.hostname || !!u.username || !!u.password || !!u.hash;
}

function intervalError(v: string): boolean {
  const r = SETTING_RANGES.update_check_interval_h;
  const n = Number(v);
  return !/^\d+$/.test(v.trim()) || n < r.min || n > r.max;
}

/** The plain-language status line of the last check. */
export function UpdateCheckStatusLine({ s }: { s: UpdateCheckStatus }) {
  const { t } = useTranslation();
  let text: string;
  let tone = 'text-ink-muted';
  if (s.status === 'off') text = t('settings.updateCheck.statusOff');
  else if (s.status === 'never') text = t('settings.updateCheck.statusNever');
  else if (s.status === 'checking') text = t('settings.updateCheck.statusChecking');
  else if (s.status === 'failed') {
    tone = 'text-status-warning';
    const cause = s.cause
      ? t(`settings.updateCheck.cause.${s.cause}`, { status: s.http_status ?? '' })
      : '';
    text = t('settings.updateCheck.statusFailed', {
      time: formatDateTime(s.last_check_at),
      cause,
    });
  } else if (s.update_available && s.latest?.version) {
    text = t('settings.updateCheck.statusNewer', {
      time: formatDateTime(s.last_check_at),
      version: s.latest.version,
      current: s.current_version,
    });
  } else {
    text = t('settings.updateCheck.statusCurrent', {
      time: formatDateTime(s.last_check_at),
      current: s.current_version,
    });
  }
  return (
    <div className="grid gap-0.5 text-sm" role="status" data-testid="update-check-status">
      <span className={tone} data-status={s.status} data-cause={s.cause ?? undefined}>
        {text}
      </span>
      {s.enabled && s.next_check_at && (
        <span className="text-ink-muted">
          {t('settings.updateCheck.nextCheck', { time: formatDateTime(s.next_check_at) })}
        </span>
      )}
    </div>
  );
}

export function UpdateCheckCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const auth = useAuthOptional();
  const sf = useSettingsForm(
    settings,
    (s) => ({
      enabled: s.update_check_enabled ?? false,
      interval: String(s.update_check_interval_h ?? SETTING_RANGES.update_check_interval_h.def),
      url: s.update_check_url ?? UPDATE_CHECK_DEFAULT_URL,
    }),
    // the banner and the status line follow at once (OFF: the banner goes)
    {
      onSaved: (s) => {
        // the shell's banner follows at once: it asks the server only while the check is ON
        const u = auth?.user;
        if (u && auth.isAdmin) {
          const next = { ...u };
          if (s.update_check_enabled) next.update_check = true;
          else delete next.update_check;
          auth.setUser(next);
        }
        void qc.invalidateQueries({ queryKey: qkUpdateCheck });
      },
    },
  );
  const { save } = sf;
  const form = sf.form.values;
  const setForm = sf.form.setValues;
  const status = useQuery({
    queryKey: [...qkUpdateCheck, settings.update_check_enabled ?? false],
    queryFn: updateCheckApi.get,
    retry: false,
    // a check just started (switched on): follow it until it has a result
    refetchInterval: (q) =>
      q.state.data?.status === 'checking' || q.state.data?.status === 'never' ? 5000 : false,
  });
  const err = { interval: intervalError(form.interval), url: updateUrlError(form.url) };
  const invalid = err.interval || err.url;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (invalid) return;
    sf.submit((v) => ({
      update_check_enabled: v.enabled,
      update_check_interval_h: Number(v.interval),
      update_check_url: v.url.trim(),
    }));
  };
  const hint = (bad: boolean, ok: string, errKey: string) =>
    bad ? <span className="text-status-down">{t(errKey)}</span> : ok;
  return (
    <Card title={t('settings.updateCheck.title')} anchor={cardAnchor('updateCheck')}>
      <form onSubmit={submit} className="space-y-4" data-testid="update-check-settings">
        <ServerChangeNotice form={sf.form} />
        <p className="m-0 text-sm text-ink-muted">{t('settings.updateCheck.intro')}</p>
        <div className="flex items-start gap-3.5 rounded-lg" data-anchor="update-check-enabled">
          <span className="grid flex-1 gap-0.5">
            <b className="font-medium">{t('settings.updateCheck.enabled')}</b>
            <span className="text-[13.5px] text-ink-muted">
              {t('settings.updateCheck.enabledHint')}
            </span>
          </span>
          <Switch
            checked={form.enabled}
            onChange={(v) => setForm((x) => ({ ...x, enabled: v }))}
            label={t('settings.updateCheck.enabled')}
            help="help.settings.update_check_enabled"
          />
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field
            label={t('settings.updateCheck.interval')}
            help="help.settings.update_check_interval_h"
            hint={hint(
              err.interval,
              t('settings.updateCheck.intervalHint'),
              'settings.updateCheck.intervalErr',
            )}
          >
            <Input
              type="number"
              {...rangeProps('update_check_interval_h')}
              value={form.interval}
              onChange={(e) => setForm((x) => ({ ...x, interval: e.target.value }))}
              dir="ltr"
              aria-invalid={err.interval}
              data-anchor="update-check-interval"
            />
          </Field>
        </div>
        <Field
          label={t('settings.updateCheck.url')}
          help="help.settings.update_check_url"
          hint={hint(err.url, t('settings.updateCheck.urlHint'), 'settings.updateCheck.urlErr')}
        >
          <Input
            type="url"
            value={form.url}
            onChange={(e) => setForm((x) => ({ ...x, url: e.target.value }))}
            dir="ltr"
            maxLength={512}
            aria-invalid={err.url}
            data-anchor="update-check-url"
          />
        </Field>
        {status.data && <UpdateCheckStatusLine s={status.data} />}
        <ErrorBox error={save.error} />
        <div className="flex justify-start">
          <Button type="submit" variant="primary" busy={save.isPending} disabled={invalid}>
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Card>
  );
}
