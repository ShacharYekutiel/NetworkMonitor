// [profiles] Connection test of a saved or an unsaved profile (read-only probing, nothing stored).
import { useEffect, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { isApiError } from '../../api/client';
import { useTranslation } from 'react-i18next';
import { endpoints3, qk3 } from '../../api/endpoints3';
import {
  profilesApi,
  qkp,
  type ProfileCredentialsInput,
  type ProfileTestInput,
  type ProfileTestNewInput,
  type ProfileTestTarget,
} from '../../api/profiles';
import type { ConnectionProfile, CredentialKind, ProfileTestResult } from '../../api/types';
import { useFeatures } from '../../hooks/features';
import { DevicePicker } from '../Dependency';
import { ModeRadios } from '../CredentialModePicker';
import { DriverSelect, SshTestView } from '../configbackup/SshEditor';
import { CheckIcon } from '../icons';
import {
  Button,
  ErrorBox,
  Field,
  Input,
  KeyValue,
  Ltr,
  Modal,
  Notice,
  Textarea,
  TruncLtr,
} from '../ui';
import { connTestErrorMessage } from '../../lib/connTestError';

type TargetKind = 'device' | 'host';

/** The request target, or null when incomplete. */
export function testTarget(
  kind: TargetKind,
  deviceId: number | null,
  host: string,
): ProfileTestTarget | null {
  if (kind === 'device') return deviceId === null ? null : { device_id: deviceId };
  const h = host.trim();
  // one address or name: no range, CIDR, list or whitespace (the server checks the rest)
  if (!h || /[\s,;/]/.test(h)) return null;
  return { host: h };
}

// ---------------------------------------------------------------- [1.8.1] secret_required
/** The secret fields a test may send, per kind (docs/api.md [1.8.1] Connection tests). */
export const TEST_SECRET_FIELDS: Record<CredentialKind, readonly string[]> = {
  snmp: ['community', 'v3_auth_key', 'v3_priv_key'],
  ssh: ['password', 'private_key', 'passphrase', 'enable_password'],
};

/**
 * The stored secrets a test of a saved profile would take from storage (same rule as the server):
 * set in the profile, relevant to the SNMP version (the unsaved one wins), and not entered in
 * `given`. A typed address (or a device that does not use the profile) needs each of them entered.
 */
export function storedSecretsUsed(
  p: ConnectionProfile | undefined,
  given?: ProfileCredentialsInput,
): string[] {
  if (!p) return [];
  const g = (given ?? {}) as Record<string, unknown>;
  const entered = (f: string) => g[f] !== undefined && g[f] !== null;
  const c = p.credentials as unknown as Record<string, unknown>;
  let relevant: readonly string[] = TEST_SECRET_FIELDS[p.kind];
  if (p.kind === 'snmp') {
    const version = (g.version as string | undefined) ?? p.credentials.version ?? 'v2c';
    relevant = version === 'v3' ? ['v3_auth_key', 'v3_priv_key'] : ['community'];
  }
  return relevant.filter((f) => c[`${f}_set`] === true && !entered(f));
}

/** The fields a `422 secret_required` names (`details[].loc` = ["body","credentials",field]). */
export function secretRequiredFields(e: unknown): string[] | null {
  if (!isApiError(e) || e.code !== 'secret_required') return null;
  return (e.details ?? [])
    .map((d) => (d.loc ?? []).at(-1))
    .filter((x): x is string => typeof x === 'string');
}

function SecretInputs({
  fields,
  values,
  onChange,
  missing,
}: {
  fields: string[];
  values: Record<string, string>;
  onChange: (field: string, v: string) => void;
  /** named by the server and still empty: highlighted */
  missing: string[];
}) {
  const { t } = useTranslation();
  return (
    <fieldset
      className="m-0 min-w-0 space-y-3 rounded-lg border border-line px-3.5 py-3"
      data-testid="profile-test-secrets"
    >
      <legend className="px-1 text-xs font-semibold text-ink-muted">
        {t('profiles.secretForTest')}
      </legend>
      {fields.map((f) => {
        const bad = missing.includes(f) && !values[f];
        const common = {
          value: values[f] ?? '',
          dir: 'ltr' as const,
          autoComplete: 'off',
          spellCheck: false,
          'aria-invalid': bad,
          'data-testid': `profile-test-secret-${f}`,
        };
        return (
          <Field
            key={f}
            label={t(`profiles.secretField.${f}`)}
            hint={
              bad ? (
                <span className="text-status-down">{t('profiles.secretMissing')}</span>
              ) : undefined
            }
            required
          >
            {f === 'private_key' ? (
              <Textarea
                rows={3}
                className="font-mono text-xs"
                {...common}
                onChange={(e) => onChange(f, e.target.value)}
              />
            ) : (
              <Input
                type="password"
                className="font-mono"
                {...common}
                onChange={(e) => onChange(f, e.target.value)}
              />
            )}
          </Field>
        );
      })}
      <p className="m-0 text-xs text-ink-muted">{t('profiles.secretNotSaved')}</p>
    </fieldset>
  );
}

export function ProfileTestResultView({ r }: { r: ProfileTestResult }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-2 text-sm" data-testid="profile-test-result">
      <p className="m-0 flex items-center gap-2 font-medium text-status-up">
        <CheckIcon size={14} aria-hidden="true" />
        <span>
          {t('profiles.testOk', { ms: r.ms })} · <Ltr>{r.host}</Ltr>
        </span>
      </p>
      {r.kind === 'snmp' ? (
        <KeyValue
          items={[
            { k: t('profiles.version'), v: <Ltr>{r.version}</Ltr> },
            { k: t('profiles.sysName'), v: r.sys_name ? <Ltr>{r.sys_name}</Ltr> : '—' },
            {
              k: t('profiles.sysDescr'),
              v: r.sys_descr ? (
                <TruncLtr title={r.sys_descr} className="max-w-full">
                  {r.sys_descr}
                </TruncLtr>
              ) : (
                '—'
              ),
            },
            {
              k: t('profiles.sysObjectId'),
              v: r.sys_object_id ? <Ltr className="font-mono">{r.sys_object_id}</Ltr> : '—',
            },
          ]}
        />
      ) : (
        <SshTestView r={r} />
      )}
    </div>
  );
}

