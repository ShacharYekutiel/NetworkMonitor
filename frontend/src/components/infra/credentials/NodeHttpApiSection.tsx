// [infra-F0] F0-F3: the `http_api` credential section of the group / device form (api.md § [infra-F0]
// node-credentials; the [profiles] mode table applies unchanged). Shown only to admins while an infra
// area is ON; `save(id)` runs after the form's own save and sends a PUT only when the choice changed,
// so with every area OFF the form behaves exactly as before.
import { Fragment, useMemo, useState, type ReactNode } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qkp } from '../../../api/profiles';
import {
  f0Api,
  qkF0,
  type HttpApiCredentials,
  type NodeCredentialState,
  type NodeType,
} from '../../../api/infra';
import type { CredentialMode, CredentialOrigin } from '../../../api/types';
import { CREDENTIAL_MODES } from '../../../api/types';
import { useAuth } from '../../../hooks/auth';
import { useInfraAreasOn, useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { copyNeedsConfirm, needsDiscardConfirm } from '../../../lib/credentials';
import { ModeRadios } from '../../CredentialModePicker';
import { useToast } from '../../toast';
import { Button, ConfirmDialog, ErrorBox, Field, Loading, Notice, Select } from '../../ui';
import { HttpApiFields } from './HttpApiFields';
import { HttpApiTestDialog } from './HttpApiTestDialog';
import {
  httpFormErrors,
  httpFormFrom,
  httpFormToInput,
  nodePutBody,
  type HttpApiForm,
  type NodeChoice,
} from './httpApiForm';
import { useHttpApiProfiles } from './profiles';
import { useVsphereNodeField } from './NodeVsphereSection';
import { useStorageNodeField } from './NodeStorageSection';
import { useWinrmNodeField } from './NodeWinrmSection';
import { useDbNodeField } from './NodeDbSection';
import { useLdapNodeField, usePsrpNodeField } from './NodeExchangeSections';
import { useNodeCredInit } from './nodeCredInit';
import { useIpmiNodeField } from './NodeIpmiSection';
import type { InfraKind } from '../../../api/infra';
import { credentialShown, NODE_CRED_KINDS } from '../../../lib/credentialKinds';

export const HTTP_API = 'http_api';

/** "Inherited from group X · profile Y" / "Profile Y" / "Manual" / "None: no authentication". */
export function useHttpOriginText(
  noneKey = 'f0.cred.originNone',
): (o: CredentialOrigin | null | undefined) => string {
  const { t } = useTranslation();
  const ti = useInfraT();
  return (o) => {
    if (!o || o.source === 'none' || o.source === 'default') return ti(noneKey);
    if (o.source === 'self')
      return o.mode === 'profile'
        ? t('credMode.origin.selfProfile', { profile: o.profile_name ?? '' })
        : t('credMode.origin.selfManual');
    return o.mode === 'profile'
      ? t('credMode.origin.groupProfile', {
          group: o.group_name ?? '',
          profile: o.profile_name ?? '',
        })
      : t('credMode.origin.groupManual', { group: o.group_name ?? '' });
  };
}

function choiceFrom(s: NodeCredentialState | undefined): NodeChoice {
  return { mode: s?.mode ?? 'inherit', profileId: s?.profile_id ?? null, restore: true };
}

/**
 * The infrastructure credential sections of the group / device form: `http_api` (while an infra area
 * is ON), [infra-S1] `vsphere` (while `infra_virtualization` is ON) and [infra-S2] `storage_api`
 * (while `infra_storage` is ON), [infra-S3] `winrm` (while `infra_servers` is ON) and [infra-S5] `db`
 * (while `infra_applications` is ON), saved one after
 * the other.
 */
export function useHttpApiNodeField(
  type: NodeType,
  node: { id: number; name: string } | undefined,
  open: boolean,
  /** [1.11 stage G] the device form's kind (null = a network device); undefined = every section */
  kind?: InfraKind | null,
): { node: ReactNode; valid: boolean; save: (id: number) => Promise<void> } {
  const ti = useInfraT();
  const http = useHttpApiOnlyField(type, node, open);
  const vs = useVsphereNodeField(type, node, open);
  const sto = useStorageNodeField(type, node, open);
  const win = useWinrmNodeField(type, node, open);
  const db = useDbNodeField(type, node, open);
  // [infra-S6] `ldap` (infra_applications) and `psrp` (also infra_mgmt_cmdlets)
  const ldap = useLdapNodeField(type, node, open);
  const psrp = usePsrpNodeField(type, node, open);
  // [1.11 stage E] `ipmi` (its collector switch); the order is NODE_CRED_KINDS'
  const ipmi = useIpmiNodeField(type, node, open);
  const parts = [http, vs, sto, win, db, ldap, psrp, ipmi];
  // [1.11 stage G] only the sections for the kind; a set one always; "Show all connection types"
  const on = useInfraAreasOn();
  const hyperv = useInfraFeature('hyperv').on; // [1.11 stage E] a hypervisor adds WinRM
  const { isAdmin } = useAuth();
  const stored = useQuery({
    queryKey: qkF0.nodeCreds(type, node?.id ?? 0),
    queryFn: () => f0Api.nodeCredentials(type, node!.id),
    enabled: open && on && isAdmin && !!node && kind !== undefined,
  });
  const set = new Set(
    (stored.data?.items ?? []).filter((x) => x.mode !== 'inherit').map((x) => x.kind),
  );
  const [showAll, setShowAll] = useState(false);
  const [shownFor, setShownFor] = useState<{ open: boolean; id: number | null }>({
    open,
    id: node?.id ?? null,
  });
  if (shownFor.open !== open || shownFor.id !== (node?.id ?? null)) {
    setShownFor({ open, id: node?.id ?? null });
    setShowAll(false);
  }
  const shown = parts.map(
    (x, i) => !!x.node && credentialShown(NODE_CRED_KINDS[i], kind, set, showAll, { hyperv }),
  );
  const hidden = parts.some((x, i) => !!x.node && !shown[i]);
  return {
    node: parts.some((x) => x.node) ? (
      <>
        {parts.map((x, i) => (shown[i] ? <Fragment key={i}>{x.node}</Fragment> : null))}
        {hidden && (
          <div>
            <button
              type="button"
              className="text-[13px] text-accent-ink hover:underline"
              onClick={() => setShowAll(true)}
              data-testid="cred-show-all"
            >
              {ti('f0.showAllCreds')}
            </button>
          </div>
        )}
      </>
    ) : null,
    valid: parts.every((x) => x.valid),
    save: async (id) => {
      for (const x of parts) await x.save(id);
    },
  };
}

function useHttpApiOnlyField(
  type: NodeType,
  node: { id: number; name: string } | undefined,
  open: boolean,
): { node: ReactNode; valid: boolean; save: (id: number) => Promise<void> } {
  const on = useInfraAreasOn();
  const { isAdmin } = useAuth();
  const shown = on && isAdmin;
  const q = useQuery({
    queryKey: qkF0.nodeCreds(type, node?.id ?? 0),
    queryFn: () => f0Api.nodeCredentials(type, node!.id),
    enabled: open && shown && !!node,
  });
  // an older server lists no `http_api` kind: nothing is shown and nothing is sent
  const state = node ? q.data?.items.find((x) => x.kind === HTTP_API) : undefined;
  const supported = !node || !!state;
  const [choice, setChoice] = useState<NodeChoice>(choiceFrom(state));
  const [form, setForm] = useState<HttpApiForm>(httpFormFrom(state?.credentials));
  const [touched, setTouched] = useState(false);
  // filled once per open (and once more when the stored state first arrives), never on a
  // refetch: see useNodeCredInit
  const loaded = !node || q.data !== undefined;
  const { base, reset } = useNodeCredInit(open, node?.id ?? null, state, loaded, (s) => {
    setChoice(choiceFrom(s));
    setForm(httpFormFrom(s?.credentials));
    setTouched(false);
  });

  const initialMode: CredentialMode = base?.mode ?? 'inherit';
  const savedManual = !!base?.has_saved_manual;
  // a manual request merges over the stored manual data only from mode manual
  const existing: HttpApiCredentials | null =
    initialMode === 'manual' ? (base?.credentials ?? null) : null;
  const manualActive =
    choice.mode === 'manual' && !(initialMode === 'profile' && savedManual && choice.restore);
  const errs =
    manualActive && (touched || initialMode !== 'manual') ? httpFormErrors(form, existing) : [];
  const valid =
    !shown ||
    !supported ||
    ((choice.mode !== 'profile' || choice.profileId !== null) && errs.length === 0);

  const qc = useQueryClient();
  const profiles = useHttpApiProfiles(shown && open);
  const save = async (id: number) => {
    if (!shown || !supported) return;
    const body = nodePutBody({
      initialMode,
      initialProfileId: base?.profile_id ?? null,
      savedManual,
      choice,
      manualTouched: touched,
      manual: httpFormToInput(form),
    });
    if (!body) return;
    const r = await f0Api.putNodeCredential(type, id, HTTP_API, body);
    qc.setQueryData(
      qkF0.nodeCreds(type, id),
      (old: { items: NodeCredentialState[] } | undefined) => ({
        items: [...(old?.items ?? []).filter((x) => x.kind !== HTTP_API), r],
      }),
    );
    // the stored state is now the user's: the open form follows it
    if (node && id === node.id) reset(r);
    void qc.invalidateQueries({ queryKey: qkp.all });
    void qc.invalidateQueries({ queryKey: ['infra', 'nodeCreds'] });
  };

  const element = !shown ? null : node && q.isLoading ? (
    <Loading />
  ) : node && q.error ? (
    <ErrorBox error={q.error} />
  ) : !supported ? null : (
    <NodeCredSection
      kind={HTTP_API}
      prefix="http"
      texts={{
        title: 'f0.cred.title',
        intro: 'f0.cred.intro',
        kindName: 'f0.cred.kindName',
        originNone: 'f0.cred.originNone',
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
          (old: { items: NodeCredentialState[] } | undefined) => ({
            items: [...(old?.items ?? []).filter((x) => x.kind !== HTTP_API), s],
          }),
        );
        // the user's own copy: the form follows the new stored state
        reset(s);
      }}
      fields={
        <HttpApiFields
          value={form}
          onChange={(f) => {
            setForm(f);
            setTouched(true);
          }}
          existing={existing}
        />
      }
      testDialog={(onClose) => (
        <HttpApiTestDialog
          open
          onClose={onClose}
          name={node?.name ?? ''}
          profileId={choice.mode === 'profile' ? (choice.profileId ?? undefined) : undefined}
          credentials={choice.mode === 'manual' ? httpFormToInput(form) : undefined}
          deviceId={type === 'devices' ? node?.id : undefined}
          storedSecretsUnused={
            choice.mode === 'manual' &&
            ((form.auth === 'basic' &&
              !!existing?.password_set &&
              !form.password &&
              !form.passwordClear) ||
              (form.auth === 'bearer' && !!existing?.token_set && !form.token && !form.tokenClear))
          }
          onPin={
            choice.mode === 'manual'
              ? (sha) => {
                  setForm({ ...form, pinned_sha256: sha });
                  setTouched(true);
                }
              : undefined
          }
        />
      )}
    />
  );
  return { node: element, valid, save };
}

