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
import { useInfraAreasOn } from '../../../hooks/infraFeatures';
import { HttpApiFields } from './HttpApiFields';
import { HttpApiTestDialog } from './HttpApiTestDialog';
import { httpFormErrors, httpFormFrom, httpFormToInput, type HttpApiForm } from './httpApiForm';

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

/** The kinds a new profile can have: `http_api` only while an infra area is ON. */
export function useProfileKinds(): ProfileKind[] {
  const on = useInfraAreasOn();
  return on ? [...CREDENTIAL_KINDS, 'http_api'] : CREDENTIAL_KINDS;
}

/**
 * The `http_api` part of the profile form: fields, validity, the request value and the test dialog.
 * `profile` = the edited profile when it is an `http_api` one (its stored object), else null.
 */
export function useHttpApiProfileForm(
  profile: { id: number; kind: string; credentials: unknown } | undefined,
  open: boolean,
) {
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
