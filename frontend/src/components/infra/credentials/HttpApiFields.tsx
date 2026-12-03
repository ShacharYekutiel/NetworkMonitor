// [infra-F0] F0-F3: the manual fields of an `http_api` credential (profile form, group / device
// section). Secrets are write-only: "saved (hidden)" from `password_set` / `token_set`, an empty field
// keeps the stored secret, nothing stored is ever shown or kept in the form.
import { useId } from 'react';
import { useTranslation } from 'react-i18next';
import type { HttpApiCredentials } from '../../../api/infra';
import { useInfraT } from '../../../i18n/infra';
import { ModeRadios } from '../../CredentialModePicker';
import { Checkbox, FieldGroup, Input, Notice, Textarea } from '../../ui';
import { httpFormErrors, type HttpApiForm } from './httpApiForm';

/** A write-only secret: never pre-filled; "saved (hidden)" when one is stored; clear sends "". */
export function Secret({
  label,
  value,
  isSet,
  clear,
  onValue,
  onClear,
  invalid,
  testId,
}: {
  label: string;
  value: string;
  isSet: boolean;
  clear: boolean;
  onValue: (v: string) => void;
  onClear: (v: boolean) => void;
  invalid: boolean;
  testId: string;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  const id = useId();
  return (
    <div className="min-w-0">
      <label className="block min-w-0">
        <span className="mb-1.5 block text-[13.5px] text-ink-muted">
          {label}
          <span className="ms-0.5 text-status-down">*</span>
        </span>
        <Input
          type="password"
          autoComplete="new-password"
          value={value}
          disabled={clear}
          placeholder={isSet ? ti('f0.cred.savedHidden') : ''}
          onChange={(e) => onValue(e.target.value)}
          dir="ltr"
          aria-invalid={invalid}
          aria-describedby={`${id}-h`}
          data-testid={testId}
        />
        <span
          id={`${id}-h`}
          className={
            invalid ? 'mt-1 block text-xs text-status-down' : 'mt-1.5 block text-xs text-ink-subtle'
          }
        >
          {invalid
            ? ti('f0.cred.err.secret')
            : isSet
              ? t('secret.keepHint')
              : ti('f0.cred.secretHint')}
        </span>
      </label>
      {isSet && (
        <span className="mt-1 block">
          <Checkbox label={t('secret.clear')} checked={clear} onChange={onClear} />
        </span>
      )}
    </div>
  );
}

export function HttpApiFields({
  value,
  onChange,
  existing,
}: {
  value: HttpApiForm;
  onChange: (f: HttpApiForm) => void;
  /** the stored object the request merges over (null = a new object) */
  existing: HttpApiCredentials | null | undefined;
}) {
  const ti = useInfraT();
  const id = useId();
  const set = <K extends keyof HttpApiForm>(k: K, v: HttpApiForm[K]) =>
    onChange({ ...value, [k]: v });
  const errs = httpFormErrors(value, existing);
  const pinErr = errs.includes('pinRequired')
    ? 'pinRequired'
    : errs.includes('pinFormat')
      ? 'pinFormat'
      : null;
  const err = (k: string) => (
    <span id={`${id}-${k}`} className="mt-1 block text-xs text-status-down">
      {ti(`f0.cred.err.${k}`)}
    </span>
  );
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="http-api-fields">
      {existing?.credentials_unreadable && (
        <p className="m-0 text-xs text-status-down sm:col-span-2">{ti('f0.cred.unreadable')}</p>
      )}
      <FieldGroup label={ti('f0.cred.auth')} className="sm:col-span-2">
        <ModeRadios
          label={ti('f0.cred.auth')}
          value={value.auth}
          onChange={(v) => set('auth', v)}
          options={(['none', 'basic', 'bearer'] as const).map((a) => ({
            value: a,
            label: ti(`f0.cred.authKind.${a}`),
          }))}
          testId="http-auth"
          wrap
        />
      </FieldGroup>
      {value.auth === 'basic' && (
        <>
          <label className="block min-w-0">
            <span className="mb-1.5 block text-[13.5px] text-ink-muted">
              {ti('f0.cred.username')}
              <span className="ms-0.5 text-status-down">*</span>
            </span>
            <Input
              value={value.username}
              onChange={(e) => set('username', e.target.value)}
              maxLength={128}
              dir="ltr"
              autoComplete="off"
              aria-invalid={errs.includes('username')}
              aria-describedby={errs.includes('username') ? `${id}-username` : undefined}
              data-testid="http-username"
            />
            {errs.includes('username') && err('username')}
          </label>
          <Secret
            label={ti('f0.cred.password')}
            value={value.password}
            isSet={!!existing?.password_set}
            clear={value.passwordClear}
            onValue={(v) => set('password', v)}
            onClear={(v) => onChange({ ...value, passwordClear: v, password: '' })}
            invalid={errs.includes('password')}
            testId="http-password"
          />
        </>
      )}
      {value.auth === 'bearer' && (
        <div className="sm:col-span-2">
          <Secret
            label={ti('f0.cred.token')}
            value={value.token}
            isSet={!!existing?.token_set}
            clear={value.tokenClear}
            onValue={(v) => set('token', v)}
            onClear={(v) => onChange({ ...value, tokenClear: v, token: '' })}
            invalid={errs.includes('token')}
            testId="http-token"
          />
        </div>
      )}
      <TlsFields
        value={value}
        onChange={(p) => onChange({ ...value, ...p })}
        pinErr={pinErr}
        caErr={errs.includes('caFormat')}
        testIdPrefix="http"
      />
    </div>
  );
}

