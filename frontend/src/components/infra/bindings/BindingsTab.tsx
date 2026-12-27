// [infra-F0] F0-F1: the Templates (bindings) tab of a server's device page: the bound service
// templates with their version badge, queries and state; bind (dry-run preview against the device,
// then apply, with the infra-kind question), update (preview, apply or skip), pause / resume, and
// unbind with the three choices of api.md § Unbind choices.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ApiError, isApiError } from '../../../api/client';
import { linksApi } from '../../../api/links';
import {
  infraApi,
  qkInfra,
  type Binding,
  type TemplateParam,
  type BindingPreview,
  type UnbindChoice,
} from '../../../api/infra';
import { qk } from '../../../api/endpoints';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { l10n } from '../../dash/widgetUtil';
import { RADIO } from '../../kit';
import { useToast } from '../../toast';
import {
  Button,
  Checkbox,
  Chip,
  Empty,
  ErrorBox,
  Field,
  Loading,
  Modal,
  Notice,
  Select,
} from '../../ui';
import { bindingHealth, useBindings } from '../server/ServerStrips';
import { BindPreview } from './BindPreview';
import {
  initialParamValues,
  ParamsForm,
  paramErrors,
  paramsBody,
  serverParamErrors,
  type ParamValues,
} from './ParamsForm';
import { VersionBadge } from './VersionBadge';
import { SupportText } from './SupportText';
import {
  initialVsphereChoice,
  VsphereBindBlock,
  vsphereBindBody,
  vsphereBindInvalid,
  type VsphereBindChoice,
} from './VsphereBindBlock';
import {
  initialStorageChoice,
  StorageBindBlock,
  storageBindBody,
  type StorageBindChoice,
} from './StorageBindBlock';
import { ParamsEditDialog } from './ParamsEditDialog';
import { CLUSTER_TEMPLATE } from '../../../api/infraClusters';
import {
  ClusterBindBlock,
  clusterBindBody,
  clusterBindInvalid,
  ClusterSeedPicker,
  initialClusterChoice,
  isSeedNotClusterNode,
  type ClusterBindChoice,
} from './ClusterBindBlock';
import { SetCapNotes } from './SetCapNotes';
import { hasKerberosShortHost, KerberosShortHostNotice } from '../credentials/KerberosHint';
import { exchangeApi, type ExchangeMemberItem } from '../../../api/infraExchange';
import { endpoints } from '../../../api/endpoints';
import { errorMessage } from '../../../lib/errors';
import {
  ExchangeBindBlock,
  exchangeBindInvalid,
  exchangeMembersBody,
  initialExchangeChoice,
  orgBoundDevice,
  OrgBoundNotice,
  type ExchangeBindChoice,
} from './ExchangeBindBlock';
import { initialSqlChoice, SqlBindBlock, sqlBindBody, type SqlBindChoice } from './SqlBindBlock';
import {
  SHAREPOINT_FARM_TEMPLATE,
  sharePointApi,
  type SharePointMemberItem,
} from '../../../api/infraSharePoint';
import {
  farmBoundDevice,
  FarmBoundNotice,
  initialSharePointMembers,
  initialSharePointSeed,
  SharePointBindBlock,
  sharePointBindBody,
  sharePointMembersBody,
  sharePointMembersInvalid,
  sharePointOwnError,
  SharePointSeedPicker,
  useSharePointParamExtras,
  type SharePointMembersChoice,
  type SharePointSeedChoice,
} from './SharePointBindBlock';
import {
  initialWinrmChoice,
  servicesOf,
  WINRM_SERVICES_PARAM,
  WinrmBindBlock,
  winrmBindBody,
  type WinrmBindChoice,
} from './WinrmBindBlock';

/** [infra-S3] IT.8.5a: the companion template a template's bind dialog offers beside it. */
export const COMPANION_OFFERS: Record<string, string> = {
  windows_app_generic: 'http_paths',
  // [infra-S6] the Exchange server's endpoint and certificate checks
  exchange_server: 'exchange_endpoints',
};
/** The offer's texts per companion (infra keys). */
const COMPANION_TEXT: Record<string, string> = { exchange_endpoints: 's6.companion' };

/**
 * [1.11 stage B] A bind through `POST /api/devices/{id}/template-links` (`bind` = the 1.10 bindings
 * body without `template_id`): its validation errors carry `["body","bind",…]`; read as the 1.10
 * `["body",…]` so the parameter form shows them where it always has.
 */
async function viaLink<R>(
  deviceId: number,
  body: { template_id: string } & Record<string, unknown>,
): Promise<R> {
  const { template_id, ...bind } = body;
  try {
    return (await linksApi.link<R>(deviceId, { template_id, bind })).result;
  } catch (e) {
    if (isApiError(e) && e.details)
      throw new ApiError(
        e.status,
        e.code,
        e.message,
        e.details.map((d) => {
          const loc = (d as { loc?: unknown[] }).loc;
          return Array.isArray(loc) && loc[0] === 'body' && loc[1] === 'bind'
            ? { ...d, loc: ['body', ...loc.slice(2)] }
            : d;
        }) as typeof e.details,
        e.netCause,
        e.netHints,
      );
    throw e;
  }
}

