// [infra-S3] S3-F1: the `winrm` credential section of the group / device form (api.md § [infra-S3]
// `PUT /api/{groups|devices}/{id}/node-credentials/winrm`, the [infra-F0] node-credential shape).
// Shown only to admins while `infra_servers` is ON and the server lists the kind; `save(id)`
// sends a PUT only when the choice changed, so with the feature OFF the form is exactly as before.
import { useEffect, useState, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { qkp } from '../../../api/profiles';
import { f0Api, qkF0, type NodeCredentialState, type NodeType } from '../../../api/infra';
import {
  WINRM,
  type WinrmCredentials,
  type WinrmCredentialsInput,
} from '../../../api/infraServers';
import type { CredentialMode } from '../../../api/types';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { ErrorBox, Loading } from '../../ui';
import { nodePutBody, type NodeChoice } from './httpApiForm';
import { NodeCredSection } from './NodeHttpApiSection';
import { isNtlmDisabled, NtlmDisabledNotice } from './NtlmDisabled';
import { useWinrmProfiles } from './profiles';
import { useWinrmProtections, WinrmFields } from './WinrmFields';
import { WinrmTestDialog } from './WinrmTestDialog';
import {
  storedSecretsUnused,
  winrmFormErrors,
  winrmFormFrom,
  winrmFormToInput,
  type WinrmForm,
} from './winrmForm';

function choiceFrom(s: NodeCredentialState | undefined): NodeChoice {
  return { mode: s?.mode ?? 'inherit', profileId: s?.profile_id ?? null, restore: true };
}

const credsOf = (s: NodeCredentialState | undefined) =>
  (s?.credentials ?? null) as unknown as WinrmCredentials | null;

export function useWinrmNodeField(
  type: NodeType,
  node: { id: number; name: string } | undefined,
  open: boolean,
): { node: ReactNode; valid: boolean; save: (id: number) => Promise<void> } {
  const on = useInfraFeature('infra_servers').on;
  const { isAdmin } = useAuth();
  const shown = on && isAdmin;
  const protections = useWinrmProtections(shown && open);
  const q = useQuery({
    queryKey: qkF0.nodeCreds(type, node?.id ?? 0),
    queryFn: () => f0Api.nodeCredentials(type, node!.id),
    enabled: open && shown && !!node,
  });
  // a server without the kind lists no `winrm` entry: nothing is shown and nothing is sent
  const state = node ? q.data?.items.find((x) => x.kind === WINRM) : undefined;
  const supported = !node || !!state;
  const [choice, setChoice] = useState<NodeChoice>(choiceFrom(state));
  const [form, setForm] = useState<WinrmForm>(winrmFormFrom(credsOf(state)));
  const [touched, setTouched] = useState(false);
  // the last save answered 422 ntlm_disabled (the protection changed after the form read it)
  const [ntlmRefused, setNtlmRefused] = useState(false);
  // b7346f3: a test said the KDC must be entered (SSO Kerberos is on)
  const [kdcRequired, setKdcRequired] = useState(false);
  const stateKey = state ? JSON.stringify(state) : '';
  useEffect(() => {
    if (!open) return;
    const s = stateKey ? (JSON.parse(stateKey) as NodeCredentialState) : undefined;
    setChoice(choiceFrom(s));
    setForm(winrmFormFrom(credsOf(s)));
    setTouched(false);
    setNtlmRefused(false);
  }, [open, stateKey]);

  const initialMode: CredentialMode = state?.mode ?? 'inherit';
  const savedManual = !!state?.has_saved_manual;
  const existing = initialMode === 'manual' ? credsOf(state) : null;
  const manualActive =
    choice.mode === 'manual' && !(initialMode === 'profile' && savedManual && choice.restore);
  const errs =
    manualActive && (touched || initialMode !== 'manual')
      ? winrmFormErrors(form, existing, protections)
      : [];
  const valid =
    !shown ||
    !supported ||
    ((choice.mode !== 'profile' || choice.profileId !== null) && errs.length === 0);

  const qc = useQueryClient();
  const profiles = useWinrmProfiles(shown && open);
  const put = (items: NodeCredentialState[] | undefined, r: NodeCredentialState) => ({
    items: [...(items ?? []).filter((x) => x.kind !== WINRM), r],
  });
  const save = async (id: number) => {
    if (!shown || !supported) return;
    const body = nodePutBody<WinrmCredentialsInput>({
      initialMode,
      initialProfileId: state?.profile_id ?? null,
      savedManual,
      choice,
      manualTouched: touched,
      manual: winrmFormToInput(form),
    });
    if (!body) return;
    setNtlmRefused(false);
    let r: NodeCredentialState;
    try {
      r = await f0Api.putNodeCredential(type, id, WINRM, body);
    } catch (e) {
      if (isNtlmDisabled(e)) setNtlmRefused(true);
      throw e;
    }
    qc.setQueryData(qkF0.nodeCreds(type, id), (old: { items: NodeCredentialState[] } | undefined) =>
      put(old?.items, r),
    );
    void qc.invalidateQueries({ queryKey: qkp.all });
    void qc.invalidateQueries({ queryKey: ['infra', 'nodeCreds'] });
  };
  const edit = (f: WinrmForm) => {
    setForm(f);
    setTouched(true);
  };

  const element = !shown ? null : node && q.isLoading ? (
    <Loading />
  ) : node && q.error ? (
    <ErrorBox error={q.error} />
  ) : !supported ? null : (
    <NodeCredSection
      kind={WINRM}
      prefix="winrm"
      texts={{ title: 's3.cred.title', intro: 's3.cred.intro', kindName: 's3.cred.kindName' }}
      profiles={profiles}
      type={type}
      node={node}
      state={state}
      choice={choice}
      setChoice={setChoice}
      manualActive={manualActive}
      onCopied={(s) =>
        qc.setQueryData(
          qkF0.nodeCreds(type, node!.id),
          (old: { items: NodeCredentialState[] } | undefined) => put(old?.items, s),
        )
      }
      fields={
        <>
          {ntlmRefused && <NtlmDisabledNotice />}
          <WinrmFields
            value={form}
            onChange={edit}
            existing={existing}
            protections={protections}
            kdcRequired={kdcRequired}
          />
        </>
      }
      testDialog={(onClose) => (
        <WinrmTestDialog
          open
          onClose={onClose}
          name={node?.name ?? ''}
          profileId={choice.mode === 'profile' ? (choice.profileId ?? undefined) : undefined}
          credentials={choice.mode === 'manual' ? winrmFormToInput(form) : undefined}
          deviceId={type === 'devices' ? node?.id : undefined}
          storedSecretsUnused={choice.mode === 'manual' && storedSecretsUnused(form, existing)}
          verifyTls={form.verify_tls}
          onPin={
            choice.mode === 'manual' ? (sha) => edit({ ...form, pinned_sha256: sha }) : undefined
          }
          onReason={(r) => r === 'kdc_required_with_sso' && setKdcRequired(true)}
        />
      )}
    />
  );
  return { node: element, valid, save };
}
