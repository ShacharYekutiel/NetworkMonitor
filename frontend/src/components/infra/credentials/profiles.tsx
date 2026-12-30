// [infra-F0] F0-F3: the `http_api` profile kind in Settings › Connection profiles. The kind is offered
// only while an infra area is ON (OFF = exactly today); profiles of the kind that exist are always
// listed and editable (never hidden).
import { useEffect, useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../../api/client';
import { qkp } from '../../../api/profiles';
import type { HttpApiCredentials, HttpApiCredentialsInput, ProfileKind } from '../../../api/infra';
import type { ConnectionProfile, CredentialKind, Page } from '../../../api/types';
import { CREDENTIAL_KINDS } from '../../../api/types';
import { useAuth } from '../../../hooks/auth';
import { useInfraAreasOn, useInfraFeature } from '../../../hooks/infraFeatures';
import type { VsphereCredentials, VsphereCredentialsInput } from '../../../api/infraVsphere';
import { useInfraT } from '../../../i18n/infra';
import { VsphereFields } from './VsphereFields';
import { VsphereTestDialog } from './VsphereTestDialog';
import {
  storedPasswordUnused,
  vsphereFormErrors,
  vsphereFormFrom,
  vsphereFormToInput,
  type VsphereForm,
} from './vsphereForm';
import type { StorageCredentials, StorageCredentialsInput } from '../../../api/infraStorage';
import { StorageFields } from './StorageFields';
import { StorageTestDialog } from './StorageTestDialog';
import {
  storageFormErrors,
  storageFormFrom,
  storageFormToInput,
  storedPasswordUnused as storageStoredPasswordUnused,
  type StorageForm,
} from './storageForm';
import type { WinrmCredentials, WinrmCredentialsInput } from '../../../api/infraServers';
import { useWinrmProtections, WinrmFields } from './WinrmFields';
import { WinrmTestDialog } from './WinrmTestDialog';
import {
  storedSecretsUnused as winrmStoredSecretsUnused,
  winrmFormErrors,
  winrmFormFrom,
  winrmFormToInput,
  type WinrmForm,
} from './winrmForm';
import type { DbCredentials, DbCredentialsInput } from '../../../api/infraSql';
import { DbFields, useDbProtections } from './DbFields';
import { DbTestDialog } from './DbTestDialog';
import {
  dbFormErrors,
  dbFormFrom,
  dbFormToInput,
  dbStoredSecretsUnused,
  type DbForm,
} from './dbForm';
import type {
  LdapCredentials,
  LdapCredentialsInput,
  PsrpCredentials,
  PsrpCredentialsInput,
} from '../../../api/infraExchange';
import { LdapFields, PsrpFields, usePsrpHttpsOnly } from './ExchangeFields';
import { ExchangeTestDialog } from './ExchangeTestDialog';
import {
  ldapFormErrors,
  ldapFormFrom,
  ldapFormToInput,
  ldapStoredSecretsUnused,
  psrpFormErrors,
  psrpFormFrom,
  psrpFormToInput,
  psrpStoredSecretsUnused,
  type LdapForm,
  type PsrpForm,
} from './ldapForm';
import type { IpmiCredentials, IpmiCredentialsInput } from '../../../api/infraIpmi';
import { IpmiFields } from './IpmiFields';
import { IpmiTestDialog } from './IpmiTestDialog';
import {
  ipmiFormErrors,
  ipmiFormFrom,
  ipmiFormToInput,
  ipmiStoredPasswordUnused,
  type IpmiForm,
} from './ipmiForm';
import { HttpApiFields } from './HttpApiFields';
import { HttpApiTestDialog } from './HttpApiTestDialog';
import { httpFormErrors, httpFormFrom, httpFormToInput, type HttpApiForm } from './httpApiForm';
import {
  useAccountLogin,
  withAccount,
  withoutLoginErrors,
  type AccountLogin,
} from './accountLogin';

/** A profile as the forms read it ([idea-S9] `account_id` when it uses a shared account). */
type ProfileLike = { id: number; kind: string; credentials: unknown; account_id?: number };

export type HttpApiProfile = Omit<ConnectionProfile, 'kind' | 'credentials'> & {
  kind: 'http_api';
  credentials: HttpApiCredentials;
};

export function isHttpApiProfile(p: { kind: string } | null | undefined): boolean {
  return p?.kind === 'http_api';
}

/** Admin-only list of the `http_api` profiles (same cache prefix as the Settings tab). */
export function useHttpApiProfiles(enabled: boolean) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: qkp.list({ kind: 'http_api' as CredentialKind }),
    queryFn: () =>
      api.get<Page<HttpApiProfile>>('/connection-profiles', { kind: 'http_api', page_size: 1000 }),
    enabled: enabled && isAdmin,
    staleTime: 30_000,
  });
}