/** The messages of a `422` at `["body","companions",i,…]`. */
export function companionErrors(e: unknown): string[] {
  if (!isApiError(e) || !e.details) return [];
  return (e.details as { loc?: unknown[]; msg?: string }[])
    .filter((d) => Array.isArray(d.loc) && d.loc[0] === 'body' && d.loc[1] === 'companions')
    .map((d) => d.msg ?? e.message);
}

export function BindDialog({
  deviceId,
  onClose,
  initialTemplate = '',
  initialSeed = null,
  onApplied,
  viaLinks = false,
}: {
  deviceId: number;
  onClose: () => void;
  /** [infra-S4] opened from a node's banner: the cluster template and that node as seed */
  initialTemplate?: string;
  initialSeed?: number | null;
  /** called after a successful apply, before `onClose` */
  onApplied?: () => void;
  /** [1.11 stage B] link through `POST /api/devices/{id}/template-links` (the device's Templates dialog) */
  viaLinks?: boolean;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const toast = useToast();
  const qc = useQueryClient();
  const templates = useQuery({ queryKey: ['infra', 'templates'], queryFn: infraApi.templates });
  const options = (templates.data?.items ?? []).filter((t) => t.schema === 2);
  const [template, setTemplate] = useState(initialTemplate);
  const detail = useQuery({
    queryKey: ['infra', 'template', template],
    queryFn: () => infraApi.template(template),
    enabled: !!template,
  });
  const params = detail.data?.params ?? [];
  // the defaults of the template's parameters until the user edits them — derived in render, not set
  // in an effect, so a click right after the parameters arrive already sends the defaults
  const [edited, setEdited] = useState<{ template: string; v: ParamValues } | null>(null);
  const values: ParamValues =
    edited && edited.template === template ? edited.v : initialParamValues(params);
  const setValues = (v: ParamValues) => setEdited({ template, v });
  const [preview, setPreview] = useState<BindingPreview | null>(null);
  const [kind, setKind] = useState<'change' | 'keep'>('change');
  // [infra-S1] the vSphere block's choices (reset with every preview) and the 409 privileges_changed note
  const [vs, setVs] = useState<VsphereBindChoice>(initialVsphereChoice(null));
  // [infra-S2] the storage block's choice (reset with every preview)
  const [sto, setSto] = useState<StorageBindChoice>(initialStorageChoice());
  // [infra-S3] the WinRM block's choice (reset with every preview)
  const [win, setWin] = useState<WinrmBindChoice>(initialWinrmChoice());
  // [infra-S5] the SQL Server block's choice (reset with every preview)
  const [sql, setSql] = useState<SqlBindChoice>(initialSqlChoice());
  // [infra-S6] the Exchange servers' choices (reset with every preview); new devices go to the
  // organisation device's own group
  const [ex, setEx] = useState<ExchangeBindChoice>({});
  const orgDevice = useQuery({
    queryKey: qk.device(deviceId),
    queryFn: () => endpoints.device(deviceId),
  });
  const { t } = useTranslation();
  const [privChanged, setPrivChanged] = useState(false);
  // [infra-S4] the cluster block: the seed node before the dry run, the node choice after it
  const isCluster = template === CLUSTER_TEMPLATE;
  const [cl, setCl] = useState<ClusterBindChoice>(initialClusterChoice(initialSeed));
  // [infra-S7] the SharePoint farm: the seed and names before the dry run, the members after it
  const isSharePoint = template === SHAREPOINT_FARM_TEMPLATE;
  const [spSeed, setSpSeed] = useState<SharePointSeedChoice>(initialSharePointSeed());
  const [spm, setSpm] = useState<SharePointMembersChoice>({});
  const spExtras = useSharePointParamExtras(isSharePoint);
  // [infra-S3] IT.8.5a: the companion offer ("also check web addresses on this server")
  const companionId = COMPANION_OFFERS[template];
  const companionListed =
    !!companionId && (templates.data?.items ?? []).some((t) => t.id === companionId);
  const [withCompanion, setWithCompanion] = useState(false);
  const companion = useQuery({
    queryKey: ['infra', 'template', companionId ?? ''],
    queryFn: () => infraApi.template(companionId!),
    enabled: companionListed && withCompanion,
  });
  const cParams = companion.data?.params ?? [];
  const [cEdited, setCEdited] = useState<ParamValues | null>(null);
  const cValues = cEdited ?? initialParamValues(cParams);
  const companionOn = companionListed && withCompanion && !!companion.data;
  // The request bodies are built by the click handlers from what is on screen and passed to
  // `mutate`: `useMutation` takes a new `mutationFn` only in a passive effect, so a `mutationFn`
  // reading state could send the previous render's (e.g. Apply right after the preview arrived).
  type BindBody = Parameters<typeof infraApi.createBinding>[1];
  // [infra-S3] IT.8.5a: the companions go with the dry run too (0654ed3) and so with the apply
  const body = () => ({
    template_id: template,
    params: paramsBody(params, values),
    ...(companionOn
      ? { companions: [{ template_id: companionId!, params: paramsBody(cParams, cValues) }] }
      : {}),
    // [infra-S4] the dry run reads the cluster through the seed only
    ...(isCluster ? { cluster: clusterBindBody(cl, null) } : {}),
    // [infra-S7] the farm is read through the seed (its stored identity or one live read)
    ...(isSharePoint && spSeed.seedDeviceId !== null
      ? { sharepoint: sharePointBindBody(spSeed) }
      : {}),
  });
  const dry = useMutation({
    mutationFn: (b: Parameters<typeof infraApi.previewBinding>[1]) =>
      viaLinks
        ? viaLink<BindingPreview>(deviceId, { ...b, dry_run: true })
        : infraApi.previewBinding(deviceId, b),
    onSuccess: (p) => {
      setPreview(p);
      setVs(initialVsphereChoice(p.vsphere));
      setSto(initialStorageChoice());
      setWin(initialWinrmChoice());
      setSql(initialSqlChoice());
      setEx(initialExchangeChoice(p.exchange));
      setCl((c) => ({ ...c, overrides: {} }));
      setSpm(initialSharePointMembers(p.sharepoint?.servers));
    },
  });
  type ApplyBody = BindBody & {
    members?: ExchangeMemberItem[];
    spMembers?: SharePointMemberItem[];
    /** [infra-S7] the typed names the preview was built with (sent with the members, ee1cc71) */
    spAddByName?: string[];
  };
  const applyBody = (p: BindingPreview): ApplyBody => ({
    ...body(),
    // api.md: `infra_kind` = the answer to `infra_kind_change`; omitted = unchanged (the "keep" answer)
    ...(p.infra_kind_change && kind === 'change' ? { infra_kind: p.infra_kind_change.to } : {}),
    ...(p.vsphere ? { vsphere: vsphereBindBody(p.vsphere, vs) } : {}),
    ...(p.storage ? { storage: storageBindBody(p.storage, sto) } : {}),
    ...(p.winrm ? { winrm: winrmBindBody(p.winrm, win) } : {}),
    ...(p.sql ? { sql: sqlBindBody(p.sql, sql) } : {}),
    // [infra-S4] the seed and, when confirmed now, the node choice
    ...(isCluster ? { cluster: clusterBindBody(cl, p.cluster) } : {}),
    // [infra-S6] the member confirm that follows the binding (not part of the binding's body)
    ...(p.exchange?.servers.length
      ? { members: exchangeMembersBody(p.exchange, ex, orgDevice.data?.group_id ?? null) }
      : {}),
    // [infra-S7] the farm's member confirm, after the binding (new devices: the farm device's group)
    ...(p.sharepoint?.servers.length
      ? {
          spMembers: sharePointMembersBody(
            p.sharepoint.servers,
            spm,
            orgDevice.data?.group_id ?? null,
          ),
          spAddByName: spSeed.addByName,
        }
      : {}),
  });
  // [infra-S6] [infra-S7] a member created after the binding goes to the organisation / farm
  // device's group, read by `orgDevice`: until it has answered the members would carry no group_id
  // (the server would pick another group), so Apply waits for it
  const membersGroupPending = (p: BindingPreview) =>
    !orgDevice.data &&
    ((!!p.exchange?.servers.length &&
      exchangeMembersBody(p.exchange, ex, null).some((i) => i.action === 'create')) ||
      (!!p.sharepoint?.servers.length &&
        sharePointMembersBody(p.sharepoint.servers, spm, null).some((i) => i.action === 'create')));
  const apply = useMutation({
    // [infra-S6] the members confirm goes right after the organisation's binding is created; a
    // refusal there keeps the binding (said in a toast: the organisation card can confirm again)
    // (the items are built by the click with the body: `members`, never sent with the binding)
    mutationFn: async ({ members, spMembers, spAddByName, ...b }: ApplyBody) => {
      const created = viaLinks
        ? await viaLink<Binding>(deviceId, { ...b, dry_run: false })
        : await infraApi.createBinding(deviceId, b);
      if (members?.length) {
        try {
          await exchangeApi.members(created.id, members);
        } catch (e) {
          toast.push('error', ti('s6.bind.membersFailed', { reason: errorMessage(t, e) }));
        }
      }
      if (spMembers?.length) {
        try {
          await sharePointApi.members(created.id, spMembers, spAddByName);
        } catch (e) {
          toast.push('error', ti('s7.bind.membersFailed', { reason: errorMessage(t, e) }));
        }
      }
      return created;
    },
    onError: (e, b) => {
      // [infra-S1] [infra-S2] the account's privileges changed since the preview: read it again, accept again
      if (isApiError(e) && e.code === 'privileges_changed') {
        setPrivChanged(true);
        dry.mutate({
          template_id: b.template_id,
          params: b.params,
          ...(b.companions ? { companions: b.companions } : {}),
          ...(b.cluster ? { cluster: { seed_device_id: b.cluster.seed_device_id } } : {}),
        });
      }
    },
    onSuccess: (created) => {
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(deviceId) });
      void qc.invalidateQueries({ queryKey: ['links'] });
      void qc.invalidateQueries({ queryKey: qk.device(deviceId) });
      // [1.11 stage D] the first schema-2 link puts infrastructure in use (the binding-only types)
      void qc.invalidateQueries({ queryKey: qk.sensorTypes });
      void qc.invalidateQueries({ queryKey: ['devices', 'sections', deviceId] });
      toast.push('success', ti('f0.bind.applied'));
      // [infra-S3] Kerberos and a short device name: said again after the apply (never blocking)
      if (hasKerberosShortHost(created))
        toast.push('info', ti('krb.shortHostToast', { host: orgDevice.data?.host ?? '' }));
      onApplied?.();
      onClose();
    },
  });
  const serverErrors = { ...serverParamErrors(dry.error), ...serverParamErrors(apply.error) };
  const invalid =
    Object.keys(paramErrors(params, values, undefined, spExtras)).length > 0 ||
    (companionOn && Object.keys(paramErrors(cParams, cValues)).length > 0);
  const kc = preview?.infra_kind_change;
  const kindName = (k: string | null) => (k ? ti(`f0.kind.${k}`) : ti('f0.kindNone'));
  const errorOf = (e: unknown) =>
    farmBoundDevice(e) !== null ? (
      <FarmBoundNotice deviceId={farmBoundDevice(e)!} />
    ) : (isApiError(e) && e.code === 'privileges_changed') ||
      isSeedNotClusterNode(e) ||
      sharePointOwnError(e) ? null : orgBoundDevice(e) !== null ? (
      <OrgBoundNotice deviceId={orgBoundDevice(e)!} />
    ) : isApiError(e) && e.code === 'binding_exists' ? (
      <ErrorBox error={new Error(ti('f0.bind.exists'))} />
    ) : Object.keys(serverParamErrors(e)).length ? null : (
      <ErrorBox error={e} />
    );
  return (
    <Modal
      open
      wide
      title={ti('f0.bind.title')}
      onClose={onClose}
      testId="bind-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          {!preview ? (
            <Button
              variant="primary"
              disabled={
                !template ||
                !detail.data ||
                invalid ||
                (isCluster && cl.seedDeviceId === null) ||
                (isSharePoint && spSeed.seedDeviceId === null)
              }
              busy={dry.isPending}
              onClick={() => dry.mutate(body())}
              data-testid="bind-preview-run"
            >
              {ti('f0.bind.preview')}
            </Button>
          ) : (
            <Button
              variant="primary"
              busy={apply.isPending || dry.isPending}
              disabled={
                vsphereBindInvalid(preview.vsphere, vs) ||
                invalid ||
                (isCluster && clusterBindInvalid(cl, preview.cluster)) ||
                exchangeBindInvalid(preview.exchange, ex) ||
                sharePointMembersInvalid(preview.sharepoint, spm) ||
                membersGroupPending(preview)
              }
              onClick={() => apply.mutate(applyBody(preview))}
              data-testid="bind-apply"
            >
              {ti('f0.bind.apply')}
            </Button>
          )}
        </>
      }
    >
      <div className="grid gap-4">
        <Field label={ti('f0.bind.template')}>
          <Select
            data-testid="bind-template"
            value={template}
            onChange={(e) => {
              setTemplate(e.target.value);
              setEdited(null);
              setWithCompanion(false);
              setCEdited(null);
              setPreview(null);
              setPrivChanged(false);
              setSpSeed(initialSharePointSeed());
              dry.reset();
            }}
          >
            <option value="">{ti('f0.bind.choose')}</option>
            {options.map((t) => (
              <option key={t.id} value={t.id}>
                {typeof t.name === 'string' ? t.name : l10n(t.name, i18n.language)}
              </option>
            ))}
          </Select>
        </Field>
        {detail.isLoading && <Loading />}
        <ErrorBox error={detail.error} />
        <ParamsForm
          params={params}
          values={values}
          serverErrors={serverErrors}
          error={apply.error ?? dry.error}
          extras={spExtras}
          onChange={(v) => {
            setValues(v);
            setPreview(null);
            setPrivChanged(false);
          }}
        />
        {isSharePoint && (
          <SharePointSeedPicker
            value={spSeed}
            onChange={(c) => {
              setSpSeed(c);
              setPreview(null);
              dry.reset();
            }}
            error={dry.error}
          />
        )}
        {isCluster && (
          <ClusterSeedPicker
            value={cl.seedDeviceId}
            onChange={(id) => {
              setCl({ ...cl, seedDeviceId: id, overrides: {} });
              setPreview(null);
              dry.reset();
            }}
            error={dry.error}
          />
        )}
        {dry.isPending && <p className="m-0 text-sm text-ink-muted">{ti('f0.bind.previewing')}</p>}
        {errorOf(dry.error)}
        {preview && <BindPreview p={preview} tpl={detail.data} />}
        {preview && hasKerberosShortHost(preview) && (
          <KerberosShortHostNotice host={orgDevice.data?.host ?? null} />
        )}
        {/* [infra-S3] IT.8.5a: each companion's own preview, in request order */}
        {preview?.companions?.map((c, i) => (
          <section
            key={`${c.template_id}-${i}`}
            className="grid gap-2"
            data-testid="bind-companion-preview"
            data-template={c.template_id}
          >
            <h3 className="m-0 text-[15px] font-semibold">
              {ti('s3.companion.previewTitle', {
                name:
                  c.template_id === companionId && companion.data
                    ? l10n(companion.data.name, i18n.language)
                    : c.template_id,
              })}
            </h3>
            <BindPreview p={c} tpl={c.template_id === companionId ? companion.data : undefined} />
          </section>
        ))}
        {preview?.vsphere && (
          <VsphereBindBlock
            preview={preview.vsphere}
            value={vs}
            onChange={setVs}
            privilegesChanged={privChanged}
          />
        )}
        {preview?.cluster && (
          <ClusterBindBlock
            preview={preview.cluster}
            versionStatus={preview.version_status}
            support={preview.support}
            value={cl}
            onChange={setCl}
          />
        )}
        {preview?.storage && (
          <StorageBindBlock
            preview={preview.storage}
            versionStatus={preview.version_status}
            support={preview.support}
            value={sto}
            onChange={setSto}
            privilegesChanged={privChanged}
          />
        )}
        {preview?.winrm && (
          <WinrmBindBlock
            preview={preview.winrm}
            setNames={Object.fromEntries((preview.sets ?? []).map((x) => [x.set, x.name]))}
            versionStatus={preview.version_status}
            support={preview.support}
            value={win}
            onChange={setWin}
            privilegesChanged={privChanged}
            // [infra-S3] the picked names become the `services` parameter; the preview stays (the
            // picker reads the dry run's live list) and the apply body takes them through `params`
            {...(params.some((x) => x.key === WINRM_SERVICES_PARAM)
              ? {
                  services: servicesOf(values[WINRM_SERVICES_PARAM] ?? ''),
                  onServices: (names: string[]) =>
                    setValues({ ...values, [WINRM_SERVICES_PARAM]: names.join('\n') }),
                }
              : {})}
          />
        )}
        {preview?.sql && (
          <SqlBindBlock
            preview={preview.sql}
            versionStatus={preview.version_status}
            support={preview.support}
            value={sql}
            onChange={setSql}
            privilegesChanged={privChanged}
          />
        )}
        {preview?.exchange && (
          <ExchangeBindBlock preview={preview.exchange} value={ex} onChange={setEx} />
        )}
        {preview?.sharepoint && (
          <SharePointBindBlock preview={preview.sharepoint} value={spm} onChange={setSpm} />
        )}
        {companionListed && (
          <section
            className="grid gap-2 rounded-xl border border-line p-4"
            data-testid="bind-companion"
          >
            <Checkbox
              label={ti(`${COMPANION_TEXT[companionId!] ?? 's3.companion'}.offer`)}
              checked={withCompanion}
              onChange={(v) => {
                setWithCompanion(v);
                setCEdited(null);
                setPreview(null);
              }}
            />
            <p className="m-0 text-xs text-ink-muted">
              {ti(`${COMPANION_TEXT[companionId!] ?? 's3.companion'}.hint`)}
            </p>
            {withCompanion && companion.isLoading && <Loading />}
            <ErrorBox error={companion.error} />
            {withCompanion && companion.data && (
              <ParamsForm
                params={cParams}
                values={cValues}
                serverErrors={{}}
                onChange={(v) => {
                  setCEdited(v);
                  setPreview(null);
                }}
              />
            )}
            {companionErrors(apply.error ?? dry.error).length > 0 && (
              <ul
                className="m-0 grid list-none gap-0.5 p-0 text-xs text-status-down"
                data-testid="bind-companion-errors"
              >
                {companionErrors(apply.error ?? dry.error).map((m, i) => (
                  <li key={i}>
                    <bdi dir="auto">{m}</bdi>
                  </li>
                ))}
              </ul>
            )}
          </section>
        )}
        {kc && (
          <div
            role="radiogroup"
            aria-describedby="kind-help"
            className="grid gap-1.5 text-[14.5px]"
            data-testid="bind-kind"
          >
            <b>{ti('f0.bind.kindChange', { to: kindName(kc.to) })}</b>
            <p id="kind-help" className="m-0 text-[13px] text-ink-muted">
              {ti('f0.bind.kindHelp', { from: kindName(kc.from) })}
            </p>
            {(['change', 'keep'] as const).map((c) => (
              <label key={c} className="flex items-center gap-2">
                <input
                  type="radio"
                  className={RADIO}
                  name="kind"
                  checked={kind === c}
                  onChange={() => setKind(c)}
                />
                {c === 'change'
                  ? ti('f0.bind.kindTo', { to: kindName(kc.to) })
                  : ti('f0.bind.kindKeepAs', { from: kindName(kc.from) })}
              </label>
            ))}
          </div>
        )}
        {errorOf(apply.error)}
      </div>
    </Modal>
  );
}

