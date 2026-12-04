// [1.8.1] The stored-secret gate of a saved node-table profile's connection test (vsphere,
// storage_api, http_api): `POST /api/connection-profiles/{id}/test` answers `422 secret_required`
// when the target is not a device that uses the profile, or is a typed address. `details[].loc` =
// ["body","credentials",<field>] names the secrets (password; for http_api password and / or
// token). The dialog then asks for each one, write-only, and the retry sends them as `credentials`
// merged over the unsaved values. Pattern and wording as the network line's ProfileTestDialog
// (rel-1.8.1): never prefilled, never stored, never echoed; cleared with the target and on close.
import { useCallback, useState } from 'react';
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
 * The secrets of one test target: what the server named, what was typed. `clear()` on open, on
 * close and when the target changes, so a secret typed for one target never goes to another.
 */
export function useTestSecrets() {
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
  return {
    named,
    values,
    onError,
    set,
    clear,
    /** the typed secrets of the named fields (empty ones left out), for the request */
    entered: (): Partial<Record<TestSecretField, string>> =>
      Object.fromEntries(named.filter((f) => values[f]).map((f) => [f, values[f]!])),
  };
}
export type TestSecrets = ReturnType<typeof useTestSecrets>;

/** The explanation (after a 422 secret_required) and one write-only input per named field. */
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
  if (!secrets.named.length) return null;
  return (
    <>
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
        {secrets.named.map((f) => {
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
