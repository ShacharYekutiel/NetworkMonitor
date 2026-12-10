// [infra-S3] S3-F1: the manual fields of a `winrm` credential (profile form, group / device section;
// architecture § IT.8.3): the sign-in method with its own fields — Kerberos (password or keytab,
// realm, KDCs, SPN host), NTLM / Basic (user name and password), certificate (client certificate
// and key) — the transport and the certificate checks. Secrets are write-only. NTLM and HTTP follow
// their protections (shown, never silently dropped); `service_identity` is always listed and can be
// chosen only when the server's capability says it is available (`GET /api/infra/kinds`
// `capabilities.winrm_service_identity`, 7bfa1ce) — else disabled with the reason; a credential that
// already uses it stays editable so it can be switched to another method.
import { useId, useRef, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { endpoints, qk } from '../../../api/endpoints';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import {
  infraKindsApi,
  qkInfraKinds,
  WINRM_AUTHS,
  WINRM_KDC_MAX,
  WINRM_PORT,
  WINRM_KRB_REASONS,
  WINRM_SI_REASONS,
  type WinrmAuth,
  type WinrmCredentials,
  type WinrmServiceIdentity,
} from '../../../api/infraServers';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { KerberosFqdnHint } from './KerberosHint';
import { Checkbox, cx, Input, Notice, Select, Textarea } from '../../ui';
import { ModeRadios } from '../../CredentialModePicker';
import { INFRA_PROTECTIONS_ANCHOR } from '../settings/InfraProtections';
import { Secret, TlsFields } from './HttpApiFields';
import {
  kdcList,
  keytabBase64,
  serviceIdentitySelectable,
  winrmFormErrors,
  winrmProtectionsOf,
  type WinrmForm,
  type WinrmFormError,
  type WinrmProtections,
} from './winrmForm';
import { withoutLoginErrors, type AccountLogin } from './accountLogin';

const label = 'mb-1.5 block text-[13.5px] text-ink-muted';

/**
 * The protections the form follows (`infra_winrm_https_only`, `infra_ntlm_allowed`), from the admin
 * settings (only admins see these forms); protective defaults until they are read.
 */
export function useWinrmProtections(enabled: boolean): WinrmProtections {
  const q = useQuery({
    queryKey: qk.settings,
    queryFn: endpoints.settings,
    enabled,
    staleTime: 30_000,
  });
  // the capability is asked only while `infra_servers` is ON (OFF: no request)
  const srv = useInfraFeature('infra_servers').on;
  const kinds = useQuery({
    queryKey: qkInfraKinds,
    queryFn: infraKindsApi.kinds,
    enabled: enabled && srv,
    staleTime: 60_000,
  });
  const si = kinds.data?.capabilities?.winrm_service_identity ?? null;
  const krb = kinds.data?.capabilities?.winrm_kerberos ?? null;
  return { ...winrmProtectionsOf(q.data), serviceIdentity: si, kerberos: krb };
}

/** Every sign-in method is listed; `service_identity` may be disabled (serviceIdentitySelectable). */
export function winrmAuthOptions(): WinrmAuth[] {
  return [...WINRM_AUTHS];
}

/** Why `service_identity` cannot be used here, in the viewer's language (one text per reason). */
export function serviceIdentityReasonText(
  ti: ReturnType<typeof useInfraT>,
  si: WinrmServiceIdentity | null | undefined,
): string {
  const r = si?.reason;
  return r && (WINRM_SI_REASONS as readonly string[]).includes(r)
    ? ti(`s3.si.reason.${r}`)
    : ti('s3.si.reason.unknown');
}

function Err({ id, code }: { id: string; code: WinrmFormError }) {
  const ti = useInfraT();
  return (
    <span id={id} className="mt-1 block text-xs text-status-down" data-testid={`winrm-err-${code}`}>
      {ti(`s3.cred.err.${code}`)}
    </span>
  );
}

/** "Settings › Protections" link (admins only see this form). */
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

/** A write-only multi-line secret (the client key): never pre-filled; clear sends "". */
function SecretPem({
  value,
  isSet,
  clear,
  onValue,
  onClear,
  invalid,
}: {
  value: string;
  isSet: boolean;
  clear: boolean;
  onValue: (v: string) => void;
  onClear: (v: boolean) => void;
  invalid: boolean;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  const id = useId();
  return (
    <div className="min-w-0 sm:col-span-2">
      <label className="block min-w-0">
        <span className={label}>
          {ti('s3.cred.clientKey')}
          <span className="ms-0.5 text-status-down">*</span>
        </span>
        <Textarea
          rows={3}
          value={value}
          disabled={clear}
          onChange={(e) => onValue(e.target.value)}
          dir="ltr"
          spellCheck={false}
          autoComplete="off"
          className="font-mono text-[12px]"
          placeholder={isSet ? ti('f0.cred.savedHidden') : '-----BEGIN PRIVATE KEY-----'}
          aria-invalid={invalid}
          aria-describedby={`${id}-h`}
          maxLength={65536}
          data-testid="winrm-client-key"
        />
        <span
          id={`${id}-h`}
          className={cx('mt-1.5 block text-xs', invalid ? 'text-status-down' : 'text-ink-subtle')}
        >
          {invalid
            ? ti('s3.cred.err.clientKey')
            : isSet
              ? t('secret.keepHint')
              : ti('s3.cred.clientKeyHint')}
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

/** The keytab part of a form (winrm, [infra-S6] psrp). */
export type KeytabState = {
  keytab: string;
  keytabName: string;
  keytabTooBig: boolean;
  keytabClear: boolean;
};

/** The keytab: uploaded as a file (base64, ≤ 64 KiB), never shown; the stored principals by name. */
export function KeytabField<T extends KeytabState>({
  value,
  onChange,
  existing,
  prefix = 'winrm',
}: {
  value: T;
  onChange: (f: T) => void;
  existing: { keytab_set: boolean; keytab_principals?: string[] } | null | undefined;
  /** test id prefix */
  prefix?: string;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  const input = useRef<HTMLInputElement>(null);
  const stored = !!existing?.keytab_set;
  const principals = existing?.keytab_principals ?? [];
  const pick = async (file: File | undefined) => {
    if (!file) return;
    const b64 = await keytabBase64(file);
    onChange(
      b64 === null
        ? { ...value, keytab: '', keytabName: file.name, keytabTooBig: true, keytabClear: false }
        : { ...value, keytab: b64, keytabName: file.name, keytabTooBig: false, keytabClear: false },
    );
    if (input.current) input.current.value = '';
  };
  return (
    <div className="grid min-w-0 gap-1.5 sm:col-span-2" data-testid={`${prefix}-keytab`}>
      <span className={label}>{ti('s3.cred.keytab')}</span>
      <input
        ref={input}
        type="file"
        aria-label={ti('s3.cred.keytab')}
        disabled={value.keytabClear}
        onChange={(e) => void pick(e.target.files?.[0])}
        className="block w-full min-w-0 text-[13px]"
        data-testid={`${prefix}-keytab-file`}
      />
      <span className="text-xs text-ink-subtle" data-testid={`${prefix}-keytab-state`}>
        {value.keytab
          ? ti('s3.cred.keytabNew', { name: value.keytabName })
          : stored && !value.keytabClear
            ? ti('s3.cred.keytabStored')
            : ti('s3.cred.keytabHint')}
      </span>
      {stored && principals.length > 0 && !value.keytab && !value.keytabClear && (
        <span className="text-xs text-ink-muted" data-testid={`${prefix}-keytab-principals`}>
          {ti('s3.cred.keytabPrincipals')}{' '}
          <bdi dir="ltr" className="font-mono">
            {principals.join(', ')}
          </bdi>
        </span>
      )}
      {value.keytabTooBig && (
        <span className="text-xs text-status-down" data-testid={`${prefix}-err-keytabSize`}>
          {ti('s3.cred.err.keytabSize')}
        </span>
      )}
      {(stored || value.keytab) && (
        <span>
          <Checkbox
            label={t('secret.clear')}
            checked={value.keytabClear}
            onChange={(v) =>
              onChange({
                ...value,
                keytabClear: v,
                keytab: '',
                keytabName: '',
                keytabTooBig: false,
              })
            }
          />
        </span>
      )}
    </div>
  );
}

export function WinrmFields({
  value,
  onChange,
  existing,
  protections,
  kdcRequired,
  account,
}: {
  value: WinrmForm;
  onChange: (f: WinrmForm) => void;
  /** the stored object the request merges over (null = a new object) */
  existing: WinrmCredentials | null | undefined;
  protections: WinrmProtections;
  /** b7346f3: a connection test answered `kdc_required_with_sso` */
  kdcRequired?: boolean;
  /** [idea-S9] the shared-account choice (profile form only) */
  account?: AccountLogin;
}) {
  const ti = useInfraT();
  const id = useId();
  const set = <K extends keyof WinrmForm>(k: K, v: WinrmForm[K]) => onChange({ ...value, [k]: v });
  const errs = withoutLoginErrors(winrmFormErrors(value, existing, protections), !!account?.on);
  const has = (k: WinrmFormError) => errs.includes(k);
  const a = value.auth;
  const usesUser = a === 'kerberos' || a === 'ntlm' || a === 'basic';
  const pinErr = has('pinRequired') ? 'pinRequired' : has('pinFormat') ? 'pinFormat' : null;
  const si = protections.serviceIdentity;
  const siAvailable = si?.available === true;
  const siSelectable = serviceIdentitySelectable(protections, a, existing);
  const siReason = serviceIdentityReasonText(ti, si);
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2" data-testid="winrm-fields" data-auth={a}>
      <p className="m-0 text-xs text-ink-muted sm:col-span-2">{ti('s3.cred.intro')}</p>
      {existing?.credentials_unreadable && (
        <p className="m-0 text-xs text-status-down sm:col-span-2">{ti('f0.cred.unreadable')}</p>
      )}

      <label className="block min-w-0 sm:col-span-2 sm:max-w-sm">
        <span className={label}>{ti('s3.cred.auth')}</span>
        <Select
          value={a}
          onChange={(e) => set('auth', e.target.value as WinrmAuth)}
          data-testid="winrm-auth"
        >
          {winrmAuthOptions().map((x) => (
            <option
              key={x}
              value={x}
              disabled={x === 'service_identity' && !siSelectable}
              data-testid={`winrm-auth-${x}`}
            >
              {x === 'ntlm' && !protections.ntlmAllowed
                ? ti('s3.cred.authOff', { name: ti(`s3.auth.${x}`) })
                : x === 'service_identity' && !siAvailable
                  ? ti('s3.si.authOff', { name: ti(`s3.auth.${x}`) })
                  : ti(`s3.auth.${x}`)}
            </option>
          ))}
        </Select>
        <span className="mt-1.5 block text-xs text-ink-subtle" data-testid="winrm-auth-hint">
          {ti(`s3.authHint.${a}`)}
        </span>
        {!siAvailable && a !== 'service_identity' && (
          <span className="mt-1 block text-xs text-ink-subtle" data-testid="winrm-si-reason">
            {ti('s3.si.unavailable', { reason: siReason })}
          </span>
        )}
      </label>
      {a === 'kerberos' && protections.kerberos?.available === false && (
        <Notice tone="warning" className="text-[13px] sm:col-span-2">
          <span
            data-testid="winrm-kerberos-unavailable"
            data-reason={protections.kerberos.reason ?? ''}
          >
            {ti('s3.krb.unavailable', {
              reason:
                protections.kerberos.reason &&
                (WINRM_KRB_REASONS as readonly string[]).includes(protections.kerberos.reason)
                  ? ti(`s3.krb.reason.${protections.kerberos.reason}`)
                  : ti('s3.krb.reason.unknown'),
            })}
          </span>
        </Notice>
      )}
      {has('ntlmNotAllowed') && (
        <Notice tone="warning" className="text-[13px] sm:col-span-2">
          <span data-testid="winrm-err-ntlmNotAllowed">
            {ti('s3.cred.err.ntlmNotAllowed')}{' '}
            <ProtectionLink>{ti('s3.cred.protectionLink')}</ProtectionLink>
          </span>
        </Notice>
      )}

      {usesUser && account?.picker}
      {usesUser && !account?.on && (
        <label className="block min-w-0">
          <span className={label}>
            {ti('s3.cred.username')}
            <span className="ms-0.5 text-status-down">*</span>
          </span>
          <Input
            value={value.username}
            onChange={(e) => set('username', e.target.value)}
            maxLength={256}
            dir="ltr"
            autoComplete="off"
            placeholder={a === 'kerberos' ? 'netmon@EXAMPLE.TEST' : 'EXAMPLE\\netmon'}
            aria-invalid={has('username')}
            aria-describedby={has('username') ? `${id}-user` : `${id}-userHint`}
            data-testid="winrm-username"
          />
          {has('username') ? (
            <Err id={`${id}-user`} code="username" />
          ) : (
            <span id={`${id}-userHint`} className="mt-1.5 block text-xs text-ink-subtle">
              {ti('s3.cred.usernameHint')}
            </span>
          )}
        </label>
      )}
      {usesUser && !account?.on && (
        <Secret
          label={ti('f0.cred.password')}
          value={value.password}
          isSet={!!existing?.password_set}
          clear={value.passwordClear}
          onValue={(v) => set('password', v)}
          onClear={(v) => onChange({ ...value, passwordClear: v, password: '' })}
          invalid={has('password') || has('kerberosSecret')}
          testId="winrm-password"
        />
      )}
      {a === 'kerberos' && (
        <>
          <KerberosFqdnHint testId="winrm-krb-fqdn" />
          <KeytabField value={value} onChange={onChange} existing={existing} />
          {has('kerberosSecret') && (
            <p
              className="m-0 text-xs text-status-down sm:col-span-2"
              data-testid="winrm-err-kerberosSecret"
            >
              {ti('s3.cred.err.kerberosSecret')}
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
              data-testid="winrm-realm"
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
              placeholder="srv01.example.test"
              data-testid="winrm-spn-host"
            />
            <span className="mt-1.5 block text-xs text-ink-subtle">{ti('s3.cred.spnHint')}</span>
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
              data-testid="winrm-kdc"
            />
            {has('kdc') ? (
              <Err id={`${id}-kdc`} code="kdc" />
            ) : (
              <span className="mt-1.5 block text-xs text-ink-subtle">
                {ti('s3.cred.kdcHint', { max: WINRM_KDC_MAX })} {ti('s3.cred.kdcSso')}
              </span>
            )}
            {(kdcRequired || existing?.warnings?.includes('kdc_required_with_sso')) &&
              kdcList(value.kdc).length === 0 && (
                <span
                  className="mt-1 block text-xs text-status-warning"
                  data-testid="winrm-kdc-required"
                >
                  {ti('s3.reason.kdc_required_with_sso')}
                </span>
              )}
          </label>
        </>
      )}
      {a === 'certificate' && (
        <>
          <label className="block min-w-0 sm:col-span-2">
            <span className={label}>
              {ti('s3.cred.clientCert')}
              <span className="ms-0.5 text-status-down">*</span>
            </span>
            <Textarea
              rows={3}
              value={value.client_cert_pem}
              onChange={(e) => set('client_cert_pem', e.target.value)}
              dir="ltr"
              spellCheck={false}
              className="font-mono text-[12px]"
              placeholder="-----BEGIN CERTIFICATE-----"
              aria-invalid={has('clientCert')}
              maxLength={65536}
              data-testid="winrm-client-cert"
            />
            {has('clientCert') && <Err id={`${id}-cert`} code="clientCert" />}
          </label>
          <SecretPem
            value={value.client_key_pem}
            isSet={!!existing?.client_key_set}
            clear={value.clientKeyClear}
            onValue={(v) => set('client_key_pem', v)}
            onClear={(v) => onChange({ ...value, clientKeyClear: v, client_key_pem: '' })}
            invalid={has('clientKey')}
          />
        </>
      )}
      {a === 'service_identity' && (
        <p
          className="m-0 text-xs text-ink-muted sm:col-span-2"
          data-testid="winrm-service-identity"
        >
          {ti('s3.cred.serviceIdentity')}
          {siAvailable && si?.identity && (
            <>
              {' '}
              <span data-testid="winrm-si-identity">
                {ti('s3.si.identity')} <bdi dir="ltr">{si.identity}</bdi>
              </span>
            </>
          )}
        </p>
      )}
      {a === 'service_identity' && has('serviceIdentityUnavailable') && (
        <Notice tone="warning" className="text-[13px] sm:col-span-2">
          <span data-testid="winrm-err-serviceIdentityUnavailable">
            {ti('s3.si.unavailable', { reason: siReason })} {ti('s3.si.switch')}
          </span>
        </Notice>
      )}

      <div className="grid gap-1.5 sm:col-span-2">
        <ModeRadios
          label={ti('s3.cred.transport')}
          value={value.transport}
          onChange={(v) => onChange({ ...value, transport: v as WinrmForm['transport'] })}
          options={[
            { value: 'https', label: ti('s3.cred.https', { port: WINRM_PORT.https }) },
            { value: 'http', label: ti('s3.cred.http', { port: WINRM_PORT.http }) },
          ]}
          testId="winrm-transport"
        />
        {protections.httpsOnly && value.transport === 'https' && (
          <span className="text-xs text-ink-subtle" data-testid="winrm-https-only">
            {ti('s3.cred.httpsOnly')}{' '}
            <ProtectionLink>{ti('s3.cred.protectionLink')}</ProtectionLink>
          </span>
        )}
        {has('httpNotAllowed') && (
          <span className="text-xs text-status-down" data-testid="winrm-err-httpNotAllowed">
            {ti('s3.cred.err.httpNotAllowed')}{' '}
            <ProtectionLink>{ti('s3.cred.protectionLink')}</ProtectionLink>
          </span>
        )}
        {has('basicNeedsHttps') && <Err id={`${id}-bnh`} code="basicNeedsHttps" />}
        {value.transport === 'http' && !has('httpNotAllowed') && !has('basicNeedsHttps') && (
          <span className="text-xs text-ink-subtle">{ti('s3.cred.httpNote')}</span>
        )}
      </div>
      <label className="block min-w-0 sm:col-span-2 sm:max-w-[12rem]">
        <span className={label}>{ti('s3.cred.port')}</span>
        <Input
          value={value.port}
          onChange={(e) => set('port', e.target.value)}
          inputMode="numeric"
          dir="ltr"
          placeholder={String(WINRM_PORT[value.transport])}
          maxLength={5}
          aria-invalid={has('port')}
          data-testid="winrm-port"
        />
        <span
          className={cx(
            'mt-1.5 block text-xs',
            has('port') ? 'text-status-down' : 'text-ink-subtle',
          )}
        >
          {has('port')
            ? ti('s3.cred.err.port')
            : ti('s3.cred.portHint', { port: WINRM_PORT[value.transport] })}
        </span>
      </label>
      {value.transport === 'https' && (
        <TlsFields
          value={value}
          onChange={(p) => onChange({ ...value, ...p })}
          pinErr={pinErr}
          caErr={has('caFormat')}
          testIdPrefix="winrm"
        />
      )}
    </div>
  );
}
