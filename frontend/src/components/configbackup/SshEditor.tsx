import { useState, type ReactNode } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints3, qk3 } from '../../api/endpoints3';
import type {
  BackupMode,
  SshCredentials,
  SshCredentialsInput,
  SshTestResult,
} from '../../api/types3';
import { BACKUP_MODES } from '../../api/types3';
import { useFeatures } from '../../hooks/features';
import { sshFormErrors, type SecretState, type SshForm } from '../../lib/configBackup';
import { CheckIcon, XIcon } from '../icons';
import { Button, Checkbox, ErrorBox, Field, Input, Select, Textarea } from '../ui';
import { connTestErrorMessage } from '../../lib/connTestError';

export function Secret({
  label,
  state,
  isSet,
  onChange,
  multiline,
  help,
}: {
  label: string;
  state: SecretState;
  isSet: boolean;
  onChange: (s: SecretState) => void;
  multiline?: boolean;
  /** [help] the (i) of the secret (the clear box: help.common.secretClear) */
  help?: string;
}) {
  const { t } = useTranslation();
  return (
    <div>
      <Field label={label} hint={isSet ? t('secret.keepHint') : undefined} help={help}>
        {multiline ? (
          <Textarea
            rows={3}
            value={state.value}
            disabled={state.clear}
            placeholder={isSet ? t('secret.stored') : '-----BEGIN OPENSSH PRIVATE KEY-----'}
            onChange={(e) => onChange({ ...state, value: e.target.value })}
            dir="ltr"
            spellCheck={false}
            autoComplete="off"
            className="font-mono text-xs"
          />
        ) : (
          <Input
            type="password"
            autoComplete="new-password"
            value={state.value}
            disabled={state.clear}
            placeholder={isSet ? t('secret.stored') : ''}
            onChange={(e) => onChange({ ...state, value: e.target.value })}
            dir="ltr"
          />
        )}
      </Field>
      {isSet && (
        <span className="mt-1 block">
          <Checkbox
            label={t('secret.clear')}
            checked={state.clear}
            onChange={(v) => onChange({ ...state, clear: v })}
            help={help ? 'help.common.secretClear' : undefined}
          />
        </span>
      )}
    </div>
  );
}

/** Steps of an SSH test (device test or connection profile test). */
export function SshTestView({
  r,
}: {
  r: Pick<SshTestResult, 'steps' | 'driver'> & { output_preview?: string | null };
}) {
  const { t } = useTranslation();
  return (
    <div className="space-y-2 text-sm" data-testid="ssh-test-result">
      <ul className="space-y-1">
        {r.steps.map((s) => (
          <li key={s.step} className="flex flex-wrap items-center gap-2">
            {s.ok ? (
              <CheckIcon size={14} className="text-status-up" aria-label={t('ldap.ok')} />
            ) : (
              <XIcon size={14} className="text-status-down" aria-label={t('ldap.failed')} />
            )}
            <span className="font-medium">{t(`ssh.step.${s.step}`)}</span>
            <bdi dir="ltr" className="font-mono text-xs text-ink-muted">
              {s.detail}
            </bdi>
            <span className="text-xs tabular-nums text-ink-subtle">{s.ms} ms</span>
          </li>
        ))}
      </ul>
      {r.driver && (
        <p className="text-xs text-ink-muted">
          {t('driver.label')}: <bdi dir="ltr">{r.driver}</bdi>
        </p>
      )}
      {r.output_preview && (
        <pre
          dir="ltr"
          className="max-h-48 overflow-auto rounded bg-surface-sunken p-2 text-left font-mono text-xs text-ink"
        >
          {r.output_preview}
        </pre>
      )}
    </div>
  );
}

/**
 * [3] SSH credential fields (no inherit choice, no submit logic): the manual mode of groups and
 * devices and the connection profile form.
 */