function UpgradeDialog({ b, onClose }: { b: Binding; onClose: () => void }) {
  const ti = useInfraT();
  const toast = useToast();
  const qc = useQueryClient();
  const [takeNew, setTakeNew] = useState(false);
  const pv = useQuery({
    queryKey: qkInfra.upgrade(b.id),
    queryFn: () => infraApi.upgradePreview(b.id),
    retry: false,
  });
  // IT-X8: new params get the bind dialog's typed fields; a changed definition re-asks the value
  // (the registry's template is the new version: its definition gives the field for a changed key)
  const tpl = useQuery({
    queryKey: ['infra', 'template', b.template_id],
    queryFn: () => infraApi.template(b.template_id),
    enabled: !!pv.data?.params_changed?.length,
  });
  const added: TemplateParam[] = (pv.data?.params_added ?? []).map((x) => ({
    ...x,
    default: x.default ?? undefined,
    // a field the user must fill is the "needs_value" one
    required: x.needs_value,
  }));
  const changed: TemplateParam[] = (pv.data?.params_changed ?? [])
    .map((c) => tpl.data?.params?.find((x) => x.key === c.key))
    .filter((x): x is TemplateParam => !!x)
    .map((x) => ({ ...x, default: b.params[x.key] ?? x.default }));
  const fields = [...added, ...changed];
  // the fields' defaults until the user edits them (derived in render: see the bind dialog)
  const fieldsKey = fields.map((f) => f.key).join(',');
  const [edited, setEdited] = useState<{ key: string; v: ParamValues } | null>(null);
  const values: ParamValues =
    edited && edited.key === fieldsKey ? edited.v : initialParamValues(fields);
  const setValues = (v: ParamValues) => setEdited({ key: fieldsKey, v });
  const invalid = Object.keys(paramErrors(fields, values)).length > 0;
  const done = () => {
    void qc.invalidateQueries({ queryKey: qkInfra.bindings(b.device_id) });
    onClose();
  };
  // bodies built by the click handlers from the preview on screen (it arrives asynchronously)
  const apply = useMutation({
    mutationFn: (body: Parameters<typeof infraApi.upgrade>[1]) => infraApi.upgrade(b.id, body),
    onSuccess: () => {
      toast.push('success', ti('f0.upg.done'));
      done();
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'upgrade_stale') void pv.refetch();
    },
  });
  const skip = useMutation({
    mutationFn: (toVersion: number) => infraApi.skipUpgrade(b.id, toVersion),
    onSuccess: done,
  });
  const p = pv.data;
  const list = (label: string, items: string[]) =>
    items.length > 0 && (
      <p className="m-0 text-[13.5px]">
        {label}: <bdi dir="ltr">{items.join(', ')}</bdi>
      </p>
    );
  return (
    <Modal
      open
      wide
      title={ti('f0.upg.title')}
      onClose={onClose}
      testId="upgrade-dialog"
      footer={
        <>
          <Button
            onClick={() => p && skip.mutate(p.to_version)}
            disabled={!p}
            busy={skip.isPending}
            data-testid="upgrade-skip"
          >
            {ti('f0.upg.skip')}
          </Button>
          <Button
            variant="primary"
            disabled={!p || invalid}
            busy={apply.isPending}
            onClick={() =>
              p &&
              apply.mutate({
                to_version: p.to_version,
                digest: p.digest,
                take_new_defaults: takeNew,
                ...(fields.length ? { params: paramsBody(fields, values) } : {}),
              })
            }
            data-testid="upgrade-apply"
          >
            {ti('f0.upg.apply')}
          </Button>
        </>
      }
    >
      {pv.isLoading ? (
        <Loading />
      ) : isApiError(pv.error) && pv.error.status === 404 ? (
        // the architect: 404 = no newer version (any more)
        <Notice tone="info">{ti('f0.upg.none')}</Notice>
      ) : pv.error ? (
        <ErrorBox error={pv.error} />
      ) : p ? (
        <div className="grid gap-2" data-testid="upgrade-preview">
          <p className="m-0 font-medium">
            {ti('f0.upg.from', { from: p.from_version, to: p.to_version })}
          </p>
          {(['added', 'removed', 'changed'] as const).map((c) =>
            list(
              ti(`f0.upg.${c}`),
              p.queries_changed.filter((q) => q.change === c).map((q) => q.id),
            ),
          )}
          {list(ti('f0.upg.sensorsAdded'), p.sensors_added)}
          {list(ti('f0.upg.sensorsUnfed'), p.sensors_unfed)}
          {p.thresholds_changed.length > 0 && (
            <section>
              <h3 className="m-0 text-[13px] font-semibold text-ink-muted">
                {ti('f0.upg.thresholds')}
              </h3>
              <ul className="m-0 list-none p-0 text-[13.5px]">
                {p.thresholds_changed.map((t, i) => (
                  <li key={i} data-testid="threshold-change">
                    <bdi dir="ltr">
                      {t.sensor} · {t.channel}: {JSON.stringify(t.from)} → {JSON.stringify(t.to)}
                    </bdi>
                    {t.user_edited && (
                      <span className="ms-1 text-status-warning">({ti('f0.upg.edited')})</span>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {p.thresholds_changed.some((t) => t.user_edited) && (
            <Checkbox label={ti('f0.upg.takeNew')} checked={takeNew} onChange={setTakeNew} />
          )}
          {!!p.params_removed?.length && (
            <section data-testid="upgrade-params-removed">
              <h3 className="m-0 text-[13px] font-semibold text-ink-muted">
                {ti('f0.upg.paramsRemoved')}
              </h3>
              <ul className="m-0 list-none p-0 text-[13.5px]">
                {p.params_removed.map((r) => (
                  <li key={r.key}>
                    {ti('f0.upg.paramDropped', { key: '' })}
                    <bdi dir="ltr" className="font-medium">
                      {r.key} = {Array.isArray(r.value) ? r.value.join(', ') : String(r.value)}
                    </bdi>
                  </li>
                ))}
              </ul>
            </section>
          )}
          {!!p.params_changed?.length && (
            <ul className="m-0 list-none p-0 text-[13.5px]" data-testid="upgrade-params-changed">
              {p.params_changed.map((c) => (
                <li key={c.key}>
                  {ti('f0.upg.paramChanged', { key: '' })}
                  <bdi dir="ltr" className="font-medium">
                    {c.key}
                  </bdi>
                  : <bdi dir="auto">{c.change}</bdi>
                </li>
              ))}
            </ul>
          )}
          {fields.length > 0 && (
            <div data-testid="upgrade-params">
              <p className="m-0 mb-2 text-[13.5px]">{ti('f0.upg.paramsIntro')}</p>
              <ParamsForm
                params={fields}
                values={values}
                onChange={setValues}
                serverErrors={serverParamErrors(apply.error)}
              />
            </div>
          )}
          {isApiError(apply.error) && apply.error.code === 'upgrade_stale' ? (
            <ErrorBox error={new Error(ti('f0.upg.stale'))} />
          ) : Object.keys(serverParamErrors(apply.error)).length ? null : (
            <ErrorBox error={apply.error ?? skip.error} />
          )}
        </div>
      ) : null}
    </Modal>
  );
}

function UnbindDialog({ b, onClose }: { b: Binding; onClose: () => void }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const qc = useQueryClient();
  const [choice, setChoice] = useState<UnbindChoice>('keep');
  const del = useMutation({
    mutationFn: () => infraApi.unbind(b.id, choice),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(b.device_id) });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
      onClose();
    },
  });
  return (
    <Modal
      open
      title={ti('f0.unbind.title', { name: l10n(b.template_name, i18n.language) })}
      onClose={onClose}
      testId="unbind-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={del.isPending}
            onClick={() => del.mutate()}
            data-testid="unbind-confirm"
          >
            {ti('f0.unbind.confirm')}
          </Button>
        </>
      }
    >
      <div className="grid gap-2 text-[14.5px]" role="radiogroup">
        <p className="m-0 text-sm">{ti('f0.unbind.body', { count: b.sensor_count })}</p>
        {(['keep', 'pause', 'delete'] as const).map((c) => (
          <label key={c} className="flex items-center gap-2">
            <input
              type="radio"
              className={RADIO}
              name="unbind"
              checked={choice === c}
              onChange={() => setChoice(c)}
              data-choice={c}
            />
            <span className={c === 'delete' ? 'text-status-down' : undefined}>
              {ti(`f0.unbind.${c}`)}
            </span>
          </label>
        ))}
        <ErrorBox error={del.error} />
      </div>
    </Modal>
  );
}

/**
 * [1.11 stage B] One bound service template: its version badge, health, queries and state, and (admin)
 * update / re-check version / parameters / pause-resume. The device's Templates tab shows it inside the
 * link's card (the unlink with preview is the card's own); `onUnbind` adds the 1.10 unbind button.
 */
export function BindingControls({
  x,
  deviceId,
  onUnbind,
}: {
  x: Binding;
  deviceId: number;
  onUnbind?: () => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const [upgrading, setUpgrading] = useState(false);
  // [infra-S3] IT.8.5a: change the parameters (lists of objects; removed items → the choice)
  const [editing, setEditing] = useState(false);
  const state = useMutation({
    mutationFn: (b: Binding) =>
      infraApi.patchBinding(b.id, { state: b.state === 'active' ? 'paused' : 'active' }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(deviceId) });
      void qc.invalidateQueries({ queryKey: ['links', 'links', deviceId] });
      // [1.11 stage D] a state change ends an upgrade hold
      void qc.invalidateQueries({ queryKey: ['devices', 'sections', deviceId] });
    },
  });
  // [infra-S6] QA8: "Re-check version" (POST /api/bindings/{id}/probe-version), a short result toast
  const toast = useToast();
  const { t } = useTranslation();
  const probe = useMutation({
    mutationFn: (b: Binding) => infraApi.probeVersion(b.id),
    onSuccess: (nb) => {
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(deviceId) });
      const status = ti(`f0.version.${nb.version_status ?? 'unknown'}`);
      toast.push(
        'success',
        nb.detected_version
          ? ti('f0.probe.done', { version: nb.detected_version, status })
          : ti('f0.probe.doneNone'),
      );
    },
    onError: (e) => toast.push('error', ti('f0.probe.failed', { reason: errorMessage(t, e) })),
  });
  const h = bindingHealth(x);
  return (
    <>
      <ErrorBox error={state.error} />
      <div className="flex flex-wrap items-center gap-2">
        <b dir="auto">{l10n(x.template_name, i18n.language)}</b>
        <span className="text-[13px] text-ink-muted">v{x.template_version}</span>
        {x.instance_key && (
          <bdi dir="ltr" className="text-[13px] text-ink-muted">
            {x.instance_key}
          </bdi>
        )}
        <VersionBadge status={x.version_status} phase={x.support?.phase} />
        <SupportText support={x.support} />
        <Chip>{ti(`f0.bind.state.${x.state}`)}</Chip>
        {/* [infra-S6] f6edc6b: a new binding queued for, or in, its first version check and collection */}
        {x.first_run && (
          <Chip
            tone={x.first_run === 'running' ? 'accent' : 'neutral'}
            className={
              x.first_run === 'waiting' ? '!bg-status-unknown-soft !text-status-unknown' : undefined
            }
          >
            <span data-testid="binding-first-run" data-state={x.first_run}>
              <span aria-hidden="true">{x.first_run === 'running' ? '◐' : '○'}</span>{' '}
              {ti(`f0.bind.firstRun.${x.first_run}`)}
            </span>
          </Chip>
        )}
        <span className="text-[13px] text-ink-muted">{ti(`f0.health.${h.reason}`)}</span>
        <span className="text-[13px] text-ink-muted">
          {ti('f0.bind.sensorCount', { count: x.sensor_count })}
        </span>
        {x.upgrade_available !== null && (
          <Chip tone="accent">{ti('f0.upg.available', { version: x.upgrade_available })}</Chip>
        )}
      </div>
      {x.state === 'paused' && x.paused_reason === 'area_switch_removed' ? (
        // [1.11 stage D] paused by the upgrade (its area switch was removed): "Resume" below ends it
        <p className="m-0 text-[13px] text-status-warning" data-testid="binding-held">
          <span aria-hidden="true">▲ </span>
          {t('links.hold.bindingNote')}
        </p>
      ) : (
        x.state === 'paused' && (
          <p className="m-0 text-[13px] text-ink-muted" data-testid="binding-paused-note">
            {ti('f0.bind.pausedNote')}
          </p>
        )
      )}
      {/* [infra-S5] a cap that bit, with the setting to raise (one request per row, when seen) */}
      <SetCapNotes bindingId={x.id} enabled={x.set_count > 0} />
      <ul className="m-0 flex list-none flex-wrap gap-x-4 gap-y-1 p-0 text-[13px]">
        {x.queries.map((q) => (
          <li key={q.id} data-testid="binding-query" data-status={q.last_status ?? 'none'}>
            <bdi dir="ltr">{q.id}</bdi>: {ti(`f0.health.${q.last_status ?? 'none'}`)}
          </li>
        ))}
      </ul>
      {isAdmin && (
        <div className="flex flex-wrap gap-2">
          {x.upgrade_available !== null && (
            <Button size="sm" onClick={() => setUpgrading(true)} data-testid="upgrade-open">
              {ti('f0.upg.open')}
            </Button>
          )}
          <Button
            size="sm"
            busy={probe.isPending}
            onClick={() => probe.mutate(x)}
            data-testid="probe-version"
          >
            {ti('f0.probe.open')}
          </Button>
          <Button size="sm" onClick={() => setEditing(true)} data-testid="params-edit-open">
            {ti('s3.olist.editOpen')}
          </Button>
          <Button size="sm" onClick={() => state.mutate(x)}>
            {x.state === 'active' ? ti('f0.bind.pause') : ti('f0.bind.resume')}
          </Button>
          {onUnbind && (
            <Button size="sm" variant="danger" onClick={onUnbind} data-testid="unbind-open">
              {ti('f0.unbind.open')}
            </Button>
          )}
        </div>
      )}
      {upgrading && <UpgradeDialog b={x} onClose={() => setUpgrading(false)} />}
      {editing && <ParamsEditDialog b={x} onClose={() => setEditing(false)} />}
    </>
  );
}

export function BindingsTab({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const b = useBindings(deviceId);
  const [binding, setBinding] = useState(false);
  const [unbinding, setUnbinding] = useState<Binding | null>(null);
  if (b.isLoading) return <Loading />;
  const items = b.data?.items ?? [];
  return (
    <div className="grid gap-3" data-testid="bindings-tab">
      <ErrorBox error={b.error} />
      {isAdmin && (
        <div>
          <Button variant="primary" onClick={() => setBinding(true)} data-testid="bind-open">
            {ti('f0.bind.add')}
          </Button>
        </div>
      )}
      {!items.length && <Empty>{ti('f0.bind.none')}</Empty>}
      <ul className="m-0 grid list-none gap-2 p-0">
        {items.map((x) => (
          <li
            key={x.id}
            className="grid gap-2 rounded-xl bg-surface p-4 shadow-card"
            data-testid="binding-row"
          >
            <BindingControls x={x} deviceId={deviceId} onUnbind={() => setUnbinding(x)} />
          </li>
        ))}
      </ul>
      {binding && <BindDialog deviceId={deviceId} onClose={() => setBinding(false)} />}
      {unbinding && <UnbindDialog b={unbinding} onClose={() => setUnbinding(null)} />}
    </div>
  );
}