/** [infra-S1] Admin-only list of the `vsphere` profiles. */
export function useVsphereProfiles(enabled: boolean) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: qkp.list({ kind: 'vsphere' as CredentialKind }),
    queryFn: () =>
      api.get<Page<VsphereProfile>>('/connection-profiles', { kind: 'vsphere', page_size: 1000 }),
    enabled: enabled && isAdmin,
    staleTime: 30_000,
  });
}

export type VsphereProfile = Omit<ConnectionProfile, 'kind' | 'credentials'> & {
  kind: 'vsphere';
  credentials: VsphereCredentials;
};

/** [infra-S2] Admin-only list of the `storage_api` profiles. */
export function useStorageProfiles(enabled: boolean) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: qkp.list({ kind: 'storage_api' as CredentialKind }),
    queryFn: () =>
      api.get<Page<StorageProfile>>('/connection-profiles', {
        kind: 'storage_api',
        page_size: 1000,
      }),
    enabled: enabled && isAdmin,
    staleTime: 30_000,
  });
}

export type StorageProfile = Omit<ConnectionProfile, 'kind' | 'credentials'> & {
  kind: 'storage_api';
  credentials: StorageCredentials;
};

/** [infra-S3] Admin-only list of the `winrm` profiles. */
export function useWinrmProfiles(enabled: boolean) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: qkp.list({ kind: 'winrm' as CredentialKind }),
    queryFn: () =>
      api.get<Page<WinrmProfile>>('/connection-profiles', { kind: 'winrm', page_size: 1000 }),
    enabled: enabled && isAdmin,
    staleTime: 30_000,
  });
}

export type WinrmProfile = Omit<ConnectionProfile, 'kind' | 'credentials'> & {
  kind: 'winrm';
  credentials: WinrmCredentials;
};

/** [infra-S5] Admin-only list of the `db` profiles. */
export function useDbProfiles(enabled: boolean) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: qkp.list({ kind: 'db' as CredentialKind }),
    queryFn: () =>
      api.get<Page<DbProfile>>('/connection-profiles', { kind: 'db', page_size: 1000 }),
    enabled: enabled && isAdmin,
    staleTime: 30_000,
  });
}

export type DbProfile = Omit<ConnectionProfile, 'kind' | 'credentials'> & {
  kind: 'db';
  credentials: DbCredentials;
};

/** [infra-S6] Admin-only lists of the `ldap` / `psrp` profiles. */
export function useLdapProfiles(enabled: boolean) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: qkp.list({ kind: 'ldap' as CredentialKind }),
    queryFn: () =>
      api.get<Page<ExProfile>>('/connection-profiles', { kind: 'ldap', page_size: 1000 }),
    enabled: enabled && isAdmin,
    staleTime: 30_000,
  });
}
export function usePsrpProfiles(enabled: boolean) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: qkp.list({ kind: 'psrp' as CredentialKind }),
    queryFn: () =>
      api.get<Page<ExProfile>>('/connection-profiles', { kind: 'psrp', page_size: 1000 }),
    enabled: enabled && isAdmin,
    staleTime: 30_000,
  });
}
/** [1.11 stage E] Admin-only list of the `ipmi` profiles. */
export function useIpmiProfiles(enabled: boolean) {
  const { isAdmin } = useAuth();
  return useQuery({
    queryKey: qkp.list({ kind: 'ipmi' as CredentialKind }),
    queryFn: () =>
      api.get<Page<IpmiProfile>>('/connection-profiles', { kind: 'ipmi', page_size: 1000 }),
    enabled: enabled && isAdmin,
    staleTime: 30_000,
  });
}
export type IpmiProfile = Omit<ConnectionProfile, 'kind' | 'credentials'> & {
  kind: 'ipmi';
  credentials: IpmiCredentials;
};