export function SshFields({
  value,
  onChange,
  existing,
}: {
  value: SshForm;
  onChange: (f: SshForm) => void;
  existing: SshCredentials | null | undefined;
}) {
  const { t } = useTranslation();
  const set = <K extends keyof SshForm>(k: K, v: SshForm[K]) => onChange({ ...value, [k]: v });
  const errs = sshFormErrors({ ...value, own: true }, existing);
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="ssh-fields">
      {existing?.credentials_unreadable && (
        <p className="text-xs text-status-down sm:col-span-2">{t('ssh.unreadable')}</p>
      )}
      <Field label={t('ssh.username')} required help="help.ssh.username">
        <Input
          value={value.username}
          onChange={(e) => set('username', e.target.value)}
          maxLength={64}
          dir="ltr"
          autoComplete="off"
        />
      </Field>
      <Field label={t('ssh.port')} help="help.ssh.port">
        <Input
          type="number"
          min={1}
          max={65535}
          value={value.port}
          onChange={(e) => set('port', e.target.value)}
          dir="ltr"
        />
      </Field>
      <Secret
        label={t('ssh.password')}
        state={value.password}
        isSet={!!existing?.password_set}
        onChange={(s) => set('password', s)}
        help="help.ssh.password"
      />
      <Secret
        label={t('ssh.enablePassword')}
        state={value.enable_password}
        isSet={!!existing?.enable_password_set}
        onChange={(s) => set('enable_password', s)}
        help="help.ssh.enablePassword"
      />
      <div className="sm:col-span-2">
        <Secret
          label={t('ssh.privateKey')}
          state={value.private_key}
          isSet={!!existing?.private_key_set}
          onChange={(s) => set('private_key', s)}
          multiline
          help="help.ssh.privateKey"
        />
      </div>
      <Secret
        label={t('ssh.passphrase')}
        state={value.passphrase}
        isSet={!!existing?.passphrase_set}
        onChange={(s) => set('passphrase', s)}
        help="help.ssh.passphrase"
      />
      <div className="flex items-end pb-1.5">
        <Checkbox
          label={t('ssh.legacy')}
          checked={value.legacy_algorithms}
          onChange={(v) => set('legacy_algorithms', v)}
          help="help.ssh.legacy"
        />
      </div>
      <p className="text-xs text-ink-muted sm:col-span-2">{t('ssh.legacyHint')}</p>
      {errs.length > 0 && (
        <ul className="text-xs text-status-down sm:col-span-2">
          {errs.map((e) => (
            <li key={e}>{t(e)}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

/**
 * [3] The SSH section of the group / device forms: the credential choice (`children`, the
 * connection-profile picker) plus, for devices, the backup mode, driver override and a
 * connection test (no version is stored).
 */
export function SshSection({
  children,
  startOpen,
  deviceId,
  testCredentials,
  testDisabled,
  mode,
  onMode,
  driver,
  onDriver,
}: {
  children: ReactNode;
  startOpen: boolean;
  deviceId?: number;
  /** the unsaved manual credentials to test with (merged over the effective ones) */
  testCredentials?: SshCredentialsInput;
  testDisabled?: boolean;
  mode?: BackupMode;
  onMode?: (m: BackupMode) => void;
  driver?: string;
  onDriver?: (d: string) => void;
}) {
  const { t } = useTranslation();
  const { features } = useFeatures();
  const [open, setOpen] = useState(startOpen || (mode !== undefined && mode !== 'auto'));
  const runner = useQuery({
    queryKey: qk3.backupRunner,
    queryFn: endpoints3.backupRunner,
    enabled: open && features.config_backup && onDriver !== undefined,
    staleTime: 60_000,
  });
  const [result, setResult] = useState<SshTestResult | null>(null);
  const test = useMutation({
    mutationFn: () =>
      endpoints3.sshTest(deviceId as number, {
        ...(testCredentials ? { ssh_credentials: testCredentials } : {}),
        driver: driver || null,
      }),
    onMutate: () => setResult(null),
    onSuccess: setResult,
  });
  const drivers = runner.data?.drivers ?? [];
  return (
    <details
      open={open}
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
      className="rounded-lg border border-line px-4 py-3.5"
      data-testid="ssh-editor"
    >
      <summary className="cursor-pointer text-xs font-semibold text-ink-muted">
        {t('ssh.title')}
      </summary>
      <div className="mt-3 space-y-3">
        {!features.config_backup && (
          <p className="text-xs text-ink-muted">{t('ssh.prepareHint')}</p>
        )}
        {children}
        {mode !== undefined && onMode && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field
              label={t('configBackup.mode')}
              hint={t(`configBackup.modeHint.${mode}`)}
              help="help.ssh.backupMode"
            >
              <Select value={mode} onChange={(e) => onMode(e.target.value as BackupMode)}>
                {BACKUP_MODES.map((m) => (
                  <option key={m} value={m}>
                    {t(`configBackup.modes.${m}`)}
                  </option>
                ))}
              </Select>
            </Field>
            {onDriver && (
              <Field
                label={t('driver.override')}
                hint={t('driver.overrideHint')}
                help="help.ssh.driver"
              >
                <DriverSelect drivers={drivers} value={driver ?? ''} onChange={onDriver} />
              </Field>
            )}
          </div>
        )}
        {deviceId !== undefined && (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                busy={test.isPending}
                disabled={testDisabled}
                onClick={() => test.mutate()}
              >
                {t('ssh.test')}
              </Button>
              <span className="text-xs text-ink-muted">{t('ssh.testHint')}</span>
            </div>
            <ErrorBox error={test.error} format={connTestErrorMessage} />
            {result && <SshTestView r={result} />}
          </div>
        )}
      </div>
    </details>
  );
}

/** Driver override: a select of the known drivers, or a free text field when none are listed. */
export function DriverSelect({
  drivers,
  value,
  onChange,
  ariaLabel,
  id,
}: {
  drivers: { id: string; name: string; confidence?: string }[];
  value: string;
  onChange: (d: string) => void;
  ariaLabel?: string;
  /** [help] set by <Field help> while the help is on */
  id?: string;
}) {
  const { t } = useTranslation();
  return drivers.length ? (
    <Select id={id} value={value} onChange={(e) => onChange(e.target.value)} aria-label={ariaLabel}>
      <option value="">{t('driver.auto')}</option>
      {drivers.map((d) => (
        <option key={d.id} value={d.id}>
          {d.name}
          {d.confidence === 'unverified' ? ` (${t('driver.unverified')})` : ''}
        </option>
      ))}
    </Select>
  ) : (
    <Input
      id={id}
      value={value}
      onChange={(e) => onChange(e.target.value.trim())}
      placeholder={t('driver.auto')}
      aria-label={ariaLabel}
      dir="ltr"
    />
  );
}
