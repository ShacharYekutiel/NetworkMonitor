import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import type { AwsKeySource, ReentryConfirmation } from '../../api/types';
import type { ConnReentry } from '../../lib/assistant';
import { Field, Input, Notice, Textarea } from '../ui';

export type ReentryValues = {
  secret_access_key: string;
  session_token: string;
  /** [1.10.0] the uploaded certificate's private key (PEM): kept only until the request that
   *  carries it is sent (`withoutKey` after it settles), never shown back */
  certificate_private_key: string;
};
export const EMPTY_REENTRY: ReentryValues = {
  secret_access_key: '',
  session_token: '',
  certificate_private_key: '',
};
/** The values without the private key: applied as soon as a request that carried it settles. */
export const withoutKey = (v: ReentryValues): ReentryValues =>
  v.certificate_private_key ? { ...v, certificate_private_key: '' } : v;
/** The server's limit of `certificate_private_key` (characters). */
export const PRIVATE_KEY_MAX = 16384;

/** The confirmation inputs of a request body: only the ones asked for, never empty strings. */
export function reentryBody(needed: ConnReentry[], v: ReentryValues): ReentryConfirmation {
  const out: ReentryConfirmation = {};
  const token = v.session_token.replace(/\s+/g, '');
  if (needed.includes('secret_access_key') && v.secret_access_key)
    out.secret_access_key = v.secret_access_key;
  if (needed.includes('session_token') && token) out.session_token = token;
  if (needed.includes('certificate') && v.certificate_private_key.trim())
    out.certificate_private_key = v.certificate_private_key;
  return out;
}

/**
 * [1.10.0] The private key can confirm `certificate` unless the key was created on the server
 * for a CSR (`certificate_key_source: "csr"`: nobody holds it). Unknown (null) → offered.
 */
export const keyCanConfirm = (needed: ConnReentry[], source?: AwsKeySource | null): boolean =>
  needed.includes('certificate') && !needed.includes('csr') && source !== 'csr';

/** True while something asked for cannot be sent yet (a CSR, a CSR-issued certificate, or an
 *  empty input). */
export function reentryBlocked(
  needed: ConnReentry[],
  v: ReentryValues,
  source?: AwsKeySource | null,
): boolean {
  return (
    (needed.includes('certificate') && (source === 'csr' || !v.certificate_private_key.trim())) ||
    needed.includes('csr') ||
    (needed.includes('secret_access_key') && !v.secret_access_key) ||
    (needed.includes('session_token') && !v.session_token.replace(/\s+/g, ''))
  );
}

/**
 * [1.10.0] Endpoint change re-entry for a consumer of an AWS connection (the assistant, the
 * default switch): the requests to a new or changed endpoint would be signed with the
 * connection's stored material, so the admin enters the stored secret / session token again in
 * the same request. The values are compared by the server and never stored, shown or logged.
 * An uploaded certificate is confirmed with its private key (proof of possession, compared and
 * never stored), or deleted and uploaded again; a CSR is deleted and generated again.
 */
export function ReentryFields({
  needed,
  values,
  onChange,
  connectionName,
  keySource,
}: {
  needed: ConnReentry[];
  values: ReentryValues;
  onChange: (v: ReentryValues) => void;
  connectionName: string;
  /** the connection's `certificate_key_source` ("csr": no key offer, a new CSR instead) */
  keySource?: AwsKeySource | null;
}) {
  const { t } = useTranslation();
  if (needed.length === 0) return null;
  const name = connectionName || t('aws.access.defaultConnection');
  const cert = needed.includes('certificate') || needed.includes('csr');
  const askKey = keyCanConfirm(needed, keySource);
  return (
    <div className="space-y-3" data-testid="reentry" data-needed={needed.join(' ')}>
      <Notice tone="warning" className="text-[13.5px]">
        <p className="font-medium">{t('aws.reentry.title')}</p>
        <p className="mt-0.5">{t('aws.reentry.intro', { name })}</p>
        {cert && (
          <p className="mt-1" data-testid="reentry-certificate">
            {t(
              !needed.includes('certificate')
                ? 'aws.reentry.csr'
                : keySource === 'csr'
                  ? 'aws.reentry.certificateCsr'
                  : 'aws.reentry.certificate',
              { name },
            )}{' '}
            <Link to="/settings?tab=cloud" className="font-medium text-accent-ink hover:underline">
              {t('aws.access.manage')}
            </Link>
          </p>
        )}
      </Notice>
      {askKey && (
        <PrivateKeyInput
          label={t('aws.reentry.privateKey', { name })}
          value={values.certificate_private_key}
          onChange={(v) => onChange({ ...values, certificate_private_key: v })}
        />
      )}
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

function readText(file: File): Promise<string> {
  if (typeof file.text === 'function') return file.text();
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result ?? ''));
    r.onerror = () => reject(r.error);
    r.readAsText(file);
  });
}

