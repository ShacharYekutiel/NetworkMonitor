// [1.8.1] The stored-secret gate of a saved node-table profile's connection test (vsphere,
// storage_api, http_api): `POST /api/connection-profiles/{id}/test` answers `422 secret_required`
// when the target is not a device that uses the profile, or is a typed address. `details[].loc` =
// ["body","credentials",<field>] names the secrets (password; for http_api password and / or
// token). The dialog then asks for each one, write-only, and the retry sends them as `credentials`
// merged over the unsaved values. Pattern and wording as the network line's ProfileTestDialog
// (rel-1.8.1): never prefilled, never stored, never echoed; cleared with the target and on close.
// [infra-S3] `winrm` adds `keytab` (a file, sent as base64) and `client_key_pem` (a PEM text).
import { useCallback, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { profilesApi, qkp } from '../../../api/profiles';
import { isApiError } from '../../../api/client';
import { useInfraT } from '../../../i18n/infra';
import { Field, Input, Notice, Textarea } from '../../ui';
import { keytabBase64 } from './winrmForm';

/** The fields this build can ask for (an unknown field named by the server is ignored). */
export const TEST_SECRET_FIELDS = ['password', 'token', 'keytab', 'client_key_pem'] as const;
export type TestSecretField = (typeof TEST_SECRET_FIELDS)[number];

/** The fields a `422 secret_required` names; null for any other answer. */
export function secretRequiredFields(e: unknown): TestSecretField[] | null {
  if (!isApiError(e) || e.code !== 'secret_required') return null;
  const named = ((e.details ?? []) as { loc?: unknown[] }[])
    .map((d) => (Array.isArray(d.loc) ? d.loc.at(-1) : undefined))
    .filter((x): x is TestSecretField => (TEST_SECRET_FIELDS as readonly unknown[]).includes(x));
  return [...new Set(named)];
}

/**
 * [1.8.1 parity] The stored secrets a test of a saved profile would take from storage, so a typed
 * address (which never gets them: the server always answers 422) is asked for them up front. Same
 * rule as rel-1.8.1's `storedSecretsUsed`: set in the profile (`<field>_set`), relevant to its sign-in
 * (http_api: `basic` → password, `bearer` → token; winrm: kerberos → password and keytab, ntlm → password,
 * certificate → client key; the unsaved `auth` wins), and not entered in the unsaved values.
 */
export function storedSecretsUsed(
  stored: { credentials?: unknown } | undefined,
  given?: object,
): TestSecretField[] {
  const c = (stored?.credentials ?? null) as Record<string, unknown> | null;
  if (!c) return [];
  const g = (given ?? {}) as Record<string, unknown>;
  const entered = (f: string) => typeof g[f] === 'string';
  const auth = (g.auth ?? c.auth) as string | undefined;
  const relevant: readonly TestSecretField[] =
    auth === undefined ? ['password'] : (SECRETS_BY_AUTH[auth] ?? []);
  return relevant.filter((f) => c[STORED_FLAG[f]] === true && !entered(f));
}

/** The secrets a sign-in method uses (http_api `basic` / `bearer` / `none`; winrm auths). */
const SECRETS_BY_AUTH: Record<string, readonly TestSecretField[]> = {
  none: [],
  basic: ['password'],
  bearer: ['token'],
  kerberos: ['password', 'keytab'],
  ntlm: ['password'],
  certificate: ['client_key_pem'],
  service_identity: [],
  // [infra-S5] db: a SQL Server login (kerberos / ntlm as above; a db credential has no keytab)
  sql: ['password'],
};
/** The write-only flag of each secret in the stored form. */
const STORED_FLAG: Record<TestSecretField, string> = {
  password: 'password_set',
  token: 'token_set',
  keytab: 'keytab_set',
  client_key_pem: 'client_key_set',
};
/** The label key of each secret field. */
const SECRET_LABEL: Record<TestSecretField, string> = {
  password: 'f0.cred.password',
  token: 'f0.cred.token',
  keytab: 's3.cred.keytab',
  client_key_pem: 's3.cred.clientKey',
};

/** The predicted fields of a typed address with a saved profile (none for a device target). */
export function usePredictedSecrets(
  profileId: number | undefined,
  open: boolean,
  targetKind: 'device' | 'host',
  given?: object,
): TestSecretField[] {
  const stored = useQuery({
    queryKey: qkp.one(profileId ?? 0),
    queryFn: () => profilesApi.get(profileId!),
    enabled: open && profileId !== undefined,
  });
  return profileId !== undefined && targetKind === 'host'
    ? storedSecretsUsed(stored.data, given)
    : [];
}

/**
 * The secrets of one test target: what is predicted (a typed address), what the server named, what
 * was typed. `clear()` on open, on close and when the target changes, so a secret typed for one
 * target never goes to another.
 */
export function useTestSecrets(predicted: TestSecretField[] = []) {
  const [named, setNamed] = useState<TestSecretField[]>([]);
  const [values, setValues] = useState<Partial<Record<TestSecretField, string>>>({});
  // stable functions: the dialogs clear in effects keyed on them
  /** after an answer: a 422 secret_required adds its fields */
  const onError = useCallback((e: Error) => {
    const f = secretRequiredFields(e);
    if (f) setNamed((n) => [...new Set([...n, ...f])]);
  }, []);
  const set = useCallback(
    (f: TestSecretField, v: string) => setValues((x) => ({ ...x, [f]: v })),
    [],
  );
  const clear = useCallback(() => {
    setNamed((n) => (n.length ? [] : n));
    setValues((x) => (Object.keys(x).length ? {} : x));
  }, []);
  const fields = TEST_SECRET_FIELDS.filter((f) => predicted.includes(f) || named.includes(f));
  return {
    named,
    predicted,
    fields,
    values,
    onError,
    set,
    clear,
    /** the typed secrets of the asked fields (empty ones left out), for the request */
    entered: (): Partial<Record<TestSecretField, string>> =>
      Object.fromEntries(fields.filter((f) => values[f]).map((f) => [f, values[f]!])),
  };
}
export type TestSecrets = ReturnType<typeof useTestSecrets>;

/** The explanation (up front for a typed address, or after a 422 secret_required) and one
 * write-only input per asked field. */
export function TestSecretInputs({
  secrets,
  error,
  targetKind,
  prefix,
  manual,
}: {
  secrets: TestSecrets;
  /** the test's last error: the explanation shows while it is the 422 */
  error: unknown;
  targetKind: 'device' | 'host';
  /** test id prefix (`vsphere-test`, `storage-test`, `http-test`) */
  prefix: string;
  /** manual values (no saved profile): the wording speaks of this credential, not a profile */
  manual?: boolean;
}) {
  const ti = useInfraT();
  const gate = secretRequiredFields(error) !== null;
  if (!secrets.fields.length) return null;
  return (
    <>
      {/* a typed address with a stored secret: asked up front, before any request */}
      {!gate && secrets.predicted.length > 0 && (
        <p
          className="m-0 rounded-lg bg-chip px-3 py-2 text-[13px] text-ink-muted"
          data-testid={`${prefix}-secret-upfront`}
        >
          {ti('f0.secret.modeHost')}
        </p>
      )}
      {gate && (
        <Notice tone="warning" className="text-[13px]">
          <span data-testid={`${prefix}-secret-required`}>
            {ti(
              manual
                ? 'f0.secret.requiredManual'
                : targetKind === 'device'
                  ? 'f0.secret.requiredDevice'
                  : 'f0.secret.requiredHost',
            )}
          </span>
        </Notice>
      )}
      <fieldset
        className="m-0 min-w-0 space-y-3 rounded-lg border border-line px-3.5 py-3"
        data-testid={`${prefix}-secrets`}
      >
        <legend className="px-1 text-xs font-semibold text-ink-muted">
          {ti('f0.secret.forTest')}
        </legend>
        {secrets.fields.map((f) => {
          const bad = gate && !secrets.values[f];
          return (
            <Field
              key={f}
              label={ti(SECRET_LABEL[f])}
              hint={
                bad ? (
                  <span className="text-status-down">{ti('f0.secret.missing')}</span>
                ) : undefined
              }
              required
            >
              {f === 'keytab' ? (
                // a file: read as base64 for this test only (the name is not shown back)
                <input
                  type="file"
                  aria-label={ti(SECRET_LABEL[f])}
                  aria-invalid={bad}
                  className="block w-full min-w-0 text-[13px]"
                  onChange={(e) => {
                    const file = e.target.files?.[0];
                    e.target.value = '';
                    if (file) void keytabBase64(file).then((b) => secrets.set(f, b ?? ''));
                  }}
                  data-testid={`${prefix}-secret-${f}`}
                />
              ) : f === 'client_key_pem' ? (
                <Textarea
                  rows={3}
                  className="font-mono text-xs"
                  value={secrets.values[f] ?? ''}
                  onChange={(e) => secrets.set(f, e.target.value)}
                  dir="ltr"
                  autoComplete="off"
                  spellCheck={false}
                  aria-invalid={bad}
                  data-testid={`${prefix}-secret-${f}`}
                />
              ) : (
                <Input
                  type="password"
                  className="font-mono"
                  value={secrets.values[f] ?? ''}
                  onChange={(e) => secrets.set(f, e.target.value)}
                  dir="ltr"
                  autoComplete="off"
                  spellCheck={false}
                  aria-invalid={bad}
                  data-testid={`${prefix}-secret-${f}`}
                />
              )}
              {f === 'keytab' && secrets.values[f] && (
                <span className="mt-1 block text-xs text-ink-subtle">
                  {ti('s3.cred.keytabReady')}
                </span>
              )}
            </Field>
          );
        })}
        <p className="m-0 text-xs text-ink-muted">{ti('f0.secret.notSaved')}</p>
      </fieldset>
    </>
  );
}