/** A profile of the kind as the profile picker lists it. */
export type NodeProfileItem = {
  id: number;
  name: string;
  credentials: { credentials_unreadable?: boolean };
};

/**
 * The credential section of one node-table kind (`http_api`, [infra-S1] `vsphere`) in the group /
 * device form: mode inherit / profile / manual, copy from a profile, the manual fields and the test.
 */
export function NodeCredSection({
  kind,
  prefix,
  texts,
  profiles,
  type,
  node,
  state,
  base,
  choice,
  setChoice,
  manualActive,
  onCopied,
  fields,
  testDialog,
}: {
  kind: string;
  /** test id prefix (`http`, `vsphere`) */
  prefix: string;
  /** infra i18n keys */
  /** `originNone`: the section's own "In effect now" text with no credential (each kind has one) */
  texts: { title: string; intro: string; kindName: string; originNone: string };
  profiles: UseQueryResult<{ items: NodeProfileItem[] }>;
  type: NodeType;
  node: { id: number; name: string } | undefined;
  /** the live stored state: the "In effect" line and profile names follow it */
  state: NodeCredentialState | undefined;
  /** the stored state as the form was filled from it (useNodeCredInit): what "changed" means */
  base: NodeCredentialState | undefined;
  choice: NodeChoice;
  setChoice: (c: NodeChoice) => void;
  manualActive: boolean;
  onCopied: (s: NodeCredentialState) => void;
  /** the manual fields */
  fields: ReactNode;
  testDialog: (onClose: () => void) => ReactNode;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  const toast = useToast();
  const origin = useHttpOriginText(texts.originNone);
  const forGroup = type === 'groups';
  const kindName = ti(texts.kindName);
  const initialMode: CredentialMode = base?.mode ?? 'inherit';
  const savedManual = !!base?.has_saved_manual;
  const list = useMemo(() => profiles.data?.items ?? [], [profiles.data]);
  const selected = list.find((p) => p.id === choice.profileId);
  const [confirmInherit, setConfirmInherit] = useState(false);
  const [confirmCopy, setConfirmCopy] = useState(false);
  const [testing, setTesting] = useState(false);
  const copy = useMutation({
    mutationFn: () =>
      f0Api.copyNodeCredential(
        type,
        node!.id,
        kind,
        choice.profileId !== null ? { profile_id: choice.profileId } : {},
      ),
    onSuccess: (s) => {
      toast.push('success', t('credMode.copyDone', { profile: selected?.name ?? '' }));
      setConfirmCopy(false);
      onCopied(s);
    },
  });
  const pick = (m: CredentialMode) => {
    if (m === choice.mode) return;
    if (needsDiscardConfirm(initialMode, savedManual, !node, m)) return setConfirmInherit(true);
    setChoice({ ...choice, mode: m });
  };
  const fromProfileWithSaved = !!node && initialMode === 'profile' && savedManual;
  const label = t(forGroup ? 'credMode.groupLabel' : 'credMode.deviceLabel', { kind: kindName });
  return (
    <fieldset
      className="min-w-0 rounded-lg border border-line px-4 py-3.5"
      data-testid={prefix === 'http' ? 'http-api-section' : `${prefix}-section`}
    >
      <legend className="px-1 text-xs font-semibold text-ink-muted">{ti(texts.title)}</legend>
      <div className="space-y-3">
        <p className="m-0 text-xs text-ink-muted">{ti(texts.intro)}</p>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <ModeRadios
            label={label}
            value={choice.mode}
            onChange={pick}
            options={CREDENTIAL_MODES.map((m) => ({ value: m, label: t(`credMode.${m}`) }))}
            testId={`${prefix}-mode`}
          />
          {state && (
            <span className="min-w-0 text-xs text-ink-muted" data-testid={`${prefix}-origin`}>
              {t('credMode.inEffect')}: <bdi>{origin(state.effective)}</bdi>
            </span>
          )}
        </div>
        {choice.mode === 'inherit' && (
          <p className="m-0 text-xs text-ink-muted">
            {t(forGroup ? 'credMode.inheritHintGroup' : 'credMode.inheritHintDevice')}
          </p>
        )}
        {choice.mode === 'profile' && (
          <div className="space-y-2">
            <Field
              label={t('credMode.profileLabel')}
              required
              hint={
                choice.profileId === null ? (
                  <span className="text-status-down">{t('credMode.profileRequired')}</span>
                ) : (
                  t('credMode.profileHint')
                )
              }
            >
              <Select
                value={choice.profileId === null ? '' : String(choice.profileId)}
                onChange={(e) =>
                  setChoice({
                    ...choice,
                    profileId: e.target.value === '' ? null : Number(e.target.value),
                  })
                }
                aria-invalid={choice.profileId === null}
                data-testid={`${prefix}-profile`}
              >
                <option value="">{t('credMode.chooseProfile')}</option>
                {choice.profileId !== null && !selected && (
                  <option value={choice.profileId}>
                    {[state, base].find((x) => x?.profile_id === choice.profileId && x.profile_name)
                      ?.profile_name ?? `#${choice.profileId}`}
                  </option>
                )}
                {list.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                    {p.credentials.credentials_unreadable ? ` (${t('credMode.unreadable')})` : ''}
                  </option>
                ))}
              </Select>
            </Field>
            <ErrorBox error={profiles.error} />
            {profiles.isSuccess && list.length === 0 && (
              <p className="m-0 text-xs text-ink-muted">
                {t('credMode.noProfiles', { kind: kindName })}
              </p>
            )}
            {node && initialMode === 'manual' && (
              <Notice tone="neutral" className="text-[13px]">
                {t('credMode.keptNote')}
              </Notice>
            )}
            <Link
              to="/settings?tab=connectionProfiles"
              className="text-xs font-medium text-accent-ink hover:underline"
            >
              {t('credMode.manageProfiles')}
            </Link>
            {node ? (
              <div className="space-y-1">
                <Button
                  size="sm"
                  disabled={choice.profileId === null}
                  busy={copy.isPending}
                  onClick={() =>
                    copyNeedsConfirm(initialMode, savedManual)
                      ? setConfirmCopy(true)
                      : copy.mutate()
                  }
                  data-testid={`${prefix}-copy`}
                >
                  {t('credMode.copy')}
                </Button>
                <p className="m-0 text-xs text-ink-muted">{t('credMode.copyHint')}</p>
                {!confirmCopy && <ErrorBox error={copy.error} />}
              </div>
            ) : (
              <p className="m-0 text-xs text-ink-subtle">{t('credMode.newNodeCopyHint')}</p>
            )}
          </div>
        )}
        {choice.mode === 'manual' && (
          <div className="space-y-3">
            {fromProfileWithSaved && (
              <ModeRadios
                label={t('credMode.manual')}
                value={choice.restore ? 'restore' : 'new'}
                onChange={(v) => setChoice({ ...choice, restore: v === 'restore' })}
                options={[
                  { value: 'restore', label: t('credMode.restoreSaved') },
                  { value: 'new', label: t('credMode.enterNew') },
                ]}
                testId={`${prefix}-restore`}
              />
            )}
            {manualActive ? (
              fields
            ) : (
              <p className="m-0 text-xs text-ink-muted">{t('credMode.restoreHint')}</p>
            )}
          </div>
        )}
        {(choice.mode === 'manual'
          ? manualActive
          : choice.mode === 'profile' && choice.profileId !== null) && (
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" onClick={() => setTesting(true)} data-testid={`${prefix}-test`}>
              {t('profiles.test')}
            </Button>
            <span className="text-xs text-ink-muted">{t('profiles.testUnsavedHint')}</span>
          </div>
        )}
      </div>
      {testing && testDialog(() => setTesting(false))}
      <ConfirmDialog
        open={confirmInherit}
        title={t('credMode.inheritConfirmTitle')}
        message={t('credMode.inheritConfirm', { kind: kindName, name: node?.name ?? '' })}
        confirmLabel={t('credMode.inheritConfirmAction')}
        onConfirm={() => {
          setConfirmInherit(false);
          setChoice({ ...choice, mode: 'inherit' });
        }}
        onClose={() => setConfirmInherit(false)}
      />
      <ConfirmDialog
        open={confirmCopy}
        title={t('credMode.copyConfirmTitle')}
        message={t('credMode.copyConfirm', {
          kind: kindName,
          name: node?.name ?? '',
          profile: selected?.name ?? '',
        })}
        confirmLabel={t('credMode.copyConfirmAction')}
        onConfirm={() => copy.mutate()}
        onClose={() => setConfirmCopy(false)}
        busy={copy.isPending}
        error={copy.error}
      />
    </fieldset>
  );
}
