// [infra-S5] S5-F1: the manual fields of a `db` credential (profile form, group / device section;
// architecture § IT.10.4): the sign-in method with its own fields — a SQL Server login, Kerberos
// (user name and password, realm, KDCs, SPN host; the S3 KDC-with-SSO warning), NTLM (only while
// the protection allows it), the service identity (only when the server's
// `capabilities.db_service_identity` says so) — then the instance / port / SQL Server Browser, the
// encryption (always "Mandatory": there is no "off", and "Strict (TDS 8)" is not supported by
// NetworkMonitor yet) and the certificate checks. The password is write-only.
import { useId, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { endpoints, qk } from '../../../api/endpoints';
import { infraKindsApi, qkInfraKinds, WINRM_KDC_MAX } from '../../../api/infraServers';
import { DB_AUTHS, DB_PORT, type DbAuth, type DbCredentials } from '../../../api/infraSql';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { KerberosFqdnHint } from './KerberosHint';
import { Checkbox, cx, Input, Notice, Select, Textarea } from '../../ui';
import { INFRA_PROTECTIONS_ANCHOR } from '../settings/InfraProtections';
import { Secret, TlsFields } from './HttpApiFields';
import {
  browserIgnored,
  dbFormErrors,
  dbProtectionsOf,
  dbUsesLogin,
  type DbForm,
  type DbFormError,
  type DbProtections,
} from './dbForm';
import { kdcList } from './winrmForm';
import { withoutLoginErrors, type AccountLogin } from './accountLogin';

const label = 'mb-1.5 block text-[13.5px] text-ink-muted';

/**
 * `infra_ntlm_allowed` from the admin settings (protective default until read) and the
 * `db_service_identity` capability, asked only while `infra_applications` is ON.
 */
export function useDbProtections(enabled: boolean): DbProtections {
  const on = useInfraFeature('infra_applications').on;
  const q = useQuery({
    queryKey: qk.settings,
    queryFn: endpoints.settings,
    enabled: enabled && on,
    staleTime: 30_000,
  });
  const kinds = useQuery({
    queryKey: qkInfraKinds,
    queryFn: infraKindsApi.kinds,
    enabled: enabled && on,
    staleTime: 60_000,
  });
  return {
    ...dbProtectionsOf(q.data),
    serviceIdentity: kinds.data?.capabilities?.db_service_identity ?? null,
  };
}

/** Why the service identity cannot be used: the S3 text of a known reason, else the general one. */
function siReasonText(ti: ReturnType<typeof useInfraT>, reason: string | null | undefined) {
  const known = [
    'not_windows',
    'container',
    'sspi_missing',
    'builtin_account',
    'not_domain_account',
  ];
  return reason && known.includes(reason) ? ti(`s3.si.reason.${reason}`) : ti('s5.cred.siNone');
}

function Err({ id, code }: { id?: string; code: DbFormError }) {
  const ti = useInfraT();
  return (
    <span id={id} className="mt-1 block text-xs text-status-down" data-testid={`db-err-${code}`}>
      {ti(`s5.cred.err.${code}`)}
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

export function DbFields({
  value,
  onChange,
  existing,
  protections,
  kdcRequired,
  account,
}: {
  value: DbForm;
  onChange: (f: DbForm) => void;
  /** the stored object the request merges over (null = a new object) */
  existing: DbCredentials | null | undefined;
  protections: DbProtections;
  /** a connection test answered `kdc_required_with_sso` */
  kdcRequired?: boolean;
  /** [idea-S9] the shared-account choice (profile form only) */
  account?: AccountLogin;
}) {
  const ti = useInfraT();
  const id = useId();
  const set = <K extends keyof DbForm>(k: K, v: DbForm[K]) => onChange({ ...value, [k]: v });
  const errs = withoutLoginErrors(dbFormErrors(value, existing, protections), !!account?.on);
  const has = (k: DbFormError) => errs.includes(k);
  const a = value.auth;
  const si = protections.serviceIdentity;
  const siAvailable = si?.available === true;
  // a stored choice stays visible so it can be switched to another method
  const siSelectable =
    siAvailable || a === 'service_identity' || existing?.auth === 'service_identity';
  const siReason = siReasonText(ti, si?.reason);
  const pinErr = has('pinRequired') ? 'pinRequired' : has('pinFormat') ? 'pinFormat' : null;
  const kdcWarn =
    a === 'kerberos' &&
    (kdcRequired || !!existing?.warnings?.includes('kdc_required_with_sso')) &&
    kdcList(value.kdc).length === 0;
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="db-fields" data-auth={a}>
      <p className="m-0 text-xs text-ink-muted sm:col-span-2">{ti('s5.cred.intro')}</p>
      {existing?.credentials_unreadable && (
        <p className="m-0 text-xs text-status-down sm:col-span-2">{ti('f0.cred.unreadable')}</p>
      )}

      <label className="block min-w-0 sm:col-span-2 sm:max-w-sm">
        <span className={label}>{ti('s5.cred.auth')}</span>
        <Select
          value={a}
          onChange={(e) => set('auth', e.target.value as DbAuth)}
          data-testid="db-auth"
        >
          {DB_AUTHS.map((x) => (
            <option
              key={x}
              value={x}
              disabled={x === 'service_identity' && !siSelectable}
              data-testid={`db-auth-${x}`}
            >
              {x === 'ntlm' && !protections.ntlmAllowed
                ? ti('s3.cred.authOff', { name: ti(`s5.auth.${x}`) })
                : x === 'service_identity' && !siAvailable
                  ? ti('s3.si.authOff', { name: ti(`s5.auth.${x}`) })
                  : ti(`s5.auth.${x}`)}
            </option>
          ))}
        </Select>
        <span className="mt-1.5 block text-xs text-ink-subtle" data-testid="db-auth-hint">
          {ti(`s5.authHint.${a}`)}
        </span>
        {!siAvailable && a !== 'service_identity' && (
          <span className="mt-1 block text-xs text-ink-subtle" data-testid="db-si-reason">
            {ti('s3.si.unavailable', { reason: siReason })}
          </span>
        )}
      </label>
      {has('ntlmNotAllowed') && (
        <Notice tone="warning" className="text-[13px] sm:col-span-2">
          <span data-testid="db-err-ntlmNotAllowed">
            {ti('s5.cred.err.ntlmNotAllowed')}{' '}
            <ProtectionLink>{ti('s3.cred.protectionLink')}</ProtectionLink>
          </span>
        </Notice>
      )}
      {a === 'service_identity' && (
        <p className="m-0 text-xs text-ink-muted sm:col-span-2" data-testid="db-service-identity">
          {ti('s5.cred.serviceIdentity')}
        </p>
      )}
      {has('serviceIdentityUnavailable') && (
        <Notice tone="warning" className="text-[13px] sm:col-span-2">
          <span data-testid="db-err-serviceIdentityUnavailable">
            {ti('s3.si.unavailable', { reason: siReason })} {ti('s3.si.switch')}
          </span>
        </Notice>
      )}

      {dbUsesLogin(a) && account?.picker}
      {dbUsesLogin(a) && !account?.on && (
        <>
          <label className="block min-w-0">
            <span className={label}>
              {ti('s5.cred.username')}
              <span className="ms-0.5 text-status-down">*</span>
            </span>
            <Input
              value={value.username}
              onChange={(e) => set('username', e.target.value)}
              maxLength={256}
              dir="ltr"
              autoComplete="off"
              placeholder={
                a === 'sql'
                  ? 'netmon_reader'
                  : a === 'kerberos'
                    ? 'netmon@EXAMPLE.TEST'
                    : 'EXAMPLE\\netmon'
              }
              aria-invalid={has('username')}
              aria-describedby={has('username') ? `${id}-user` : `${id}-userHint`}
              data-testid="db-username"
            />
            {has('username') ? (
              <Err id={`${id}-user`} code="username" />
            ) : (
              <span id={`${id}-userHint`} className="mt-1.5 block text-xs text-ink-subtle">
                {ti(a === 'sql' ? 's5.cred.loginHint' : 's3.cred.usernameHint')}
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
            invalid={has('password')}
            testId="db-password"
          />
        </>
      )}
      {a === 'kerberos' && (
        <>
          <KerberosFqdnHint testId="db-krb-fqdn" />
          <label className="block min-w-0">
            <span className={label}>{ti('s3.cred.realm')}</span>
            <Input
              value={value.realm}
              onChange={(e) => set('realm', e.target.value)}
              maxLength={255}
              dir="ltr"
              placeholder="EXAMPLE.TEST"
              data-testid="db-realm"
            />
            <span className="mt-1.5 block text-xs text-ink-subtle">{ti('s3.cred.realmHint')}</span>
          </label>
          <label className="block min-w-0">
            <span className={label}>{ti('s3.cred.spnHost')}</span>
            <Input
              value={value.spn_host}
              onChange={(e) => set('spn_host', e.target.value)}
              maxLength={255}
              dir="ltr"
              placeholder="sql01.example.test"
              data-testid="db-spn-host"
            />
            <span className="mt-1.5 block text-xs text-ink-subtle">{ti('s5.cred.spnHint')}</span>
          </label>
          <label className="block min-w-0 sm:col-span-2">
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
              data-testid="db-kdc"
            />
            {has('kdc') ? (
              <Err code="kdc" />
            ) : (
              <span className="mt-1.5 block text-xs text-ink-subtle">
                {ti('s3.cred.kdcHint', { max: WINRM_KDC_MAX })} {ti('s3.cred.kdcSso')}
              </span>
            )}
            {kdcWarn && (
              <span
                className="mt-1 block text-xs text-status-warning"
                data-testid="db-kdc-required"
              >
                {ti('s3.reason.kdc_required_with_sso')}
              </span>
            )}
          </label>
        </>
      )}

      <label className="block min-w-0">
        <span className={label}>{ti('s5.cred.instance')}</span>
        <Input
          value={value.instance}
          onChange={(e) => set('instance', e.target.value)}
          maxLength={128}
          dir="ltr"
          autoComplete="off"
          placeholder="SQLEXPRESS"
          aria-invalid={has('instance')}
          data-testid="db-instance"
        />
        {has('instance') ? (
          <Err code="instance" />
        ) : (
          <span className="mt-1.5 block text-xs text-ink-subtle">{ti('s5.cred.instanceHint')}</span>
        )}
      </label>
      <label className="block min-w-0 sm:max-w-[12rem]">
        <span className={label}>{ti('s3.cred.port')}</span>
        <Input
          value={value.port}
          onChange={(e) => set('port', e.target.value)}
          inputMode="numeric"
          dir="ltr"
          placeholder={String(DB_PORT)}
          maxLength={5}
          aria-invalid={has('port')}
          data-testid="db-port"
        />
        <span
          className={cx(
            'mt-1.5 block text-xs',
            has('port') ? 'text-status-down' : 'text-ink-subtle',
          )}
        >
          {has('port') ? ti('s5.cred.err.port') : ti('s5.cred.portHint', { port: DB_PORT })}
        </span>
      </label>
      <div className="grid gap-1.5 sm:col-span-2">
        <Checkbox
          label={ti('s5.cred.browser')}
          checked={value.use_browser}
          onChange={(v) => set('use_browser', v)}
        />
        <span className="text-xs text-ink-subtle">{ti('s5.cred.browserHint')}</span>
        {(browserIgnored(value) ||
          (existing?.warnings?.includes('browser_ignored') &&
            value.use_browser &&
            !!value.port)) && (
          <span className="text-xs text-status-warning" data-testid="db-browser-ignored">
            {ti('s5.cred.browserIgnored')}
          </span>
        )}
      </div>

      <fieldset
        className="m-0 grid min-w-0 gap-1.5 border-0 p-0 sm:col-span-2"
        data-testid="db-encrypt"
      >
        <legend className={label}>{ti('s5.cred.encrypt')}</legend>
        <label className="flex items-center gap-2 text-[13.5px]">
          <input
            type="radio"
            name={`${id}-enc`}
            checked
            readOnly
            data-testid="db-encrypt-mandatory"
          />
          {ti('s5.cred.encryptMandatory')}
        </label>
        <label className="flex items-center gap-2 text-[13.5px] text-ink-subtle">
          <input
            type="radio"
            name={`${id}-enc`}
            disabled
            checked={false}
            readOnly
            data-testid="db-encrypt-strict"
          />
          {ti('s5.cred.encryptStrict')}
        </label>
        <span className="text-xs text-ink-subtle">{ti('s5.cred.encryptHint')}</span>
      </fieldset>
      <TlsFields
        value={value}
        onChange={(p) => onChange({ ...value, ...p })}
        pinErr={pinErr}
        caErr={has('caFormat')}
        testIdPrefix="db"
      />
    </div>
  );
}
