import { useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import { endpoints, qk } from '../api/endpoints';
import { browserTimeZone } from '../lib/maintenance';
import { isApiError } from '../api/client';

type SetupBody = Parameters<typeof endpoints.setup>[0];

/**
 * POST /api/setup with the browser time zone (silently). If the server rejects the zone
 * (422 on the timezone field), retry once without it, so setup can always complete.
 */
export async function setupWithTimezone(
  body: Omit<SetupBody, 'timezone'>,
  call: (b: SetupBody) => ReturnType<typeof endpoints.setup> = endpoints.setup,
  tz: string | undefined = browserTimeZone(),
): ReturnType<typeof endpoints.setup> {
  if (!tz) return call(body);
  try {
    return await call({ ...body, timezone: tz });
  } catch (e) {
    const tzError =
      isApiError(e) &&
      e.status === 422 &&
      (e.details ?? []).some((d) => (d.loc ?? []).includes('timezone') || d.field === 'timezone');
    if (!tzError) throw e;
    return call(body);
  }
}
import type { Language } from '../api/types';
import { useAuth } from '../hooks/auth';
import { setLanguage } from '../i18n';
import { Button, ErrorBox, Field, Input, Select, cx } from '../components/ui';
import { AUTH_WIDE, AuthShell } from './AuthShell';

const USERNAME_RE = /^[A-Za-z0-9._-]{3,64}$/;

/** [1.8.1] a 403 setup_token_invalid belongs to the token field, not to the form. */
export function isSetupTokenError(e: unknown): boolean {
  return isApiError(e) && e.code === 'setup_token_invalid';
}

export function SetupPage() {
  const { t, i18n } = useTranslation();
  const { signedIn } = useAuth();
  const navigate = useNavigate();
  const [step, setStep] = useState(0);
  const [language, setLang] = useState<Language>(i18n.language === 'he' ? 'he' : 'en');
  const [username, setUsername] = useState('admin');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [token, setToken] = useState('');
  // [1.8.1] the one-time setup token (GET /api/setup/status → setup_token_required)
  const status = useQuery({ queryKey: qk.setupStatus, queryFn: endpoints.setupStatus });
  const tokenRequired = status.data?.setup_token_required === true;
  const tokenErr = isSetupTokenError(error);
  const tokenOk = !tokenRequired || token.trim().length > 0;

  const usernameOk = USERNAME_RE.test(username);
  const pwOk = password.length >= 8 && password.length <= 128;
  const match = password === confirm;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (step === 0) {
      setStep(1);
      return;
    }
    if (!usernameOk || !pwOk || !match || !tokenOk) return;
    setBusy(true);
    setError(null);
    try {
      const r = await setupWithTimezone({
        username,
        password,
        email: email.trim() || null,
        language,
        ...(tokenRequired ? { setup_token: token.trim() } : {}),
      });
      signedIn(r.user);
      navigate('/', { replace: true });
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const steps = [t('setup.stepLanguage'), t('setup.stepAdmin')];

  return (
    <AuthShell
      title={step === 0 ? t('setup.title') : t('setup.titleAdmin')}
      subtitle={step === 0 ? t('setup.subtitle') : undefined}
      art={
        <b className="text-[56px] font-semibold leading-none tracking-[-0.02em]">
          {t('setup.welcome')}
          <br />
          <span dir="ltr" className="num">
            Network Monitor
          </span>
        </b>
      }
      above={
        // prototype: the two steps as chips above the title, the current one in ink
        <ol className="m-0 mb-2 flex list-none flex-wrap gap-2 p-0" aria-label={t('setup.steps')}>
          {steps.map((s, i) => (
            <li
              key={s}
              aria-current={i === step ? 'step' : undefined}
              className={cx(
                'inline-flex h-8 items-center rounded-full px-3.5 text-[13.5px] font-medium',
                i === step ? 'bg-accent text-accent-on' : 'bg-chip text-ink-muted',
              )}
            >
              <span className="num">{i + 1}</span>&nbsp;·&nbsp;{s}
            </li>
          ))}
        </ol>
      }
    >
      <form onSubmit={submit} className="space-y-4">
        {step === 0 && (
          <>
            <Field label={t('setup.language')} hint={t('setup.languageHint')}>
              <Select
                value={language}
                onChange={(e) => {
                  const l = e.target.value as Language;
                  setLang(l);
                  setLanguage(l);
                }}
              >
                <option value="en">English</option>
                <option value="he">עברית</option>
              </Select>
            </Field>
            <Button type="submit" variant="primary" className={AUTH_WIDE}>
              {t('common.next')}
            </Button>
          </>
        )}
        {step === 1 && (
          <>
            {tokenRequired && (
              <Field
                label={t('setup.token')}
                hint={
                  tokenErr ? (
                    <span className="text-status-down" data-testid="setup-token-error">
                      {t('errors.setup_token_invalid')}
                    </span>
                  ) : (
                    t('setup.tokenHint')
                  )
                }
                required
              >
                <Input
                  value={token}
                  onChange={(e) => {
                    setToken(e.target.value);
                    if (tokenErr) setError(null);
                  }}
                  dir="ltr"
                  className="h-11 font-mono"
                  autoComplete="off"
                  spellCheck={false}
                  autoFocus
                  aria-invalid={tokenErr}
                  data-testid="setup-token"
                  required
                />
              </Field>
            )}
            <Field
              label={t('setup.username')}
              hint={!usernameOk ? t('validation.username') : undefined}
              required
            >
              <Input
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                dir="ltr"
                className="h-11"
                autoFocus={!tokenRequired}
                required
              />
            </Field>
            <Field label={t('setup.email')}>
              <Input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                dir="ltr"
                className="h-11"
              />
            </Field>
            <Field label={t('setup.password')} hint={t('validation.passwordLength')} required>
              <Input
                type="password"
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                dir="ltr"
                className="h-11"
                required
                minLength={8}
                maxLength={128}
              />
            </Field>
            <Field
              label={t('setup.confirmPassword')}
              hint={confirm && !match ? t('validation.passwordMismatch') : undefined}
              required
            >
              <Input
                type="password"
                autoComplete="new-password"
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                dir="ltr"
                className="h-11"
                required
              />
            </Field>
            {!tokenErr && <ErrorBox error={error} />}
            <div className="flex gap-2.5">
              <Button onClick={() => setStep(0)} className="!h-[50px] !rounded-[14px]">
                {t('common.back')}
              </Button>
              <Button
                type="submit"
                variant="primary"
                className={cx(AUTH_WIDE, 'flex-1')}
                busy={busy}
                disabled={!usernameOk || !pwOk || !match || !tokenOk}
              >
                {t('setup.submit')}
              </Button>
            </div>
          </>
        )}
      </form>
    </AuthShell>
  );
}