type Tls = { verify_tls: boolean; ca_pem: string; pinned_sha256: string };

/** Certificate checks of a node-table kind (`http_api`, [infra-S1] `vsphere`: the same TLS rules). */
export function TlsFields({
  value,
  onChange,
  pinErr,
  caErr,
  testIdPrefix,
}: {
  value: Tls;
  onChange: (p: Partial<Tls>) => void;
  pinErr: 'pinRequired' | 'pinFormat' | null;
  caErr: boolean;
  testIdPrefix: string;
}) {
  const ti = useInfraT();
  const id = useId();
  const err = (k: string) => (
    <span id={`${id}-${k}`} className="mt-1 block text-xs text-status-down">
      {ti(`f0.cred.err.${k}`)}
    </span>
  );
  return (
    <>
      <div className="grid gap-2 sm:col-span-2">
        <Checkbox
          label={ti('f0.cred.verifyTls')}
          checked={value.verify_tls}
          onChange={(v) => onChange({ verify_tls: v })}
        />
        {!value.verify_tls && (
          <Notice tone="warning" className="text-[13px]">
            {ti('f0.cred.verifyOffWarn')}
          </Notice>
        )}
      </div>
      <label className="block min-w-0 sm:col-span-2">
        <span className="mb-1.5 block text-[13.5px] text-ink-muted">
          {ti('f0.cred.pin')}
          {!value.verify_tls && <span className="ms-0.5 text-status-down">*</span>}
        </span>
        <Input
          value={value.pinned_sha256}
          onChange={(e) => onChange({ pinned_sha256: e.target.value })}
          dir="ltr"
          maxLength={100}
          className="font-mono text-[13px]"
          spellCheck={false}
          autoComplete="off"
          aria-invalid={!!pinErr}
          aria-describedby={pinErr ? `${id}-${pinErr}` : `${id}-pinHint`}
          data-testid={`${testIdPrefix}-pin`}
        />
        {pinErr ? (
          err(pinErr)
        ) : (
          <span id={`${id}-pinHint`} className="mt-1.5 block text-xs text-ink-subtle">
            {ti('f0.cred.pinHint')}
          </span>
        )}
      </label>
      <label className="block min-w-0 sm:col-span-2">
        <span className="mb-1.5 block text-[13.5px] text-ink-muted">{ti('f0.cred.ca')}</span>
        <Textarea
          rows={3}
          value={value.ca_pem}
          onChange={(e) => onChange({ ca_pem: e.target.value })}
          dir="ltr"
          spellCheck={false}
          className="font-mono text-[12px]"
          placeholder="-----BEGIN CERTIFICATE-----"
          aria-invalid={caErr}
          aria-describedby={caErr ? `${id}-caFormat` : undefined}
          maxLength={65536}
        />
        {caErr ? (
          err('caFormat')
        ) : (
          <span className="mt-1.5 block text-xs text-ink-subtle">{ti('f0.cred.caHint')}</span>
        )}
      </label>
    </>
  );
}
