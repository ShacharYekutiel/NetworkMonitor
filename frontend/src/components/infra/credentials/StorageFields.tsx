// [infra-S2] S2-F1: the manual fields of a `storage_api` credential (profile form, group / device
// section): user name, password (write-only), port, and the certificate checks of `http_api`.
import { useId } from 'react';
import type { StorageCredentials } from '../../../api/infraStorage';
import { useInfraT } from '../../../i18n/infra';
import { cx, Input } from '../../ui';
import { Secret, TlsFields } from './HttpApiFields';
import { storageFormErrors, type StorageForm } from './storageForm';

export function StorageFields({
  value,
  onChange,
  existing,
}: {
  value: StorageForm;
  onChange: (f: StorageForm) => void;
  /** the stored object the request merges over (null = a new object) */
  existing: StorageCredentials | null | undefined;
}) {
  const ti = useInfraT();
  const id = useId();
  const set = <K extends keyof StorageForm>(k: K, v: StorageForm[K]) =>
    onChange({ ...value, [k]: v });
  const errs = storageFormErrors(value, existing);
  const pinErr = errs.includes('pinRequired')
    ? 'pinRequired'
    : errs.includes('pinFormat')
      ? 'pinFormat'
      : null;
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="storage-fields">
      <p className="m-0 text-xs text-ink-muted sm:col-span-2">{ti('s2.cred.intro')}</p>
      {existing?.credentials_unreadable && (
        <p className="m-0 text-xs text-status-down sm:col-span-2">{ti('f0.cred.unreadable')}</p>
      )}
      <p className="m-0 text-xs text-ink-muted sm:col-span-2" data-testid="storage-auth">
        {ti('s2.cred.authBasic')}
      </p>
      <label className="block min-w-0">
        <span className="mb-1.5 block text-[13.5px] text-ink-muted">
          {ti('s2.cred.username')}
          <span className="ms-0.5 text-status-down">*</span>
        </span>
        <Input
          value={value.username}
          onChange={(e) => set('username', e.target.value)}
          maxLength={256}
          dir="ltr"
          autoComplete="off"
          placeholder="netmon-ro"
          aria-invalid={errs.includes('username')}
          aria-describedby={errs.includes('username') ? `${id}-username` : undefined}
          data-testid="storage-username"
        />
        {errs.includes('username') && (
          <span id={`${id}-username`} className="mt-1 block text-xs text-status-down">
            {ti('s2.cred.err.username')}
          </span>
        )}
      </label>
      <Secret
        label={ti('f0.cred.password')}
        value={value.password}
        isSet={!!existing?.password_set}
        clear={value.passwordClear}
        onValue={(v) => set('password', v)}
        onClear={(v) => onChange({ ...value, passwordClear: v, password: '' })}
        invalid={errs.includes('password')}
        testId="storage-password"
      />
      <label className="block min-w-0 sm:col-span-2 sm:max-w-[12rem]">
        <span className="mb-1.5 block text-[13.5px] text-ink-muted">{ti('s2.cred.port')}</span>
        <Input
          value={value.port}
          onChange={(e) => set('port', e.target.value)}
          inputMode="numeric"
          dir="ltr"
          placeholder="443"
          maxLength={5}
          aria-invalid={errs.includes('port')}
          aria-describedby={`${id}-port`}
          data-testid="storage-port"
        />
        <span
          id={`${id}-port`}
          className={cx(
            'mt-1.5 block text-xs',
            errs.includes('port') ? 'text-status-down' : 'text-ink-subtle',
          )}
        >
          {errs.includes('port') ? ti('s2.cred.err.port') : ti('s2.cred.portHint')}
        </span>
      </label>
      <TlsFields
        value={value}
        onChange={(p) => onChange({ ...value, ...p })}
        pinErr={pinErr}
        caErr={errs.includes('caFormat')}
        testIdPrefix="storage"
      />
    </div>
  );
}