export type ExProfile = Omit<ConnectionProfile, 'kind' | 'credentials'> & {
  kind: 'ldap' | 'psrp';
  credentials: LdapCredentials | PsrpCredentials;
};

/** The node-table kinds (their forms and tests live here, not in the [profiles] components). */
export function isInfraProfileKind(
  kind: string,
): kind is 'http_api' | 'vsphere' | 'storage_api' | 'winrm' | 'db' | 'ldap' | 'psrp' | 'ipmi' {
  return (
    kind === 'ipmi' ||
    kind === 'http_api' ||
    kind === 'vsphere' ||
    kind === 'storage_api' ||
    kind === 'winrm' ||
    kind === 'db' ||
    kind === 'ldap' ||
    kind === 'psrp'
  );
}
export function isInfraProfile(p: { kind: string } | null | undefined): boolean {
  return !!p && isInfraProfileKind(p.kind);
}

/**
 * The kinds a new profile can have: `http_api` only while an infra area is ON, [infra-S1] `vsphere`
 * only while `infra_virtualization` is ON, [infra-S2] `storage_api` only while `infra_storage` is ON,
 * [infra-S3] `winrm` only while `infra_servers` is ON, [infra-S5] `db` only while `infra_applications` is ON.
 */
export function useProfileKinds(): ProfileKind[] {
  const on = useInfraAreasOn();
  const vs = useInfraFeature('infra_virtualization').on;
  const sto = useInfraFeature('infra_storage').on;
  const srv = useInfraFeature('infra_servers').on;
  const app = useInfraFeature('infra_applications').on;
  const cmdlets = useInfraFeature('infra_mgmt_cmdlets').on;
  const ipmi = useInfraFeature('ipmi').on;
  const out: ProfileKind[] = [...CREDENTIAL_KINDS];
  if (on) out.push('http_api');
  if (vs) out.push('vsphere');
  if (sto) out.push('storage_api');
  if (srv) out.push('winrm');
  if (app) out.push('db');
  // [infra-S6] `ldap` with infra_applications; `psrp` (option B) also needs infra_mgmt_cmdlets
  if (app) out.push('ldap');
  if (app && cmdlets) out.push('psrp');
  // [1.11 stage E] `ipmi` only while its collector switch is ON (with its parent)
  if (ipmi) out.push('ipmi');
  return out;
}

/**
 * The `http_api` part of the profile form: fields, validity, the request value and the test dialog.
 * `profile` = the edited profile when it is an `http_api` one (its stored object), else null.
 */
