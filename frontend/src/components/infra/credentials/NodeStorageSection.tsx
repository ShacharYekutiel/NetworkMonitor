// [infra-S2] S2-F1: the `storage_api` credential section of the group / device form (api.md § [infra-S2]
// `PUT /api/{groups|devices}/{id}/node-credentials/storage_api`, the [infra-F0] node-credential shape).
// Shown only to admins while `infra_storage` is ON and the server lists the kind; `save(id)`
// sends a PUT only when the choice changed, so with the feature OFF the form is exactly as before.
import { useEffect, useState, type ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { qkp } from '../../../api/profiles';
import { f0Api, qkF0, type NodeCredentialState, type NodeType } from '../../../api/infra';
import {
  STORAGE_API,
  type StorageCredentials,
  type StorageCredentialsInput,
} from '../../../api/infraStorage';
import type { CredentialMode } from '../../../api/types';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { ErrorBox, Loading } from '../../ui';
import { nodePutBody, type NodeChoice } from './httpApiForm';
import { NodeCredSection } from './NodeHttpApiSection';
import { useStorageProfiles } from './profiles';
import { StorageFields } from './StorageFields';
import { StorageTestDialog } from './StorageTestDialog';
import {
  storedPasswordUnused,
  storageFormErrors,
  storageFormFrom,
  storageFormToInput,
  type StorageForm,
} from './storageForm';

function choiceFrom(s: NodeCredentialState | undefined): NodeChoice {
  return { mode: s?.mode ?? 'inherit', profileId: s?.profile_id ?? null, restore: true };
}

const credsOf = (s: NodeCredentialState | undefined) =>
  (s?.credentials ?? null) as unknown as StorageCredentials | null;

export function useStorageNodeField(
  type: NodeType,
  node: { id: number; name: string } | undefined,
  open: boolean,
): { node: ReactNode; valid: boolean; save: (id: number) => Promise<void> } {
  const on = useInfraFeature('infra_storage').on;
  const { isAdmin } = useAuth();
  const shown = on && isAdmin;
  const q = useQuery({
    queryKey: qkF0.nodeCreds(type, node?.id ?? 0),
    queryFn: () => f0Api.nodeCredentials(type, node!.id),
    enabled: open && shown && !!node,
  });
  // a server without the kind lists no `storage_api` entry: nothing is shown and nothing is sent
  const state = node ? q.data?.items.find((x) => x.kind === STORAGE_API) : undefined;
  const supported = !node || !!state;
  const [choice, setChoice] = useState<NodeChoice>(choiceFrom(state));
  const [form, setForm] = useState<StorageForm>(storageFormFrom(credsOf(state)));
  const [touched, setTouched] = useState(false);
  const stateKey = state ? JSON.stringify(state) : '';
  useEffect(() => {
    if (!open) return;
    const s = stateKey ? (JSON.parse(stateKey) as NodeCredentialState) : undefined;
    setChoice(choiceFrom(s));
    setForm(storageFormFrom(credsOf(s)));
    setTouched(false);
  }, [open, stateKey]);

  const initialMode: CredentialMode = state?.mode ?? 'inherit';
  const savedManual = !!state?.has_saved_manual;
  const existing = initialMode === 'manual' ? credsOf(state) : null;
  const manualActive =
    choice.mode === 'manual' && !(initialMode === 'profile' && savedManual && choice.restore);
  const errs =
    manualActive && (touched || initialMode !== 'manual') ? storageFormErrors(form, existing) : [];
  const valid =
    !shown ||
    !supported ||
    ((choice.mode !== 'profile' || choice.profileId !== null) && errs.length === 0);

  const qc = useQueryClient();
  const profiles = useStorageProfiles(shown && open);
  const put = (items: NodeCredentialState[] | undefined, r: NodeCredentialState) => ({
    items: [...(items ?? []).filter((x) => x.kind !== STORAGE_API), r],
  });
  const save = async (id: number) => {
    if (!shown || !supported) return;
    const body = nodePutBody<StorageCredentialsInput>({
      initialMode,
      initialProfileId: state?.profile_id ?? null,
      savedManual,
      choice,
      manualTouched: touched,
      manual: storageFormToInput(form),
    });
    if (!body) return;
    const r = await f0Api.putNodeCredential(type, id, STORAGE_API, body);
    qc.setQueryData(qkF0.nodeCreds(type, id), (old: { items: NodeCredentialState[] } | undefined) =>
      put(old?.items, r),
    );
    void qc.invalidateQueries({ queryKey: qkp.all });
    void qc.invalidateQueries({ queryKey: ['infra', 'nodeCreds'] });
  };
  const edit = (f: StorageForm) => {
    setForm(f);
    setTouched(true);
  };

  const element = !shown ? null : node && q.isLoading ? (
    <Loading />
  ) : node && q.error ? (
    <ErrorBox error={q.error} />
  ) : !supported ? null : (
    <NodeCredSection
      kind={STORAGE_API}
      prefix="storage"
      texts={{ title: 's2.cred.title', intro: 's2.cred.intro', kindName: 's2.cred.kindName' }}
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
      fields={<StorageFields value={form} onChange={edit} existing={existing} />}
      testDialog={(onClose) => (
        <StorageTestDialog
          open
          onClose={onClose}
          name={node?.name ?? ''}
          profileId={choice.mode === 'profile' ? (choice.profileId ?? undefined) : undefined}
          credentials={choice.mode === 'manual' ? storageFormToInput(form) : undefined}
          deviceId={type === 'devices' ? node?.id : undefined}
          storedSecretsUnused={choice.mode === 'manual' && storedPasswordUnused(form, existing)}
          verifyTls={form.verify_tls}
          onPin={
            choice.mode === 'manual' ? (sha) => edit({ ...form, pinned_sha256: sha }) : undefined
          }
        />
      )}
    />
  );
  return { node: element, valid, save };
}
