import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import type { ReentryConfirmation } from '../../api/types';
import type { ConnReentry } from '../../lib/assistant';
import { Field, Input, Notice, Textarea } from '../ui';

export type ReentryValues = { secret_access_key: string; session_token: string };
export const EMPTY_REENTRY: ReentryValues = { secret_access_key: '', session_token: '' };

/** The confirmation inputs of a request body: only the ones asked for, never empty strings. */
export function reentryBody(needed: ConnReentry[], v: ReentryValues): ReentryConfirmation {
  const out: ReentryConfirmation = {};
  const token = v.session_token.replace(/\s+/g, '');
  if (needed.includes('secret_access_key') && v.secret_access_key)
    out.secret_access_key = v.secret_access_key;
  if (needed.includes('session_token') && token) out.session_token = token;
  return out;
}

/** True while something asked for cannot be sent yet (a certificate / CSR, or an empty input). */
export function reentryBlocked(needed: ConnReentry[], v: ReentryValues): boolean {
  return (
    needed.includes('certificate') ||
    needed.includes('csr') ||
    (needed.includes('secret_access_key') && !v.secret_access_key) ||
    (needed.includes('session_token') && !v.session_token.replace(/\s+/g, ''))
  );
}

/**
 * [1.10.0] Endpoint change re-entry for a consumer of an AWS connection (the assistant, the
 * default switch): the requests to a new or changed endpoint would be signed with the
 * connection's stored material, so the admin enters the stored secret / session token again in
 * the same request. The values are compared by the server and never stored, shown or logged;
 * a certificate / CSR cannot be confirmed: it is deleted and uploaded again on Settings → AWS.
 */
export function ReentryFields({
  needed,
  values,
  onChange,
  connectionName,
}: {
  needed: ConnReentry[];
  values: ReentryValues;
  onChange: (v: ReentryValues) => void;
  connectionName: string;
}) {
  const { t } = useTranslation();
  if (needed.length === 0) return null;
  const name = connectionName || t('aws.access.defaultConnection');
  const cert = needed.includes('certificate') || needed.includes('csr');
  return (
    <div className="space-y-3" data-testid="reentry" data-needed={needed.join(' ')}>
      <Notice tone="warning" className="text-[13.5px]">
        <p className="font-medium">{t('aws.reentry.title')}</p>
        <p className="mt-0.5">{t('aws.reentry.intro', { name })}</p>
        {cert && (
          <p className="mt-1" data-testid="reentry-certificate">
            {t(needed.includes('certificate') ? 'aws.reentry.certificate' : 'aws.reentry.csr', {
              name,
            })}{' '}
            <Link to="/settings?tab=aws" className="font-medium text-accent-ink hover:underline">
              {t('aws.access.manage')}
            </Link>
          </p>
        )}
      </Notice>
      {(needed.includes('secret_access_key') || needed.includes('session_token')) && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {needed.includes('secret_access_key') && (
            <Field label={t('aws.reentry.secret', { name })} required>
              <Input
                type="password"
                autoComplete="new-password"
                value={values.secret_access_key}
                onChange={(e) => onChange({ ...values, secret_access_key: e.target.value })}
                dir="ltr"
                spellCheck={false}
                data-testid="reentry-secret"
              />
            </Field>
          )}
          {needed.includes('session_token') && (
            <Field label={t('aws.reentry.sessionToken', { name })} required>
              <Textarea
                rows={2}
                value={values.session_token}
                onChange={(e) => onChange({ ...values, session_token: e.target.value })}
                dir="ltr"
                autoComplete="off"
                spellCheck={false}
                className="font-mono text-[11px] [-webkit-text-security:disc]"
                data-testid="reentry-session-token"
              />
            </Field>
          )}
        </div>
      )}
    </div>
  );
}

/** Connection level (Settings → AWS editor): what to do, with the form's own secret fields. */
export function ConnectionReentryNotice({ needed }: { needed: ConnReentry[] }) {
  const { t } = useTranslation();
  if (needed.length === 0) return null;
  return (
    <Notice tone="warning" className="text-[13.5px]">
      <div data-testid="connection-reentry" data-needed={needed.join(' ')}>
        <p className="font-medium">{t('aws.reentry.title')}</p>
        <ul className="mt-0.5 list-disc ps-4">
          {needed.map((k) => (
            <li key={k}>{t(`aws.reentry.connection.${k}`)}</li>
          ))}
        </ul>
      </div>
    </Notice>
  );
}
