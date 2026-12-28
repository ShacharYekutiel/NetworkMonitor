// [infra-S6] S6-F1: the manual fields of the `ldap` and `psrp` credentials (profile form, group /
// device section; architecture § IT.11.4).
// - `ldap`: the source — the AD login settings (nothing else to enter) or own settings: domain
//   controllers (1–4, one per line) or a domain found through DNS (not both), LDAPS or StartTLS (plain
//   LDAP is refused, no switch), a UPN and a password (write-only), the certificate checks.
// - `psrp`: a dedicated account for the Exchange management cmdlets, Kerberos only — UPN, password or
//   keytab (write-only), realm, KDCs (the S3 KDC-with-SSO hint and warning), HTTPS (HTTP only while the
//   protection "cmdlets over HTTPS only" is off, with a link to it), port, certificate checks.
import { useId, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { endpoints, qk } from '../../../api/endpoints';
import {
  LDAP_HOSTS_MAX,
  LDAP_PORT,
  PSRP_PORT,
  type LdapCredentials,
  type PsrpCredentials,
} from '../../../api/infraExchange';
import { WINRM_KDC_MAX } from '../../../api/infraServers';
import { useInfraT } from '../../../i18n/infra';
import { KerberosFqdnHint } from './KerberosHint';
import { cx, Input, Notice, Textarea } from '../../ui';
import { ModeRadios } from '../../CredentialModePicker';
import { INFRA_PROTECTIONS_ANCHOR } from '../settings/InfraProtections';
import { Secret, TlsFields } from './HttpApiFields';
import {
  ldapFormErrors,
  psrpFormErrors,
  type LdapForm,
  type LdapFormError,
  type PsrpForm,
  type PsrpFormError,
} from './ldapForm';
import { KeytabField } from './WinrmFields';
import { kdcList } from './winrmForm';
import { withoutLoginErrors, type AccountLogin } from './accountLogin';

const label = 'mb-1.5 block text-[13.5px] text-ink-muted';

/** `infra_exchange_psrp_https_only` (owner item 28): absent / not read yet → ON (protective). */
export function usePsrpHttpsOnly(enabled: boolean): boolean {
  const q = useQuery({
    queryKey: qk.settings,
    queryFn: endpoints.settings,
    enabled,
    staleTime: 30_000,
  });
  return (q.data as Record<string, unknown> | undefined)?.infra_exchange_psrp_https_only !== false;
}

function Err({ code, kind }: { code: string; kind: 'ldap' | 'psrp' }) {
  const ti = useInfraT();
  return (
    <span className="mt-1 block text-xs text-status-down" data-testid={`${kind}-err-${code}`}>
      {ti(`s6.${kind}.err.${code}`)}
    </span>
  );
}

function ProtectionLink({ children }: { children: ReactNode }) {
  return (
    <Link
      to={`/settings?tab=features#${INFRA_PROTECTIONS_ANCHOR}`}
      className="text-accent-ink underline underline-offset-2"
    >
      {children}
    </Link>
  );
}

function Port({
  value,
  onChange,
  def,
  invalid,
  testId,
}: {
  value: string;
  onChange: (v: string) => void;
  def: number;
  invalid: boolean;
  testId: string;
}) {
  const ti = useInfraT();
  return (
    <label className="block min-w-0 sm:max-w-[12rem]">
      <span className={label}>{ti('s3.cred.port')}</span>
      <Input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        inputMode="numeric"
        dir="ltr"
        placeholder={String(def)}
        maxLength={5}
        aria-invalid={invalid}
        data-testid={testId}
      />
      <span
        className={cx('mt-1.5 block text-xs', invalid ? 'text-status-down' : 'text-ink-subtle')}
      >
        {invalid ? ti('s3.cred.err.port') : ti('s3.cred.portHint', { port: def })}
      </span>
    </label>
  );
}

export function LdapFields({
  value,
  onChange,
  existing,
  account,
}: {
  value: LdapForm;
  onChange: (f: LdapForm) => void;
  existing: LdapCredentials | null | undefined;
  /** [idea-S9] the shared-account choice (profile form only) */
  account?: AccountLogin;
}) {
  const ti = useInfraT();
  const set = <K extends keyof LdapForm>(k: K, v: LdapForm[K]) => onChange({ ...value, [k]: v });
  const errs = withoutLoginErrors(ldapFormErrors(value, existing), !!account?.on);
  const has = (k: LdapFormError) => errs.includes(k);
  const own = value.source === 'credential';
  const pinErr = has('pinRequired') ? 'pinRequired' : has('pinFormat') ? 'pinFormat' : null;
  return (
    <div
      className="grid grid-cols-1 gap-3 sm:grid-cols-2"
      data-testid="ldap-fields"
      data-source={value.source}
    >
      <p className="m-0 text-xs text-ink-muted sm:col-span-2">{ti('s6.ldap.intro')}</p>
      {existing?.credentials_unreadable && (
        <p className="m-0 text-xs text-status-down sm:col-span-2">{ti('f0.cred.unreadable')}</p>
      )}
      <div className="sm:col-span-2">
        <ModeRadios
          label={ti('s6.ldap.source')}
          value={value.source}
          onChange={(v) => set('source', v as LdapForm['source'])}
          options={[
            { value: 'login_settings', label: ti('s6.ldap.sourceLogin') },
            { value: 'credential', label: ti('s6.ldap.sourceOwn') },
          ]}
          testId="ldap-source"
        />
        <span className="mt-1.5 block text-xs text-ink-subtle" data-testid="ldap-source-hint">
          {ti(own ? 's6.ldap.sourceOwnHint' : 's6.ldap.sourceLoginHint')}
        </span>
      </div>
      {own && (
        <>
          <label className="block min-w-0">
            <span className={label}>{ti('s6.ldap.hosts')}</span>
            <Textarea
              rows={2}
              value={value.hosts}
              onChange={(e) => set('hosts', e.target.value)}
              dir="ltr"
              spellCheck={false}
              className="font-mono text-[12.5px]"
              placeholder="dc01.example.test"
              aria-invalid={has('hosts') || has('both') || has('target')}
              data-testid="ldap-hosts"
            />
            {has('hosts') ? (
              <Err code="hosts" kind="ldap" />
            ) : (
              <span className="mt-1.5 block text-xs text-ink-subtle">
                {ti('s6.ldap.hostsHint', { max: LDAP_HOSTS_MAX })}
              </span>
            )}
          </label>
          <label className="block min-w-0">
            <span className={label}>{ti('s6.ldap.domain')}</span>
            <Input
              value={value.domain}
              onChange={(e) => set('domain', e.target.value)}
              dir="ltr"
              maxLength={253}
              placeholder="example.test"
              aria-invalid={has('domain') || has('both') || has('target')}
              data-testid="ldap-domain"
            />
            {has('domain') ? (
              <Err code="domain" kind="ldap" />
            ) : (
              <span className="mt-1.5 block text-xs text-ink-subtle">
                {ti('s6.ldap.domainHint')}
              </span>
            )}
          </label>
          {(has('target') || has('both')) && (
            <p className="m-0 sm:col-span-2">
              <Err code={has('both') ? 'both' : 'target'} kind="ldap" />
            </p>
          )}
          <div className="grid gap-1.5 sm:col-span-2">
            <ModeRadios
              label={ti('s6.ldap.security')}
              value={value.security}
              onChange={(v) => set('security', v as LdapForm['security'])}
              options={[
                { value: 'ldaps', label: ti('s6.ldap.ldaps', { port: LDAP_PORT.ldaps }) },
                { value: 'starttls', label: ti('s6.ldap.starttls', { port: LDAP_PORT.starttls }) },
              ]}
              testId="ldap-security"
            />
            <span className="text-xs text-ink-subtle" data-testid="ldap-plain-refused">
              {ti('s6.ldap.plainRefused')}
            </span>
          </div>
          <Port
            value={value.port}
            onChange={(v) => set('port', v)}
            def={LDAP_PORT[value.security]}
            invalid={has('port')}
            testId="ldap-port"
          />
          <span className="hidden sm:block" />
          {account?.picker}
          {!account?.on && (
            <>
              <label className="block min-w-0">
                <span className={label}>
                  {ti('s6.ldap.username')}
                  <span className="ms-0.5 text-status-down">*</span>
                </span>
                <Input
                  value={value.username}
                  onChange={(e) => set('username', e.target.value)}
                  maxLength={256}
                  dir="ltr"
                  autoComplete="off"
                  placeholder="netmon-read@example.test"
                  aria-invalid={has('username')}
                  data-testid="ldap-username"
                />
                {has('username') ? (
                  <Err code="username" kind="ldap" />
                ) : (
                  <span className="mt-1.5 block text-xs text-ink-subtle">{ti('s6.upnHint')}</span>
                )}
              </label>
              <Secret
                label={ti('f0.cred.password')}
                value={value.password}
                isSet={!!existing?.password_set}
                clear={value.passwordClear}
                onValue={(v) => set('password', v)}
                onClear={(v) => onChange({ ...value, passwordClear: v, password: '' })}
                invalid={has('password')}
                testId="ldap-password"
              />
            </>
          )}
          <TlsFields
            value={value}
            onChange={(p) => onChange({ ...value, ...p })}
            pinErr={pinErr}
            caErr={has('caFormat')}
            testIdPrefix="ldap"
          />
        </>
      )}
    </div>
  );
}

export function PsrpFields({
  value,
  onChange,
  existing,
  httpsOnly,
  kdcRequired,
  account,
}: {
  value: PsrpForm;
  onChange: (f: PsrpForm) => void;
  existing: PsrpCredentials | null | undefined;
  httpsOnly: boolean;
  kdcRequired?: boolean;
  /** [idea-S9] the shared-account choice (profile form only) */
  account?: AccountLogin;
}) {
  const ti = useInfraT();
  const id = useId();
  const set = <K extends keyof PsrpForm>(k: K, v: PsrpForm[K]) => onChange({ ...value, [k]: v });
  const errs = withoutLoginErrors(psrpFormErrors(value, existing, httpsOnly), !!account?.on);
  const has = (k: PsrpFormError) => errs.includes(k);
  const pinErr = has('pinRequired') ? 'pinRequired' : has('pinFormat') ? 'pinFormat' : null;
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="psrp-fields">
      <p className="m-0 text-xs text-ink-muted sm:col-span-2">{ti('s6.psrp.intro')}</p>
      {existing?.credentials_unreadable && (
        <p className="m-0 text-xs text-status-down sm:col-span-2">{ti('f0.cred.unreadable')}</p>
      )}
      {account?.picker}
      {!account?.on && (
        <>
          <label className="block min-w-0">
            <span className={label}>
              {ti('s6.psrp.username')}
              <span className="ms-0.5 text-status-down">*</span>
            </span>
            <Input
              value={value.username}
              onChange={(e) => set('username', e.target.value)}
              maxLength={256}
              dir="ltr"
              autoComplete="off"
              placeholder="netmon-exch@example.test"
              aria-invalid={has('username')}
              aria-describedby={`${id}-u`}
              data-testid="psrp-username"
            />
            {has('username') ? (
              <Err code="username" kind="psrp" />
            ) : (
              <span id={`${id}-u`} className="mt-1.5 block text-xs text-ink-subtle">
                {ti('s6.psrp.usernameHint')}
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
            invalid={has('secret')}
            testId="psrp-password"
          />
        </>
      )}
      <KerberosFqdnHint testId="psrp-krb-fqdn" />
      <KeytabField value={value} onChange={onChange} existing={existing} prefix="psrp" />
      {has('secret') && (
        <p className="m-0 sm:col-span-2">
          <Err code="secret" kind="psrp" />
        </p>
      )}
      <label className="block min-w-0">
        <span className={label}>{ti('s3.cred.realm')}</span>
        <Input
          value={value.realm}
          onChange={(e) => set('realm', e.target.value)}
          maxLength={255}
          dir="ltr"
          placeholder="EXAMPLE.TEST"
          data-testid="psrp-realm"
        />
        <span className="mt-1.5 block text-xs text-ink-subtle">{ti('s3.cred.realmHint')}</span>
      </label>
      <label className="block min-w-0">
        <span className={label}>{ti('s3.cred.kdc')}</span>
        <Textarea
          rows={2}
          value={value.kdc}
          onChange={(e) => set('kdc', e.target.value)}
          dir="ltr"
          spellCheck={false}
          className="font-mono text-[12.5px]"
          placeholder="dc01.example.test"
          aria-invalid={has('kdc')}
          data-testid="psrp-kdc"
        />
        {has('kdc') ? (
          <Err code="kdc" kind="psrp" />
        ) : (
          <span className="mt-1.5 block text-xs text-ink-subtle">
            {ti('s3.cred.kdcHint', { max: WINRM_KDC_MAX })} {ti('s3.cred.kdcSso')}
          </span>
        )}
        {(kdcRequired || existing?.warnings?.includes('kdc_required_with_sso')) &&
          kdcList(value.kdc).length === 0 && (
            <span
              className="mt-1 block text-xs text-status-warning"
              data-testid="psrp-kdc-required"
            >
              {ti('s3.reason.kdc_required_with_sso')}
            </span>
          )}
      </label>
      <div className="grid gap-1.5 sm:col-span-2">
        <ModeRadios
          label={ti('s3.cred.transport')}
          value={value.transport}
          onChange={(v) => set('transport', v as PsrpForm['transport'])}
          options={[
            { value: 'https', label: ti('s3.cred.https', { port: PSRP_PORT.https }) },
            { value: 'http', label: ti('s3.cred.http', { port: PSRP_PORT.http }) },
          ]}
          testId="psrp-transport"
        />
        {has('httpsRequired') ? (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="psrp-err-httpsRequired">
              {ti('s6.psrp.err.httpsRequired')}{' '}
              <ProtectionLink>{ti('s3.cred.protectionLink')}</ProtectionLink>
            </span>
          </Notice>
        ) : value.transport === 'http' ? (
          <span className="text-xs text-ink-subtle" data-testid="psrp-http-note">
            {ti('s6.psrp.httpNote')}
          </span>
        ) : (
          httpsOnly && (
            <span className="text-xs text-ink-subtle" data-testid="psrp-https-only">
              {ti('s6.psrp.httpsOnly')}{' '}
              <ProtectionLink>{ti('s3.cred.protectionLink')}</ProtectionLink>
            </span>
          )
        )}
      </div>
      <Port
        value={value.port}
        onChange={(v) => set('port', v)}
        def={PSRP_PORT[value.transport]}
        invalid={has('port')}
        testId="psrp-port"
      />
      <span className="hidden sm:block" />
      {value.transport === 'https' && (
        <>
          <TlsFields
            value={value}
            onChange={(p) => onChange({ ...value, ...p })}
            pinErr={pinErr}
            caErr={has('caFormat')}
            testIdPrefix="psrp"
          />
          <p className="m-0 text-xs text-ink-subtle sm:col-span-2">{ti('s6.psrp.pinShared')}</p>
        </>
      )}
    </div>
  );
}