/**
 * [1.10.0] The uploaded certificate's private key as a confirmation input (owner decision: proof
 * of possession replaces delete-and-upload-again): a key file or pasted PEM. The text lives in
 * the caller's state only until the request that carries it is sent, is masked, and is never
 * shown back; the server compares it with the stored key and never stores it.
 */
export function PrivateKeyInput({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
}) {
  const { t } = useTranslation();
  const [fileName, setFileName] = useState<string | null>(null);
  const [tooLarge, setTooLarge] = useState(false);
  const [reset, setReset] = useState(0);
  useEffect(() => {
    // cleared by the caller after the request: forget the file too (the input is re-created)
    if (!value) {
      setFileName(null);
      setReset((n) => n + 1);
    }
  }, [value]);
  return (
    <Field
      label={label}
      required
      hint={
        tooLarge ? (
          <span className="text-status-down">{t('aws.reentry.privateKeyTooLarge')}</span>
        ) : (
          t('aws.reentry.privateKeyHint')
        )
      }
    >
      <div className="space-y-2" data-testid="reentry-private-key">
        <input
          key={reset}
          type="file"
          accept=".pem,.key,.txt,application/x-pem-file"
          className="block text-xs"
          aria-label={t('aws.reentry.privateKeyFile')}
          data-testid="reentry-private-key-file"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (!file) return;
            if (file.size > PRIVATE_KEY_MAX) {
              setTooLarge(true);
              return;
            }
            setTooLarge(false);
            void readText(file).then((text) => {
              setFileName(file.name);
              onChange(text);
            });
          }}
        />
        {fileName && value ? (
          <p className="text-xs text-ink-muted" data-testid="reentry-private-key-loaded">
            <bdi dir="ltr">{fileName}</bdi> · {t('aws.reentry.privateKeyLoaded')}{' '}
            <button
              type="button"
              className="font-medium text-accent-ink hover:underline"
              onClick={() => onChange('')}
            >
              {t('aws.reentry.privateKeyClear')}
            </button>
          </p>
        ) : (
          <Textarea
            rows={3}
            value={value}
            onChange={(e) => {
              setTooLarge(e.target.value.length > PRIVATE_KEY_MAX);
              onChange(e.target.value.slice(0, PRIVATE_KEY_MAX));
            }}
            dir="ltr"
            autoComplete="off"
            spellCheck={false}
            placeholder="-----BEGIN PRIVATE KEY-----"
            aria-label={t('aws.reentry.privateKeyPaste')}
            className="font-mono text-[11px] [-webkit-text-security:disc]"
            data-testid="reentry-private-key-text"
          />
        )}
      </div>
    </Field>
  );
}

/**
 * Connection level (Settings → AWS editor): what to do, with the form's own secret fields; an
 * uploaded certificate is confirmed here with its private key (`keyValue` / `onKeyChange`).
 */
export function ConnectionReentryNotice({
  needed,
  keyValue,
  onKeyChange,
  keySource,
}: {
  needed: ConnReentry[];
  keyValue?: string;
  onKeyChange?: (v: string) => void;
  /** the connection's `certificate_key_source` ("csr": no key offer, a new CSR instead) */
  keySource?: AwsKeySource | null;
}) {
  const { t } = useTranslation();
  if (needed.length === 0) return null;
  const askKey = keyCanConfirm(needed, keySource) && !!onKeyChange;
  return (
    <div className="space-y-3">
      <Notice tone="warning" className="text-[13.5px]">
        <div data-testid="connection-reentry" data-needed={needed.join(' ')}>
          <p className="font-medium">{t('aws.reentry.title')}</p>
          <ul className="mt-0.5 list-disc ps-4">
            {needed.map((k) => (
              <li key={k}>
                {t(
                  k === 'certificate' && keySource === 'csr'
                    ? 'aws.reentry.connection.certificateCsr'
                    : `aws.reentry.connection.${k}`,
                )}
              </li>
            ))}
          </ul>
        </div>
      </Notice>
      {askKey && (
        <PrivateKeyInput
          label={t('aws.reentry.privateKeyStored')}
          value={keyValue ?? ''}
          onChange={onKeyChange}
        />
      )}
    </div>
  );
}
