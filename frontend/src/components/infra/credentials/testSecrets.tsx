// [1.8.1] The stored-secret gate of a saved node-table profile's connection test (vsphere,
// storage_api, http_api): `POST /api/connection-profiles/{id}/test` answers `422 secret_required`
// when the target is not a device that uses the profile, or is a typed address. `details[].loc` =
// ["body","credentials",<field>] names the secrets (password; for http_api password and / or
// token). The dialog then asks for each one, write-only, and the retry sends them as `credentials`
// merged over the unsaved values. Pattern and wording as the network line's ProfileTestDialog
// (rel-1.8.1): never prefilled, never stored, never echoed; cleared with the target and on close.
import { useCallback, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { profilesApi, qkp } from '../../../api/profiles';
import { isApiError } from '../../../api/client';
import { useInfraT } from '../../../i18n/infra';
import { Field, Input, Notice } from '../../ui';

/** The fields this build can ask for (an unknown field named by the server is ignored). */
export const TEST_SECRET_FIELDS = ['password', 'token'] as const;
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
 * (http_api: `basic` → password, `bearer` → token, the unsaved `auth` wins), and not entered in the
 * unsaved values.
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
  const relevant: TestSecretField[] =
    auth === undefined
      ? ['password']
      : auth === 'basic'
        ? ['password']
        : auth === 'bearer'
          ? ['token']
          : [];
  return relevant.filter((f) => c[`${f}_set`] === true && !entered(f));
}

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
}: {
  secrets: TestSecrets;
  /** the test's last error: the explanation shows while it is the 422 */
  error: unknown;
  targetKind: 'device' | 'host';
  /** test id prefix (`vsphere-test`, `storage-test`, `http-test`) */
  prefix: string;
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
            {ti(targetKind === 'device' ? 'f0.secret.requiredDevice' : 'f0.secret.requiredHost')}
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
              label={ti(`f0.cred.${f}`)}
              hint={
                bad ? (
                  <span className="text-status-down">{ti('f0.secret.missing')}</span>
                ) : undefined
              }
              required
            >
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
            </Field>
          );
        })}
        <p className="m-0 text-xs text-ink-muted">{ti('f0.secret.notSaved')}</p>
      </fieldset>
    </>
  );
}
