// [1.4.1] Settings → General → Security: the hardening options that could break a legitimate
// deployment are settings with a secure default (architecture § Security hardening).
import { type FormEvent } from 'react';
import { useTranslation } from 'react-i18next';
import type { Settings } from '../../api/types';
import { cardAnchor } from '../../lib/settingsIndex';
import { parseFrameAncestors, securitySettingsErrors } from '../../lib/security';
import { useSettingsForm } from '../features/common';
import { ServerChangeNotice } from '../ServerChangeNotice';

import { ShieldCheckIcon } from '../icons';
import { Button, Card, ErrorBox, Field, Input, Notice, Switch, Textarea } from '../ui';
import { rangeProps } from '../../lib/settingsRanges';

export function SecurityCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const sf = useSettingsForm(settings, (s) => ({
    loopback: s.egress_allow_loopback ?? false,
    maxAge: String(s.session_max_age_h ?? 168),
    ipCap: String(s.login_ip_max_failures ?? 20),
    userSlow: String(s.login_user_slowdown_after ?? 5),
    ancestors: (s.frame_ancestors ?? []).join('\n'),
  }));
  const { save } = sf;
  const form = sf.form.values;
  const setForm = sf.form.setValues;
  const err = securitySettingsErrors(form);
  const invalid = err.maxAge || err.ipCap || err.userSlow || err.ancestors;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (invalid) return;
    sf.submit((v) => ({
      egress_allow_loopback: v.loopback,
      session_max_age_h: Number(v.maxAge),
      login_ip_max_failures: Number(v.ipCap),
      login_user_slowdown_after: Number(v.userSlow),
      frame_ancestors: parseFrameAncestors(v.ancestors).origins,
    }));
  };
  const hint = (bad: boolean, ok: string, errKey: string) =>
    bad ? <span className="text-status-down">{t(errKey)}</span> : ok;
  return (
    <Card
      title={
        <span className="flex items-center gap-2.5">
          <ShieldCheckIcon size={18} className="text-ink-muted" />
          {t('settings.security.title')}
        </span>
      }
      anchor={cardAnchor('security')}
    >
      <form onSubmit={submit} className="space-y-4" data-testid="security-settings">
        <ServerChangeNotice form={sf.form} />
        <p className="m-0 text-sm text-ink-muted">{t('settings.security.intro')}</p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field
            label={t('settings.security.sessionMaxAge')}
            help="help.settings.session_max_age_h"
            hint={hint(
              err.maxAge,
              t('settings.security.sessionMaxAgeHint'),
              'settings.security.sessionMaxAgeErr',
            )}
          >
            <Input
              type="number"
              {...rangeProps('session_max_age_h')}
              value={form.maxAge}
              onChange={(e) => setForm((x) => ({ ...x, maxAge: e.target.value }))}
              dir="ltr"
              aria-invalid={err.maxAge}
              data-anchor="security-session-max-age"
            />
          </Field>
          <Field
            label={t('settings.security.loginIpCap')}
            help="help.settings.login_ip_max_failures"
            hint={hint(
              err.ipCap,
              t('settings.security.loginIpCapHint'),
              'settings.security.loginIpCapErr',
            )}
          >
            <Input
              type="number"
              {...rangeProps('login_ip_max_failures')}
              value={form.ipCap}
              onChange={(e) => setForm((x) => ({ ...x, ipCap: e.target.value }))}
              dir="ltr"
              aria-invalid={err.ipCap}
              data-anchor="security-login-ip-cap"
            />
          </Field>
          {/* [1.8.1] per user name, any address: slows down, never locks the account */}
          <Field
            label={t('settings.security.loginUserSlowdown')}
            help="help.settings.login_user_slowdown_after"
            hint={hint(
              err.userSlow,
              t('settings.security.loginUserSlowdownHint'),
              'settings.security.loginUserSlowdownErr',
            )}
          >
            <Input
              type="number"
              {...rangeProps('login_user_slowdown_after')}
              value={form.userSlow}
              onChange={(e) => setForm((x) => ({ ...x, userSlow: e.target.value }))}
              dir="ltr"
              aria-invalid={err.userSlow}
              data-anchor="security-login-user-slowdown"
              data-testid="security-login-user-slowdown"
            />
          </Field>
        </div>
        {settings.egress_allow_loopback_auto && settings.egress_allow_loopback && (
          // [1.8.1] the upgrade turned the switch on: say why, what it also allows, and that it can go off
          <div data-testid="loopback-auto-notice">
            <Notice tone="warning" className="text-sm">
              <p className="m-0 font-medium">
                {t('settings.security.loopbackAutoTitle', {
                  targets: settings.egress_allow_loopback_auto.targets
                    .map((x) =>
                      t(`settings.security.loopbackAutoTarget.${x.kind}`, { host: x.host }),
                    )
                    .join(', '),
                })}
              </p>
              <p className="m-0 mt-1 text-ink-muted">{t('settings.security.loopbackAutoHint')}</p>
            </Notice>
          </div>
        )}
        {/* prototype .swrow: the text and its hint, the switch at the end */}
        <div className="flex items-start gap-3.5 rounded-lg" data-anchor="security-allow-loopback">
          <span className="grid flex-1 gap-0.5">
            <b className="font-medium">{t('settings.security.allowLoopback')}</b>
            <span className="text-[13.5px] text-ink-muted">
              {t('settings.security.allowLoopbackHint')}
            </span>
          </span>
          <Switch
            checked={form.loopback}
            onChange={(v) => setForm((x) => ({ ...x, loopback: v }))}
            label={t('settings.security.allowLoopback')}
            help="help.settings.egress_allow_loopback"
          />
        </div>
        <Field
          label={t('settings.security.frameAncestors')}
          help="help.settings.frame_ancestors"
          hint={hint(
            err.ancestors,
            t('settings.security.frameAncestorsHint'),
            'settings.security.frameAncestorsErr',
          )}
        >
          <Textarea
            rows={3}
            value={form.ancestors}
            onChange={(e) => setForm((x) => ({ ...x, ancestors: e.target.value }))}
            dir="ltr"
            placeholder="https://wall.example.com"
            aria-invalid={err.ancestors}
            data-anchor="security-frame-ancestors"
          />
        </Field>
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
