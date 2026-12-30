// [infra-S2] S2-F1: the `storage_api` credential section of the group / device form (api.md § [infra-S2]
// `PUT /api/{groups|devices}/{id}/node-credentials/storage_api`, the [infra-F0] node-credential shape).
// Shown only to admins while `infra_storage` is ON and the server lists the kind; `save(id)`
// sends a PUT only when the choice changed, so with the feature OFF the form is exactly as before.
import { useState, type ReactNode } from 'react';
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
import { useNodeCredInit } from './nodeCredInit';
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
  // filled once per open (and once more when the stored state first arrives), never on a
  // refetch: see useNodeCredInit
  const loaded = !node || q.data !== undefined;
  const { base, reset } = useNodeCredInit(open, node?.id ?? null, state, loaded, (s) => {
    setChoice(choiceFrom(s));
    setForm(storageFormFrom(credsOf(s)));
    setTouched(false);
  });

  const initialMode: CredentialMode = base?.mode ?? 'inherit';
  const savedManual = !!base?.has_saved_manual;
  const existing = initialMode === 'manual' ? credsOf(base) : null;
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
      initialProfileId: base?.profile_id ?? null,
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
    // the stored state is now the user's: the open form follows it
    if (node && id === node.id) reset(r);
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
      texts={{
        title: 's2.cred.title',
        intro: 's2.cred.intro',
        kindName: 's2.cred.kindName',
        originNone: 's2.cred.originNone',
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