export function useHttpApiProfileForm(profile: ProfileLike | undefined, open: boolean) {
  const stored =
    profile && isHttpApiProfile(profile) ? (profile.credentials as HttpApiCredentials) : null;
  const [form, setForm] = useState<HttpApiForm>(httpFormFrom(stored));
  const [touched, setTouched] = useState(false);
  const [testing, setTesting] = useState(false);
  useEffect(() => {
    if (!open) return;
    setForm(httpFormFrom(stored));
    setTouched(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset per opening / profile only
  }, [open, profile?.id]);
  const errors = httpFormErrors(form, stored);
  const input = (): HttpApiCredentialsInput => httpFormToInput(form);
  const fields: ReactNode = (
    <HttpApiFields
      value={form}
      onChange={(f) => {
        setForm(f);
        setTouched(true);
      }}
      existing={stored}
    />
  );
  const testDialog = (name: string): ReactNode =>
    testing ? (
      <HttpApiTestDialog
        open
        onClose={() => setTesting(false)}
        name={name}
        profileId={stored && profile ? profile.id : undefined}
        credentials={!stored || touched ? input() : undefined}
        onPin={(sha) => {
          setForm((f) => ({ ...f, pinned_sha256: sha }));
          setTouched(true);
        }}
      />
    ) : null;
  return {
    fields,
    valid: errors.length === 0,
    touched,
    input,
    startTest: () => setTesting(true),
    testDialog,
  };
}

/** [infra-S1] The `vsphere` part of the profile form (same shape as `useHttpApiProfileForm`). */
export function useVsphereProfileForm(profile: ProfileLike | undefined, open: boolean) {
  const stored = profile?.kind === 'vsphere' ? (profile.credentials as VsphereCredentials) : null;
  const [form, setForm] = useState<VsphereForm>(vsphereFormFrom(stored));
  const [touched, setTouched] = useState(false);
  const [testing, setTesting] = useState(false);
  useEffect(() => {
    if (!open) return;
    setForm(vsphereFormFrom(stored));
    setTouched(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset per opening / profile only
  }, [open, profile?.id]);
  const errors = vsphereFormErrors(form, stored);
  const input = (): VsphereCredentialsInput => vsphereFormToInput(form);
  const fields: ReactNode = (
    <VsphereFields
      value={form}
      onChange={(f) => {
        setForm(f);
        setTouched(true);
      }}
      existing={stored}
    />
  );
  const testDialog = (name: string): ReactNode =>
    testing ? (
      <VsphereTestDialog
        open
        onClose={() => setTesting(false)}
        name={name}
        profileId={stored && profile ? profile.id : undefined}
        credentials={!stored || touched ? input() : undefined}
        storedSecretsUnused={!!stored && touched && storedPasswordUnused(form, stored)}
        verifyTls={form.verify_tls}
        onPin={(sha) => {
          setForm((f) => ({ ...f, pinned_sha256: sha }));
          setTouched(true);
        }}
      />
    ) : null;
  return {
    fields,
    valid: errors.length === 0,
    touched,
    input,
    startTest: () => setTesting(true),
    testDialog,
  };
}

/** [infra-S2] The `storage_api` part of the profile form (same shape as `useVsphereProfileForm`). */
export function useStorageProfileForm(profile: ProfileLike | undefined, open: boolean) {
  const stored =
    profile?.kind === 'storage_api' ? (profile.credentials as StorageCredentials) : null;
  const [form, setForm] = useState<StorageForm>(storageFormFrom(stored));
  const [touched, setTouched] = useState(false);
  const [testing, setTesting] = useState(false);
  useEffect(() => {
    if (!open) return;
    setForm(storageFormFrom(stored));
    setTouched(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset per opening / profile only
  }, [open, profile?.id]);
  const errors = storageFormErrors(form, stored);
  const input = (): StorageCredentialsInput => storageFormToInput(form);
  const fields: ReactNode = (
    <StorageFields
      value={form}
      onChange={(f) => {
        setForm(f);
        setTouched(true);
      }}
      existing={stored}
    />
  );
  const testDialog = (name: string): ReactNode =>
    testing ? (
      <StorageTestDialog
        open
        onClose={() => setTesting(false)}
        name={name}
        profileId={stored && profile ? profile.id : undefined}
        credentials={!stored || touched ? input() : undefined}
        storedSecretsUnused={!!stored && touched && storageStoredPasswordUnused(form, stored)}
        verifyTls={form.verify_tls}
        onPin={(sha) => {
          setForm((f) => ({ ...f, pinned_sha256: sha }));
          setTouched(true);
        }}
      />
    ) : null;
  return {
    fields,
    valid: errors.length === 0,
    touched,
    input,
    startTest: () => setTesting(true),
    testDialog,
  };
}

/** [infra-S3] The `winrm` part of the profile form (same shape as `useStorageProfileForm`). */
export function useWinrmProfileForm(profile: ProfileLike | undefined, open: boolean) {
  const stored = profile?.kind === 'winrm' ? (profile.credentials as WinrmCredentials) : null;
  const [form, setForm] = useState<WinrmForm>(winrmFormFrom(stored));
  const [touched, setTouched] = useState(false);
  const [testing, setTesting] = useState(false);
  // b7346f3: a test said the KDC must be entered (SSO Kerberos is on)
  const [kdcRequired, setKdcRequired] = useState(false);
  const protections = useWinrmProtections(open);
  const account = useAccountLogin(profile?.kind === 'winrm' ? profile : undefined, open, () =>
    setTouched(true),
  );
  useEffect(() => {
    if (!open) return;
    setForm(winrmFormFrom(stored));
    setTouched(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset per opening / profile only
  }, [open, profile?.id]);
  const errors = withoutLoginErrors(winrmFormErrors(form, stored, protections), account.on);
  const input = (): WinrmCredentialsInput =>
    withAccount(winrmFormToInput(form), account.accountId, account.hadAccount);
  const fields: ReactNode = (
    <WinrmFields
      account={account}
      value={form}
      onChange={(f) => {
        setForm(f);
        setTouched(true);
      }}
      existing={stored}
      protections={protections}
      kdcRequired={kdcRequired}
    />
  );
  const testDialog = (name: string): ReactNode =>
    testing ? (
      <WinrmTestDialog
        open
        onClose={() => setTesting(false)}
        name={name}
        profileId={stored && profile ? profile.id : undefined}
        credentials={!stored || touched ? input() : undefined}
        storedSecretsUnused={!!stored && touched && winrmStoredSecretsUnused(form, stored)}
        verifyTls={form.verify_tls}
        onPin={(sha) => {
          setForm((f) => ({ ...f, pinned_sha256: sha }));
          setTouched(true);
        }}
        onReason={(r) => r === 'kdc_required_with_sso' && setKdcRequired(true)}
      />
    ) : null;
  return {
    fields,
    valid: errors.length === 0,
    touched,
    input,
    startTest: () => setTesting(true),
    testDialog,
  };
}

/** [infra-S5] The `db` part of the profile form (same shape as `useWinrmProfileForm`). */
export function useDbProfileForm(profile: ProfileLike | undefined, open: boolean) {
  const stored = profile?.kind === 'db' ? (profile.credentials as DbCredentials) : null;
  const [form, setForm] = useState<DbForm>(dbFormFrom(stored));
  const [touched, setTouched] = useState(false);
  const [testing, setTesting] = useState(false);
  // a test said the KDC must be entered (SSO Kerberos is on)
  const [kdcRequired, setKdcRequired] = useState(false);
  const protections = useDbProtections(open);
  const account = useAccountLogin(profile?.kind === 'db' ? profile : undefined, open, () =>
    setTouched(true),
  );
  useEffect(() => {
    if (!open) return;
    setForm(dbFormFrom(stored));
    setTouched(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset per opening / profile only
  }, [open, profile?.id]);
  const errors = withoutLoginErrors(dbFormErrors(form, stored, protections), account.on);
  const input = (): DbCredentialsInput =>
    withAccount(dbFormToInput(form), account.accountId, account.hadAccount);
  const fields: ReactNode = (
    <DbFields
      account={account}
      value={form}
      onChange={(f) => {
        setForm(f);
        setTouched(true);
      }}
      existing={stored}
      protections={protections}
      kdcRequired={kdcRequired}
    />
  );
  const testDialog = (name: string): ReactNode =>
    testing ? (
      <DbTestDialog
        open
        onClose={() => setTesting(false)}
        name={name}
        profileId={stored && profile ? profile.id : undefined}
        credentials={!stored || touched ? input() : undefined}
        storedSecretsUnused={!!stored && touched && dbStoredSecretsUnused(form, stored)}
        verifyTls={form.verify_tls}
        onPin={(sha) => {
          setForm((f) => ({ ...f, pinned_sha256: sha }));
          setTouched(true);
        }}
        onReason={(r) => r === 'kdc_required_with_sso' && setKdcRequired(true)}
      />
    ) : null;
  return {
    fields,
    valid: errors.length === 0,
    touched,
    input,
    startTest: () => setTesting(true),
    testDialog,
  };
}

/** [1.11 stage E] The `ipmi` part of the profile form (same shape as `useStorageProfileForm`). */
export function useIpmiProfileForm(profile: ProfileLike | undefined, open: boolean) {
  const stored = profile?.kind === 'ipmi' ? (profile.credentials as IpmiCredentials) : null;
  const [form, setForm] = useState<IpmiForm>(ipmiFormFrom(stored));
  const [touched, setTouched] = useState(false);
  const [testing, setTesting] = useState(false);
  useEffect(() => {
    if (!open) return;
    setForm(ipmiFormFrom(stored));
    setTouched(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset per opening / profile only
  }, [open, profile?.id]);
  const errors = ipmiFormErrors(form, stored);
  const input = (): IpmiCredentialsInput => ipmiFormToInput(form);
  const fields: ReactNode = (
    <IpmiFields
      value={form}
      onChange={(f) => {
        setForm(f);
        setTouched(true);
      }}
      existing={stored}
    />
  );
  const testDialog = (name: string): ReactNode =>
    testing ? (
      <IpmiTestDialog
        open
        onClose={() => setTesting(false)}
        name={name}
        profileId={stored && profile ? profile.id : undefined}
        credentials={!stored || touched ? input() : undefined}
        storedSecretsUnused={!!stored && touched && ipmiStoredPasswordUnused(form, stored)}
      />
    ) : null;
  return {
    fields,
    valid: errors.length === 0,
    touched,
    input,
    startTest: () => setTesting(true),
    testDialog,
  };
}

/** [infra-S6] The `ldap` / `psrp` part of the profile form (same shape as `useDbProfileForm`). */
function useExProfileForm<F extends { verify_tls: boolean; pinned_sha256: string }, C>(
  kind: 'ldap' | 'psrp',
  profile: ProfileLike | undefined,
  open: boolean,
  spec: {
    from: (c: C | null) => F;
    errors: (f: F, c: C | null) => string[];
    toInput: (f: F) => unknown;
    unused: (f: F, c: C | null) => boolean;
    fields: (
      f: F,
      onChange: (f: F) => void,
      c: C | null,
      kdcRequired: boolean,
      account: AccountLogin,
    ) => ReactNode;
  },
) {
  const stored = profile?.kind === kind ? (profile.credentials as C) : null;
  const [form, setForm] = useState<F>(spec.from(stored));
  const [touched, setTouched] = useState(false);
  const [testing, setTesting] = useState(false);
  const [kdcRequired, setKdcRequired] = useState(false);
  const account = useAccountLogin(profile?.kind === kind ? profile : undefined, open, () =>
    setTouched(true),
  );
  useEffect(() => {
    if (!open) return;
    setForm(spec.from(stored));
    setTouched(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- reset per opening / profile only
  }, [open, profile?.id]);
  const errors = withoutLoginErrors(spec.errors(form, stored), account.on);
  const input = () =>
    withAccount(spec.toInput(form) as object, account.accountId, account.hadAccount);
  const fields = spec.fields(
    form,
    (f) => {
      setForm(f);
      setTouched(true);
    },
    stored,
    kdcRequired,
    account,
  );
  const testDialog = (name: string): ReactNode =>
    testing ? (
      <ExchangeTestDialog
        kind={kind}
        open
        onClose={() => setTesting(false)}
        name={name}
        profileId={stored && profile ? profile.id : undefined}
        credentials={!stored || touched ? (input() as never) : undefined}
        storedSecretsUnused={!!stored && touched && spec.unused(form, stored)}
        verifyTls={form.verify_tls}
        onPin={(sha) => {
          setForm((f) => ({ ...f, pinned_sha256: sha }));
          setTouched(true);
        }}
        onReason={(r) => r === 'kdc_required_with_sso' && setKdcRequired(true)}
      />
    ) : null;
  return {
    fields,
    valid: errors.length === 0,
    touched,
    input,
    startTest: () => setTesting(true),
    testDialog,
  };
}

export function useLdapProfileForm(profile: ProfileLike | undefined, open: boolean) {
  return useExProfileForm<LdapForm, LdapCredentials>('ldap', profile, open, {
    from: ldapFormFrom,
    errors: ldapFormErrors,
    toInput: (f): LdapCredentialsInput => ldapFormToInput(f),
    unused: ldapStoredSecretsUnused,
    fields: (f, onChange, c, _kdc, account) => (
      <LdapFields value={f} onChange={onChange} existing={c} account={account} />
    ),
  });
}

export function usePsrpProfileForm(profile: ProfileLike | undefined, open: boolean) {
  const httpsOnly = usePsrpHttpsOnly(open);
  return useExProfileForm<PsrpForm, PsrpCredentials>('psrp', profile, open, {
    from: psrpFormFrom,
    errors: (f, c) => psrpFormErrors(f, c, httpsOnly),
    toInput: (f): PsrpCredentialsInput => psrpFormToInput(f),
    unused: psrpStoredSecretsUnused,
    fields: (f, onChange, c, kdcRequired, account) => (
      <PsrpFields
        value={f}
        onChange={onChange}
        existing={c}
        httpsOnly={httpsOnly}
        kdcRequired={kdcRequired}
        account={account}
      />
    ),
  });
}

/**
 * The profile form part of a node-table kind: `http_api`, [infra-S1] `vsphere`, [infra-S2]
 * `storage_api` or [infra-S3] `winrm` (every hook runs, the kind picks one), with the legend of its
 * fieldset.
 */
export function useInfraProfileForm(
  kind: ProfileKind,
  profile: ProfileLike | undefined,
  open: boolean,
) {
  const ti = useInfraT();
  const http = useHttpApiProfileForm(profile, open);
  const vs = useVsphereProfileForm(profile, open);
  const sto = useStorageProfileForm(profile, open);
  const win = useWinrmProfileForm(profile, open && kind === 'winrm');
  const db = useDbProfileForm(profile, open && kind === 'db');
  const ldap = useLdapProfileForm(profile, open && kind === 'ldap');
  const psrp = usePsrpProfileForm(profile, open && kind === 'psrp');
  const ipmi = useIpmiProfileForm(profile, open && kind === 'ipmi');
  const part =
    kind === 'ipmi'
      ? ipmi
      : kind === 'vsphere'
        ? vs
        : kind === 'storage_api'
          ? sto
          : kind === 'winrm'
            ? win
            : kind === 'db'
              ? db
              : kind === 'ldap'
                ? ldap
                : kind === 'psrp'
                  ? psrp
                  : http;
  return {
    ...part,
    input: part.input as () => unknown,
    title: ti(
      kind === 'ipmi'
        ? 'e.ipmi.title'
        : kind === 'vsphere'
          ? 's1.cred.title'
          : kind === 'storage_api'
            ? 's2.cred.title'
            : kind === 'winrm'
              ? 's3.cred.title'
              : kind === 'db'
                ? 's5.cred.title'
                : kind === 'ldap' || kind === 'psrp'
                  ? `s6.${kind}.title`
                  : 'f0.cred.title',
    ),
  };
}

/** The test dialog of a saved node-table profile from the profiles list. */
export function InfraProfileTestDialog({
  profile,
  onClose,
}: {
  profile: { id: number; kind: string; name: string };
  onClose: () => void;
}) {
  return profile.kind === 'ipmi' ? (
    <IpmiTestDialog open onClose={onClose} name={profile.name} profileId={profile.id} />
  ) : profile.kind === 'vsphere' ? (
    <VsphereTestDialog open onClose={onClose} name={profile.name} profileId={profile.id} />
  ) : profile.kind === 'storage_api' ? (
    <StorageTestDialog open onClose={onClose} name={profile.name} profileId={profile.id} />
  ) : profile.kind === 'winrm' ? (
    <WinrmTestDialog open onClose={onClose} name={profile.name} profileId={profile.id} />
  ) : profile.kind === 'ldap' || profile.kind === 'psrp' ? (
    <ExchangeTestDialog
      kind={profile.kind}
      open
      onClose={onClose}
      name={profile.name}
      profileId={profile.id}
    />
  ) : profile.kind === 'db' ? (
    <DbTestDialog open onClose={onClose} name={profile.name} profileId={profile.id} />
  ) : (
    <HttpApiTestDialog open onClose={onClose} name={profile.name} profileId={profile.id} />
  );
}