type TestRequest =
  | { profileId: number; body: ProfileTestInput }
  | { profileId?: undefined; body: ProfileTestNewInput };

export function ProfileTestDialog({
  open,
  onClose,
  kind,
  name,
  profileId,
  credentials,
}: {
  open: boolean;
  onClose: () => void;
  kind: CredentialKind;
  /** shown in the title (empty for a new profile) */
  name: string;
  /** a saved profile; absent = a profile not saved yet (`credentials` required) */
  profileId?: number;
  /** unsaved values (merged over the stored profile, or the whole object for a new one) */
  credentials?: ProfileCredentialsInput;
}) {
  const { t } = useTranslation();
  const { features } = useFeatures();
  const [targetKind, setTargetKind] = useState<TargetKind>('device');
  const [deviceId, setDeviceId] = useState<number | null>(null);
  const [host, setHost] = useState('');
  const [driver, setDriver] = useState('');
  // [1.8.1] secrets entered for this test only (a typed address / a device outside the profile)
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [named, setNamed] = useState<string[]>([]);
  const saved = profileId !== undefined;
  const stored = useQuery({
    queryKey: qkp.one(profileId ?? 0),
    queryFn: () => profilesApi.get(profileId!),
    enabled: open && saved,
  });
  const runner = useQuery({
    queryKey: qk3.backupRunner,
    queryFn: endpoints3.backupRunner,
    enabled: open && kind === 'ssh' && features.config_backup,
    staleTime: 60_000,
  });
  // a typed address never gets the stored secret: ask for it up front; a device that does not
  // use the profile is found out by the server (422 secret_required names the fields)
  const predicted =
    saved && targetKind === 'host' ? storedSecretsUsed(stored.data, credentials) : [];
  const secretFields = TEST_SECRET_FIELDS[kind].filter(
    (f) => predicted.includes(f) || named.includes(f),
  );
  const entered = Object.fromEntries(
    secretFields.filter((f) => secrets[f]).map((f) => [f, secrets[f]]),
  );
  // The request (target, entered secrets, driver) is built in the click handler: a mutationFn
  // reading `entered` would run the previous render's closure for a click right after the target
  // changed, and send a secret typed for the previous target (cleared in an effect) to the new one.
  const request = (target: ProfileTestTarget): TestRequest => {
    const extra = kind === 'ssh' ? { driver: driver || null } : {};
    if (profileId !== undefined) {
      const merged = { ...(credentials ?? {}), ...entered } as ProfileCredentialsInput;
      return {
        profileId,
        body: {
          ...target,
          ...(Object.keys(merged).length ? { credentials: merged } : {}),
          ...extra,
        },
      };
    }
    return { body: { ...target, kind, credentials: credentials ?? {}, ...extra } };
  };
  const test = useMutation({
    mutationFn: (r: TestRequest) =>
      r.profileId !== undefined
        ? profilesApi.test(r.profileId, r.body)
        : profilesApi.testNew(r.body),
    onError: (e) => {
      const f = secretRequiredFields(e);
      if (f) setNamed(f);
    },
  });
  const { reset } = test;
  useEffect(() => {
    if (open) {
      reset();
      setSecrets({});
      setNamed([]);
    }
  }, [open, reset]);
  // another target: what the server named for the previous one no longer applies
  // a secret typed for one target is never sent to another one: cleared with the target
  useEffect(() => {
    setNamed([]);
    setSecrets({});
    reset();
  }, [targetKind, deviceId, reset]);
  const secretErr = secretRequiredFields(test.error) !== null;

  const target = testTarget(targetKind, deviceId, host);
  return (
    <Modal
      open={open}
      onClose={onClose}
      title={name ? t('profiles.testTitle', { name }) : t('profiles.testUnsaved')}
      testId="profile-test-dialog"
      footer={
        <>
          <Button
            variant="primary"
            busy={test.isPending}
            disabled={!target}
            onClick={() => target && test.mutate(request(target))}
          >
            {t('profiles.runTest')}
          </Button>
          <Button onClick={onClose}>{t('common.close')}</Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="m-0 text-xs text-ink-muted">
          {t(kind === 'snmp' ? 'profiles.snmpTestHint' : 'profiles.sshTestHint')}
          {credentials && <> {t('profiles.testUnsavedHint')}</>}
        </p>
        <ModeRadios
          label={t('profiles.target')}
          value={targetKind}
          onChange={setTargetKind}
          options={[
            { value: 'device', label: t('profiles.targetDevice') },
            { value: 'host', label: t('profiles.targetHost') },
          ]}
        />
        {saved && (
          // [1.8.1] the two modes: the stored secret goes only to a device that uses the profile
          <p
            className="m-0 rounded-lg bg-chip px-3 py-2 text-[13px] text-ink-muted"
            data-testid="profile-test-mode"
          >
            {t(targetKind === 'device' ? 'profiles.modeDevice' : 'profiles.modeHost')}
          </p>
        )}
        {targetKind === 'device' ? (
          <Field label={t('profiles.device')}>
            <DevicePicker value={deviceId} onChange={setDeviceId} label={t('profiles.device')} />
          </Field>
        ) : (
          <Field label={t('profiles.host')} hint={t('profiles.hostHint')}>
            <Input
              value={host}
              onChange={(e) => setHost(e.target.value)}
              dir="ltr"
              maxLength={255}
              className="font-mono"
              placeholder="10.0.0.5"
            />
          </Field>
        )}
        {kind === 'ssh' && (
          <Field label={t('profiles.driver')} hint={t('driver.overrideHint')}>
            <DriverSelect
              drivers={runner.data?.drivers ?? []}
              value={driver}
              onChange={setDriver}
            />
          </Field>
        )}
        {secretErr && (
          <div data-testid="profile-test-secret-required">
            <Notice tone="warning" className="text-sm">
              {t(
                targetKind === 'device'
                  ? 'profiles.secretRequiredDevice'
                  : 'profiles.secretRequiredHost',
              )}
            </Notice>
          </div>
        )}
        {secretFields.length > 0 && (
          <SecretInputs
            fields={secretFields}
            values={secrets}
            onChange={(f, v) => setSecrets((x) => ({ ...x, [f]: v }))}
            missing={named}
          />
        )}
        {!secretErr && <ErrorBox error={test.error} format={connTestErrorMessage} />}
        {test.data && <ProfileTestResultView r={test.data} />}
      </div>
    </Modal>
  );
}
