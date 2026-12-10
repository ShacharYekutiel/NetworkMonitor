import { useTranslation } from 'react-i18next';
import type { SnmpCredentials } from '../api/types';
import type { SnmpFormState } from '../lib/snmp';
import { Checkbox, Field, Input, Select, type HelpSpec } from './ui';
import { SNMP_RANGES } from '../lib/snmp';

/**
 * The SNMP credential fields (no inherit choice, no submit logic): used for the manual mode of
 * groups and devices and inside the connection profile form. `existing` = the stored object
 * (for the "stored" hints of the write-only secrets).
 */
export function SnmpFields({
  value,
  onChange,
  existing,
}: {
  value: SnmpFormState;
  onChange: (v: SnmpFormState) => void;
  existing: SnmpCredentials | null;
}) {
  const { t } = useTranslation();
  const set = <K extends keyof SnmpFormState>(k: K, v: SnmpFormState[K]) =>
    onChange({ ...value, [k]: v });
  const auth = value.v3_security_level !== 'noAuthNoPriv';
  const priv = value.v3_security_level === 'authPriv';
  return (
    <div data-testid="snmp-fields">
      {existing?.credentials_unreadable && (
        <p className="mb-2 text-xs text-status-down">{t('snmp.unreadable')}</p>
      )}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Field label={t('snmp.version')} help="help.snmp.version">
          <Select
            value={value.version}
            onChange={(e) => set('version', e.target.value as SnmpFormState['version'])}
          >
            <option value="v1">v1</option>
            <option value="v2c">v2c</option>
            <option value="v3">v3</option>
          </Select>
        </Field>
        <Field label={t('snmp.port')} help="help.snmp.port">
          <Input
            type="number"
            min={SNMP_RANGES.port.min}
            max={SNMP_RANGES.port.max}
            value={value.port}
            onChange={(e) => set('port', e.target.value)}
            dir="ltr"
          />
        </Field>
        <Field label={t('snmp.timeout')} help="help.snmp.timeout_s">
          <Input
            type="number"
            min={SNMP_RANGES.timeout_s.min}
            max={SNMP_RANGES.timeout_s.max}
            value={value.timeout_s}
            onChange={(e) => set('timeout_s', e.target.value)}
            dir="ltr"
          />
        </Field>
        <Field label={t('snmp.retries')} help="help.snmp.retries">
          <Input
            type="number"
            min={SNMP_RANGES.retries.min}
            max={SNMP_RANGES.retries.max}
            value={value.retries}
            onChange={(e) => set('retries', e.target.value)}
            dir="ltr"
          />
        </Field>
        {value.version !== 'v3' ? (
          <SecretField
            label={t('snmp.community')}
            className="col-span-2"
            value={value.community}
            isSet={value.community_set}
            clear={value.community_clear}
            onValue={(v) => set('community', v)}
            onClear={(v) => set('community_clear', v)}
            emptyHint={t('snmp.communityDefaultHint')}
            help="help.snmp.community"
          />
        ) : (
          <>
            <Field label={t('snmp.v3Username')} className="col-span-2" help="help.snmp.v3Username">
              <Input
                value={value.v3_username}
                onChange={(e) => set('v3_username', e.target.value)}
                dir="ltr"
              />
            </Field>
            <Field
              label={t('snmp.securityLevel')}
              className="col-span-2"
              help="help.snmp.securityLevel"
            >
              <Select
                value={value.v3_security_level}
                onChange={(e) =>
                  set('v3_security_level', e.target.value as SnmpFormState['v3_security_level'])
                }
              >
                <option value="noAuthNoPriv">noAuthNoPriv</option>
                <option value="authNoPriv">authNoPriv</option>
                <option value="authPriv">authPriv</option>
              </Select>
            </Field>
            {auth && (
              <>
                <Field label={t('snmp.authProtocol')} help="help.snmp.authProtocol">
                  <Select
                    value={value.v3_auth_protocol}
                    onChange={(e) =>
                      set('v3_auth_protocol', e.target.value as SnmpFormState['v3_auth_protocol'])
                    }
                  >
                    {['MD5', 'SHA', 'SHA224', 'SHA256', 'SHA384', 'SHA512'].map((p) => (
                      <option key={p}>{p}</option>
                    ))}
                  </Select>
                </Field>
                <SecretField
                  label={t('snmp.authKey')}
                  value={value.v3_auth_key}
                  isSet={!!existing?.v3_auth_key_set}
                  clear={value.v3_auth_key_clear}
                  onValue={(v) => set('v3_auth_key', v)}
                  onClear={(v) => set('v3_auth_key_clear', v)}
                  help="help.snmp.authKey"
                />
              </>
            )}
            {priv && (
              <>
                <Field label={t('snmp.privProtocol')} help="help.snmp.privProtocol">
                  <Select
                    value={value.v3_priv_protocol}
                    onChange={(e) =>
                      set('v3_priv_protocol', e.target.value as SnmpFormState['v3_priv_protocol'])
                    }
                  >
                    {['DES', 'AES128', 'AES192', 'AES256'].map((p) => (
                      <option key={p}>{p}</option>
                    ))}
                  </Select>
                </Field>
                <SecretField
                  label={t('snmp.privKey')}
                  value={value.v3_priv_key}
                  isSet={!!existing?.v3_priv_key_set}
                  clear={value.v3_priv_key_clear}
                  onValue={(v) => set('v3_priv_key', v)}
                  onClear={(v) => set('v3_priv_key_clear', v)}
                  help="help.snmp.privKey"
                />
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
}

export function SecretField({
  label,
  value,
  isSet,
  clear,
  onValue,
  onClear,
  className,
  emptyHint,
  error,
  testId,
  help,
}: {
  label: string;
  value: string;
  isSet: boolean;
  clear: boolean;
  onValue: (v: string) => void;
  onClear: (v: boolean) => void;
  className?: string;
  /** Hint when nothing is stored yet. */
  emptyHint?: string;
  /** [1.8.1] shown instead of the hint, the field highlighted (e.g. 422 secret_required) */
  error?: string;
  testId?: string;
  /** [help] the (i) of the secret (the clear box has the shared help.common.secretClear) */
  help?: HelpSpec;
}) {
  const { t } = useTranslation();
  return (
    <div className={className}>
      <Field
        label={label}
        help={help}
        hint={
          error ? (
            <span className="text-status-down">{error}</span>
          ) : isSet ? (
            t('secret.keepHint')
          ) : (
            emptyHint
          )
        }
      >
        <Input
          type="password"
          autoComplete="new-password"
          aria-invalid={!!error}
          data-testid={testId}
          value={value}
          disabled={clear}
          placeholder={isSet ? t('secret.stored') : ''}
          onChange={(e) => onValue(e.target.value)}
          dir="ltr"
        />
      </Field>
      {isSet && (
        <span className="mt-1 block">
          <Checkbox
            label={t('secret.clear')}
            checked={clear}
            onChange={onClear}
            help={help ? 'help.common.secretClear' : undefined}
          />
        </span>
      )}
    </div>
  );
}
