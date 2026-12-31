// [1.11 stage E] The manual fields of an `ipmi` credential (profile form, group / device section):
// user name, password (write-only), port, cipher suite, each with its (i) help, and the notice that
// IPMI's own security is weaker than Redfish's.
import { useId, useState } from 'react';
import { IPMI_CIPHER_SUITES, type IpmiCredentials } from '../../../api/infraIpmi';
import { useInfraT } from '../../../i18n/infra';
import { Field, Input, Notice, Select } from '../../ui';
import { ipmiFormErrors, type IpmiForm } from './ipmiForm';

export function IpmiFields({
  value,
  onChange,
  existing,
}: {
  value: IpmiForm;
  onChange: (f: IpmiForm) => void;
  existing: IpmiCredentials | null | undefined;
}) {
  const ti = useInfraT();
  const id = useId();
  const set = <K extends keyof IpmiForm>(k: K, v: IpmiForm[K]) => onChange({ ...value, [k]: v });
  // an empty required field turns red once left (or typed in), not on opening the form
  const [seen, setSeen] = useState<Set<string>>(new Set());
  const see = (k: string) => () => setSeen((x) => (x.has(k) ? x : new Set(x).add(k)));
  const errs = ipmiFormErrors(value, existing).filter(
    (k) =>
      seen.has(k) ||
      (k === 'username' ? !!value.username : k === 'password' ? !!value.password : true),
  );
  const err = (k: 'username' | 'password' | 'port', ok: string) =>
    errs.includes(k) ? (
      <span className="text-status-down">{ti(`e.ipmi.err.${k}`)}</span>
    ) : ok ? (
      ti(ok)
    ) : undefined;
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="ipmi-fields">
      <p className="m-0 text-xs text-ink-muted sm:col-span-2">{ti('e.ipmi.intro')}</p>
      <Notice tone="warning" className="text-[13px] sm:col-span-2">
        <span data-testid="ipmi-weak">{ti('e.ipmi.weak')}</span>
      </Notice>
      {existing?.credentials_unreadable && (
        <p className="m-0 text-xs text-status-down sm:col-span-2">{ti('f0.cred.unreadable')}</p>
      )}
      <Field
        label={ti('e.ipmi.username')}
        required
        help={{ key: 'help.ipmi.username', fieldId: `${id}-user` }}
        hint={err('username', '')}
      >
        <Input
          id={`${id}-user`}
          value={value.username}
          onChange={(e) => set('username', e.target.value)}
          onBlur={see('username')}
          maxLength={16}
          dir="ltr"
          autoComplete="off"
          placeholder="monitor"
          aria-invalid={errs.includes('username')}
          data-testid="ipmi-username"
        />
      </Field>
      <Field
        label={ti('f0.cred.password')}
        required
        help={{ key: 'help.ipmi.password', fieldId: `${id}-pw` }}
        hint={err('password', existing?.password_set ? 'f0.cred.savedHidden' : '')}
      >
        <Input
          id={`${id}-pw`}
          type="password"
          autoComplete="new-password"
          value={value.password}
          maxLength={20}
          placeholder={existing?.password_set ? ti('f0.cred.savedHidden') : ''}
          onChange={(e) => set('password', e.target.value)}
          onBlur={see('password')}
          dir="ltr"
          aria-invalid={errs.includes('password')}
          data-testid="ipmi-password"
        />
      </Field>
      <Field
        label={ti('e.ipmi.port')}
        help={{ key: 'help.ipmi.port', fieldId: `${id}-port` }}
        hint={err('port', 'e.ipmi.portHint')}
      >
        <Input
          id={`${id}-port`}
          value={value.port}
          onChange={(e) => set('port', e.target.value)}
          inputMode="numeric"
          dir="ltr"
          placeholder="623"
          maxLength={5}
          aria-invalid={errs.includes('port')}
          data-testid="ipmi-port"
        />
      </Field>
      <Field
        label={ti('e.ipmi.cipher')}
        help={{ key: 'help.ipmi.cipher_suite', fieldId: `${id}-cipher` }}
      >
        <Select
          id={`${id}-cipher`}
          value={String(value.cipher_suite)}
          onChange={(e) => set('cipher_suite', Number(e.target.value) as IpmiForm['cipher_suite'])}
          data-testid="ipmi-cipher"
        >
          {IPMI_CIPHER_SUITES.map((c) => (
            <option key={c} value={c}>
              {ti(`e.ipmi.cipherName.${c}`)}
            </option>
          ))}
        </Select>
      </Field>
    </div>
  );
}
