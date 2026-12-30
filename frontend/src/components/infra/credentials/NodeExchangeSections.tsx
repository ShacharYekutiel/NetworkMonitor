// [infra-S6] S6-F1: the `ldap` and `psrp` credential sections of the group / device form (api.md
// § [infra-S6] `PUT /api/{groups|devices}/{id}/node-credentials/{ldap|psrp}`, the [infra-F0] shape).
// Shown only to admins while the kind's feature is ON (`ldap`: infra_applications; `psrp`: also
// infra_mgmt_cmdlets) and the server lists the kind; `save(id)` sends a PUT only when the choice
// changed, so with the features OFF the form is exactly as before. A save refused by a protection
// (`https_required`, `plain_ldap_refused`, `login_settings_not_configured`) is said at the section
// in the viewer's language, with a link to the protection where one applies.
import { useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../../api/client';
import { qkp } from '../../../api/profiles';
import { f0Api, qkF0, type NodeCredentialState, type NodeType } from '../../../api/infra';
import { LDAP, PSRP, type LdapCredentials, type PsrpCredentials } from '../../../api/infraExchange';
import type { CredentialMode } from '../../../api/types';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { ErrorBox, Loading, Notice } from '../../ui';
import { INFRA_PROTECTIONS_ANCHOR } from '../settings/InfraProtections';
import { ExchangeTestDialog } from './ExchangeTestDialog';
import { LdapFields, PsrpFields, usePsrpHttpsOnly } from './ExchangeFields';
import { nodePutBody, type NodeChoice } from './httpApiForm';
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
import { NodeCredSection } from './NodeHttpApiSection';
import { useNodeCredInit } from './nodeCredInit';
import { useLdapProfiles, usePsrpProfiles } from './profiles';

/** The 422 codes of a refused save the section explains (api.md § [infra-S6] node-credentials). */
export const EX_SAVE_REFUSALS = [
  'https_required',
  'plain_ldap_refused',
  'login_settings_not_configured',
] as const;
export function exSaveRefusal(e: unknown): (typeof EX_SAVE_REFUSALS)[number] | null {
  return isApiError(e) && (EX_SAVE_REFUSALS as readonly string[]).includes(e.code)
    ? (e.code as (typeof EX_SAVE_REFUSALS)[number])
    : null;
}

export function ExSaveRefusalNotice({ code }: { code: (typeof EX_SAVE_REFUSALS)[number] }) {
  const ti = useInfraT();
  return (
    <Notice tone="warning" className="text-[13px]">
      <span data-testid="ex-save-refused" data-code={code}>
        {ti(`s6.save.${code}`)}
        {code === 'https_required' && (
          <>
            {' '}
            <Link
              to={`/settings?tab=features#${INFRA_PROTECTIONS_ANCHOR}`}
              className="text-accent-ink underline underline-offset-2"
            >
              {ti('s3.cred.protectionLink')}
            </Link>
          </>
        )}
      </span>
    </Notice>
  );
}

function choiceFrom(s: NodeCredentialState | undefined): NodeChoice {
  return { mode: s?.mode ?? 'inherit', profileId: s?.profile_id ?? null, restore: true };
}

type Field = { node: ReactNode; valid: boolean; save: (id: number) => Promise<void> };

function useExchangeNodeField<F, C, I>(
  kind: typeof LDAP | typeof PSRP,
  shownByFeature: boolean,
  type: NodeType,
  node: { id: number; name: string } | undefined,
  open: boolean,
  spec: {
    from: (c: C | null) => F;
    errors: (f: F, existing: C | null) => string[];
    toInput: (f: F) => I;
    unused: (f: F, existing: C | null) => boolean;
    verifyTls: (f: F) => boolean;
    withPin: (f: F, sha: string) => F;
    fields: (f: F, edit: (f: F) => void, existing: C | null, kdcRequired: boolean) => ReactNode;
    profiles: (enabled: boolean) => ReturnType<typeof useLdapProfiles>;
  },
): Field {
  const { isAdmin } = useAuth();
  const shown = shownByFeature && isAdmin;
  const q = useQuery({
    queryKey: qkF0.nodeCreds(type, node?.id ?? 0),
    queryFn: () => f0Api.nodeCredentials(type, node!.id),
    enabled: open && shown && !!node,
  });
  const state = node ? q.data?.items.find((x) => x.kind === kind) : undefined;
  const supported = !node || !!state;
  const credsOf = (s: NodeCredentialState | undefined) =>
    (s?.credentials ?? null) as unknown as C | null;
  const [choice, setChoice] = useState<NodeChoice>(choiceFrom(state));
  const [form, setForm] = useState<F>(spec.from(credsOf(state)));
  const [touched, setTouched] = useState(false);
  const [refused, setRefused] = useState<(typeof EX_SAVE_REFUSALS)[number] | null>(null);
  const [kdcRequired, setKdcRequired] = useState(false);
  // filled once per open (and once more when the stored state first arrives), never on a
  // refetch: see useNodeCredInit
  const loaded = !node || q.data !== undefined;
  const { base, reset } = useNodeCredInit(open, node?.id ?? null, state, loaded, (s) => {
    setChoice(choiceFrom(s));
    setForm(spec.from(credsOf(s)));
    setTouched(false);
    setRefused(null);
  });

  const initialMode: CredentialMode = base?.mode ?? 'inherit';
  const savedManual = !!base?.has_saved_manual;
  const existing = initialMode === 'manual' ? credsOf(base) : null;
  const manualActive =
    choice.mode === 'manual' && !(initialMode === 'profile' && savedManual && choice.restore);
  const errs =
    manualActive && (touched || initialMode !== 'manual') ? spec.errors(form, existing) : [];
  const valid =
    !shown ||
    !supported ||
    ((choice.mode !== 'profile' || choice.profileId !== null) && errs.length === 0);

  const qc = useQueryClient();
  const profiles = spec.profiles(shown && open);
  const put = (items: NodeCredentialState[] | undefined, r: NodeCredentialState) => ({
    items: [...(items ?? []).filter((x) => x.kind !== kind), r],
  });
  const save = async (id: number) => {
    if (!shown || !supported) return;
    const body = nodePutBody<I>({
      initialMode,
      initialProfileId: base?.profile_id ?? null,
      savedManual,
      choice,
      manualTouched: touched,
      manual: spec.toInput(form),
    });
    if (!body) return;
    setRefused(null);
    let r: NodeCredentialState;
    try {
      r = await f0Api.putNodeCredential(type, id, kind, body);
    } catch (e) {
      setRefused(exSaveRefusal(e));
      throw e;
    }
    qc.setQueryData(qkF0.nodeCreds(type, id), (old: { items: NodeCredentialState[] } | undefined) =>
      put(old?.items, r),
    );
    // the stored state is now the user's: the open form follows it
    if (node && id === node.id) reset(r);
    void qc.invalidateQueries({ queryKey: qkp.all });
    void qc.invalidateQueries({ queryKey: ['infra', 'nodeCreds'] });
  };
  const edit = (f: F) => {
    setForm(f);
    setTouched(true);
  };
  const element = !shown ? null : node && q.isLoading ? (
    <Loading />
  ) : node && q.error ? (
    <ErrorBox error={q.error} />
  ) : !supported ? null : (
    <NodeCredSection
      kind={kind}
      prefix={kind}
      texts={{
        title: `s6.${kind}.title`,
        intro: `s6.${kind}.intro`,
        kindName: `s6.${kind}.kindName`,
        originNone: `s6.${kind}.originNone`,
      }}
      profiles={profiles}
      type={type}
      node={node}
      state={state}
      base={base}
      choice={choice}
      setChoice={setChoice}
      manualActive={manualActive}
      onCopied={(s) => {
        qc.setQueryData(
          qkF0.nodeCreds(type, node!.id),
          (old: { items: NodeCredentialState[] } | undefined) => put(old?.items, s),
        );
        // the user's own copy: the form follows the new stored state
        reset(s);
      }}
      fields={
        <>
          {refused && <ExSaveRefusalNotice code={refused} />}
          {spec.fields(form, edit, existing, kdcRequired)}
        </>
      }
      testDialog={(onClose) => (
        <ExchangeTestDialog
          kind={kind}
          open
          onClose={onClose}
          name={node?.name ?? ''}
          profileId={choice.mode === 'profile' ? (choice.profileId ?? undefined) : undefined}
          credentials={choice.mode === 'manual' ? (spec.toInput(form) as never) : undefined}
          deviceId={type === 'devices' ? node?.id : undefined}
          storedSecretsUnused={choice.mode === 'manual' && spec.unused(form, existing)}
          verifyTls={spec.verifyTls(form)}
          onPin={choice.mode === 'manual' ? (sha) => edit(spec.withPin(form, sha)) : undefined}
          onReason={(r) => r === 'kdc_required_with_sso' && setKdcRequired(true)}
        />
      )}
    />
  );
  return { node: element, valid, save };
}

export function useLdapNodeField(
  type: NodeType,
  node: { id: number; name: string } | undefined,
  open: boolean,
): Field {
  const on = useInfraFeature('infra_applications').on;
  return useExchangeNodeField<LdapForm, LdapCredentials, ReturnType<typeof ldapFormToInput>>(
    LDAP,
    on,
    type,
    node,
    open,
    {
      from: ldapFormFrom,
      errors: ldapFormErrors,
      toInput: ldapFormToInput,
      unused: ldapStoredSecretsUnused,
      verifyTls: (f) => f.verify_tls,
      withPin: (f, sha) => ({ ...f, pinned_sha256: sha }),
      fields: (f, edit, existing) => <LdapFields value={f} onChange={edit} existing={existing} />,
      profiles: useLdapProfiles,
    },
  );
}

export function usePsrpNodeField(
  type: NodeType,
  node: { id: number; name: string } | undefined,
  open: boolean,
): Field {
  const apps = useInfraFeature('infra_applications').on;
  const cmdlets = useInfraFeature('infra_mgmt_cmdlets').on;
  const on = apps && cmdlets;
  const { isAdmin } = useAuth();
  const httpsOnly = usePsrpHttpsOnly(on && isAdmin && open);
  return useExchangeNodeField<PsrpForm, PsrpCredentials, ReturnType<typeof psrpFormToInput>>(
    PSRP,
    on,
    type,
    node,
    open,
    {
      from: psrpFormFrom,
      errors: (f, e) => psrpFormErrors(f, e, httpsOnly),
      toInput: psrpFormToInput,
      unused: psrpStoredSecretsUnused,
      verifyTls: (f) => f.verify_tls,
      withPin: (f, sha) => ({ ...f, pinned_sha256: sha }),
      fields: (f, edit, existing, kdcRequired) => (
        <PsrpFields
          value={f}
          onChange={edit}
          existing={existing}
          httpsOnly={httpsOnly}
          kdcRequired={kdcRequired}
        />
      ),
      profiles: usePsrpProfiles as unknown as typeof useLdapProfiles,
    },
  );
}
