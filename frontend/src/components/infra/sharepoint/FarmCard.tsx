// [infra-S7] S7-F2: the SharePoint farm card on the farm (service) device's page (api.md § [infra-S7]
// `SharePointFarm`, `/api/infra/sharepoint/{binding_id}/…`; architecture § IT.12.10). Version and
// support (the lowest member build decides), the SE build's release month and the 12-month note
// (owner item 37: shown only, no status), the builds with "mixed" (item 38: shown only), the
// members (role, version, collection, removed) with the member notices and — admins — the member
// confirm (stored rows, the shared editor) and removing a membership (never the device); the web
// applications (status with word and glyph, ms, health score, TLS, the members failing), the
// certificates, the linked SQL instances ("binding missing"), the content databases (count,
// largest, over the size settings, "N hidden" for rows the reader cannot see — never names), the
// problem counts and the member-check cap. Every limit names its setting. Viewers see no actions.
// Nothing is requested while `infra_applications` is OFF.
import { useState } from 'react';
import {
  keepPreviousData,
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { endpoints, qk } from '../../../api/endpoints';
import { infraApi, qkInfra } from '../../../api/infra';
import {
  SHAREPOINT_FARM_TEMPLATE,
  SHAREPOINT_FEATURE,
  SP_SETTING,
  qkSharePoint,
  sharePointApi,
  type SharePointFarm,
  type SharePointMemberItem,
  type SharePointWebApp,
} from '../../../api/infraSharePoint';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { StatusBadge, StatusGlyph } from '../../Status';
import { useToast } from '../../toast';
import { Button, Card, cx, ErrorBox, Loading, Modal, Notice } from '../../ui';
import {
  AddByNameField,
  initialSharePointMembers,
  productName,
  SettingName,
  SharePointMembersEditor,
  sharePointMembersBody,
  useSharePointSettings,
  type SharePointMembersChoice,
} from '../bindings/SharePointBindBlock';
import { membersInvalid } from '../bindings/MembersEditor';
import { SupportText } from '../bindings/SupportText';
import { VersionBadge } from '../bindings/VersionBadge';
import { NetCause } from '../../NetCause';

/** The device's `sharepoint_farm` binding ids (none while the feature is OFF: no request). */
export function useSharePointBindingIds(deviceId: number): number[] {
  const on = useInfraFeature(SHAREPOINT_FEATURE).on;
  const b = useQuery({
    queryKey: qkInfra.bindings(deviceId),
    queryFn: () => infraApi.bindings(deviceId),
    enabled: on,
  });
  return on
    ? (b.data?.items ?? [])
        .filter((x) => x.template_id === SHAREPOINT_FARM_TEMPLATE)
        .map((x) => x.id)
    : [];
}

/** A certificate's status from the settings (owner item 32): days ≤ down → down, ≤ warning → warning. */
export function certStatus(days: number, warning: number, down: number): 'up' | 'warning' | 'down' {
  if (days <= 0 || days <= down) return 'down';
  return days <= warning ? 'warning' : 'up';
}

/** "2026-11" → the month in the reader's language ("November 2026"); unknown text as it is. */
export function monthText(ym: string, lang: string): string {
  const m = /^(\d{4})-(\d{2})$/.exec(ym);
  if (!m) return ym;
  return new Intl.DateTimeFormat(lang, { year: 'numeric', month: 'long', timeZone: 'UTC' }).format(
    new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, 1)),
  );
}

const h3 = 'm-0 text-[15px] font-semibold';

function Section({
  id,
  title,
  children,
}: {
  id: string;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="grid min-w-0 gap-1.5" data-testid={`sp-${id}`}>
      <h3 className={h3}>{title}</h3>
      {children}
    </section>
  );
}

/**
 * The member confirm from the card: the stored rows (`GET …/members/preview`, no remote call) plus
 * servers added by name (`add_by_name`, DNS names, ≤ 50 — the only way in when the farm identity is
 * not readable), the shared editor (a name with several matches: skip with candidates), then
 * `POST …/members` with the same names (built at the click). New devices: the farm device's group.
 */
function MembersDialog({ farm, onClose }: { farm: SharePointFarm; onClose: () => void }) {
  const ti = useInfraT();
  const toast = useToast();
  const qc = useQueryClient();
  const [names, setNames] = useState<string[]>([]);
  const pv = useQuery({
    queryKey: qkSharePoint.membersPreview(farm.binding_id, names),
    queryFn: () => sharePointApi.membersPreview(farm.binding_id, names),
    placeholderData: keepPreviousData,
  });
  const dev = useQuery({
    queryKey: qk.device(farm.device_id),
    queryFn: () => endpoints.device(farm.device_id),
  });
  const [edited, setEdited] = useState<SharePointMembersChoice | null>(null);
  const rows = pv.data?.items ?? [];
  const value = edited ?? initialSharePointMembers(rows);
  // a created server goes to the farm device's group, read by `dev`: until it has answered the body
  // would carry no group_id (the server would pick another group), so confirm waits for it
  const groupPending =
    !dev.data && sharePointMembersBody(rows, value, null).some((i) => i.action === 'create');
  const confirm = useMutation({
    mutationFn: ({ items, addByName }: { items: SharePointMemberItem[]; addByName: string[] }) =>
      sharePointApi.members(farm.binding_id, items, addByName),
    onSuccess: (r) => {
      toast.push(
        'success',
        ti('s7.card.membersDone', {
          linked: formatNumber(r.linked, 0),
          created: formatNumber(r.created, 0),
          skipped: formatNumber(r.skipped, 0),
        }),
      );
      void qc.invalidateQueries({ queryKey: qkSharePoint.all });
      void qc.invalidateQueries({ queryKey: qk.tree });
      onClose();
    },
    onError: (e) => {
      // the stored rows changed since the preview: read them again
      if (isApiError(e) && e.code === 'unknown_server') {
        setEdited(null);
        void pv.refetch();
      }
    },
  });
  return (
    <Modal
      open
      wide
      title={ti('s7.card.membersTitle', { name: farm.device_name })}
      onClose={onClose}
      testId="sp-members-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            disabled={
              !pv.data ||
              pv.isPlaceholderData ||
              !rows.length ||
              membersInvalid(rows, value) ||
              groupPending
            }
            busy={confirm.isPending}
            onClick={() =>
              confirm.mutate({
                items: sharePointMembersBody(rows, value, dev.data?.group_id ?? null),
                addByName: names,
              })
            }
            data-testid="sp-members-do"
          >
            {ti('s6.card.membersDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        {!farm.farm_id && (
          <Notice tone="info" className="text-[13px]">
            <span data-testid="sp-members-manual">{ti('s7.card.byNameManual')}</span>
          </Notice>
        )}
        <AddByNameField
          names={names}
          onChange={(n) => {
            setNames(n);
            // the rows change with the names: the choices start again from the new proposal
            setEdited(null);
          }}
        />
        {pv.isLoading && <Loading />}
        <ErrorBox error={pv.error} />
        <ErrorBox error={dev.error} />
        {pv.data && rows.length === 0 && (
          <p className="m-0 text-[13.5px] text-ink-muted" data-testid="sp-members-none">
            {ti('s7.card.membersNone')}
          </p>
        )}
        {rows.length > 0 && (
          <SharePointMembersEditor servers={rows} value={value} onChange={setEdited} />
        )}
        <ErrorBox error={confirm.error} />
      </div>
    </Modal>
  );
}

/** Remove one membership (`DELETE …/members/{device_id}`): never the device, never its bindings. */
function RemoveDialog({
  farm,
  member,
  onClose,
}: {
  farm: SharePointFarm;
  member: { device_id: number; name: string };
  onClose: () => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const rm = useMutation({
    mutationFn: () => sharePointApi.removeMember(farm.binding_id, member.device_id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkSharePoint.all });
      onClose();
    },
  });
  return (
    <Modal
      open
      title={ti('s7.card.removeTitle', { name: member.name })}
      onClose={onClose}
      testId="sp-remove-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={rm.isPending}
            onClick={() => rm.mutate()}
            data-testid="sp-remove-do"
          >
            {ti('s7.card.removeDo')}
          </Button>
        </>
      }
    >
      <p className="m-0 text-[13.5px]">{ti('s7.card.removeBody')}</p>
      <ErrorBox error={rm.error} />
    </Modal>
  );
}

function WebAppRow({ w, settings }: { w: SharePointWebApp; settings: Record<string, number> }) {
  const ti = useInfraT();
  const hw = settings[SP_SETTING.healthWarning];
  const hd = settings[SP_SETTING.healthDown];
  const healthTone =
    w.health_score === null
      ? ''
      : w.health_score > hd
        ? 'text-status-down'
        : w.health_score > hw
          ? 'text-status-warning'
          : '';
  return (
    <li
      className="grid min-w-0 gap-1 border-b border-line py-2 last:border-b-0"
      data-testid="sp-webapp"
      data-id={w.id}
      data-status={w.status ?? 'unknown'}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <StatusBadge status={w.status ?? 'unknown'} />
        <bdi dir="ltr" className="min-w-0 break-all font-medium">
          {w.host}
          {w.path && w.path !== '/' ? w.path : ''}
        </bdi>
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-[13px] text-ink-muted">
        <span data-testid="sp-webapp-ms">
          {w.ms === null ? ti('s7.card.msNone') : ti('s7.card.ms', { ms: formatNumber(w.ms, 0) })}
        </span>
        {w.health_score !== null && (
          <span className={healthTone} data-testid="sp-webapp-health">
            {ti('s7.card.health', { n: formatNumber(w.health_score, 0) })}
          </span>
        )}
        {w.sp_version && (
          <span>
            {ti('s7.card.spVersion')} <bdi dir="ltr">{w.sp_version}</bdi>
          </span>
        )}
        {w.tls_ok === false && (
          <span
            className="inline-flex items-center gap-1 text-status-down"
            data-testid="sp-webapp-tls"
          >
            <StatusGlyph status="down" />
            {ti('s7.card.tlsFailed')}
          </span>
        )}
      </div>
      {w.members_failing.length > 0 && (
        <p className="m-0 text-[13px] text-status-warning" data-testid="sp-webapp-failing">
          <StatusGlyph status="warning" className="me-1 inline" />
          {ti('s7.card.failingOn')}{' '}
          {w.members_failing.map((m, i) => (
            <span key={m}>
              {i > 0 && ', '}
              <bdi dir="ltr">{m}</bdi>
            </span>
          ))}
        </p>
      )}
    </li>
  );
}

export function FarmCard({ farm }: { farm: SharePointFarm }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const lang = i18n.language;
  const { isAdmin } = useAuth();
  const settings = useSharePointSettings();
  const [members, setMembers] = useState(false);
  const [removing, setRemoving] = useState<{ device_id: number; name: string } | null>(null);
  const c = farm.collection;
  const v = farm.version;
  const p = farm.problems;
  const cdb = farm.content_dbs;
  const certW = settings[SP_SETTING.certWarningDays];
  const certD = settings[SP_SETTING.certDownDays];
  const dbW = settings[SP_SETTING.contentDbWarningGb];
  const dbD = settings[SP_SETTING.contentDbDownGb];
  const certs = farm.web_apps
    .filter((w) => w.cert_days_left !== null)
    .sort((a, b) => a.cert_days_left! - b.cert_days_left!);
  const problems: [keyof SharePointFarm['problems'], 'down' | 'warning'][] = [
    ['web_apps_down', 'down'],
    ['member_checks_failing', 'warning'],
    ['certs_expiring', 'warning'],
    ['certs_invalid', 'down'],
    ['services_stopped', 'warning'],
    ['app_pools_not_running', 'down'],
  ];
  return (
    <Card title={ti('s7.card.title', { name: farm.device_name })}>
      <div className="grid gap-5" data-testid="sp-card" data-binding={farm.binding_id}>
        <div className="grid gap-1.5">
          <p className="m-0 flex flex-wrap items-center gap-2 text-[14px]" data-testid="sp-version">
            <span>{productName(ti, v.product)}</span>
            {v.build && (
              <bdi dir="ltr" className="text-ink-muted">
                {v.build}
              </bdi>
            )}
            <VersionBadge status={v.version_status} phase={v.support?.phase} />
            <SupportText support={v.support} />
          </p>
          <p className="m-0 text-[13px] text-ink-muted">{ti('s7.card.lowestBuild')}</p>
          {farm.build_released && (
            <p className="m-0 text-[13.5px]" data-testid="sp-build-month">
              {ti('s7.card.buildReleased', { month: monthText(farm.build_released, lang) })}
            </p>
          )}
          {farm.build_older_than_12_months && (
            <Notice tone="info" className="text-[13px]">
              <span data-testid="sp-build-old">{ti('s7.card.buildOld')}</span>
            </Notice>
          )}
          {farm.builds.length > 0 && (
            <ul
              className="m-0 flex list-none flex-wrap gap-x-4 gap-y-0.5 p-0 text-[13px]"
              data-testid="sp-builds"
            >
              {farm.builds.map((b) => (
                <li key={b.build}>
                  <bdi dir="ltr">{b.build}</bdi>{' '}
                  <span className="text-ink-muted">
                    {ti('s6.bind.servers', { count: b.servers, n: formatNumber(b.servers, 0) })}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {farm.mixed_builds && (
            <Notice tone="info" className="text-[13px]">
              <span data-testid="sp-mixed">{ti('s7.card.mixed')}</span>
            </Notice>
          )}
          {c && (c.state === 'failed' || c.state === 'backoff') && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="sp-failed" data-step={c.error_step ?? ''}>
                {ti('s3.card.failed', { step: c.error_step ?? '—' })}{' '}
                {serverText(c.error, c.error_l10n, lang)}
              </span>
              <NetCause cause={c.cause} hints={c.hints} className="mt-1" />
            </Notice>
          )}
          {farm.stale && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="sp-stale">{ti('s7.card.stale')}</span>
            </Notice>
          )}
        </div>

        <ul className="m-0 flex list-none flex-wrap gap-2 p-0" data-testid="sp-problems">
          {problems.map(([k, tone]) => (
            <li
              key={k}
              className={cx(
                'inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[13px]',
                p[k] > 0
                  ? tone === 'down'
                    ? 'border-status-down text-status-down'
                    : 'border-status-warning text-status-warning'
                  : 'border-line text-ink-muted',
              )}
              data-testid="sp-problem"
              data-problem={k}
              data-n={p[k]}
            >
              <StatusGlyph status={p[k] > 0 ? tone : 'up'} />
              {ti(`s7.card.problem.${k}`, { count: p[k], n: formatNumber(p[k], 0) })}
            </li>
          ))}
        </ul>

        <Section
          id="members"
          title={ti('s7.card.members', { n: formatNumber(farm.members.length, 0) })}
        >
          {farm.members.length === 0 ? (
            <p className="m-0 text-[13.5px] text-ink-muted">{ti('s7.card.noMembers')}</p>
          ) : (
            <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]">
              {farm.members.map((m) => {
                const failed =
                  m.collection &&
                  (m.collection.state === 'failed' || m.collection.state === 'backoff');
                return (
                  <li
                    key={m.device_id}
                    className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5"
                    data-testid="sp-member"
                    data-removed={m.removed}
                  >
                    <Link
                      to={`/devices/${m.device_id}`}
                      className="text-accent-ink underline underline-offset-2"
                    >
                      <bdi dir="ltr">{m.name}</bdi>
                    </Link>
                    {m.server_role && (
                      <bdi dir="ltr" className="text-ink-muted">
                        {m.server_role}
                      </bdi>
                    )}
                    {m.version && (
                      <bdi dir="ltr" className="text-ink-muted">
                        {m.version}
                      </bdi>
                    )}
                    {failed && (
                      <span
                        className="inline-flex items-center gap-1 text-status-warning"
                        data-testid="sp-member-failed"
                      >
                        <StatusGlyph status="warning" />
                        {ti('s7.card.memberFailed')}
                      </span>
                    )}
                    {m.removed && (
                      <span className="text-status-warning">· {ti('s7.card.removed')}</span>
                    )}
                    {isAdmin && (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => setRemoving(m)}
                        aria-label={ti('s7.card.removeFor', { name: m.name })}
                        data-testid="sp-member-remove"
                      >
                        {ti('s7.card.remove')}
                      </Button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          {farm.member_notices.length > 0 && (
            <ul className="m-0 grid list-none gap-0.5 p-0 text-[13px]" data-testid="sp-notices">
              {farm.member_notices.map((n) => (
                <li
                  key={`${n.server}-${n.at}`}
                  data-change={n.change}
                  className="text-status-warning"
                >
                  {ti(`s7.card.notice.${n.change}`, { server: n.server })}{' '}
                  <span className="text-ink-muted">({formatDateTime(n.at)})</span>
                </li>
              ))}
            </ul>
          )}
          {!farm.farm_id && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="sp-manual">
              {ti('s7.card.manualOnly')}
              {isAdmin && <> {ti('s7.card.manualHow')}</>}
            </p>
          )}
          {isAdmin && (
            <div>
              <Button size="sm" onClick={() => setMembers(true)} data-testid="sp-members-open">
                {ti('s7.card.membersOpen')}
              </Button>
            </div>
          )}
          {members && <MembersDialog farm={farm} onClose={() => setMembers(false)} />}
          {removing && (
            <RemoveDialog farm={farm} member={removing} onClose={() => setRemoving(null)} />
          )}
        </Section>

        <Section id="webapps" title={ti('s7.bind.webAppsTitle')}>
          {farm.web_apps.length === 0 ? (
            <p className="m-0 text-[13.5px] text-ink-muted">{ti('s7.card.webAppsNone')}</p>
          ) : (
            <ul className="m-0 grid list-none p-0">
              {farm.web_apps.map((w) => (
                <WebAppRow key={w.id} w={w} settings={settings} />
              ))}
            </ul>
          )}
          <p className="m-0 text-xs text-ink-subtle" data-testid="sp-webapps-limits">
            {ti('s7.card.slowLimits', {
              warning: formatNumber(settings[SP_SETTING.webAppWarningMs], 0),
              down: formatNumber(settings[SP_SETTING.webAppDownMs], 0),
            })}{' '}
            <SettingName setting={SP_SETTING.webAppWarningMs} /> ·{' '}
            <SettingName setting={SP_SETTING.webAppDownMs} />.{' '}
            {ti('s7.card.healthLimits', {
              warning: formatNumber(settings[SP_SETTING.healthWarning], 0),
              down: formatNumber(settings[SP_SETTING.healthDown], 0),
            })}{' '}
            <SettingName setting={SP_SETTING.healthWarning} /> ·{' '}
            <SettingName setting={SP_SETTING.healthDown} />.
          </p>
          {farm.member_checks_capped && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="sp-capped">
                {ti('s7.card.capped', {
                  checked: formatNumber(farm.member_checks_capped.checked, 0),
                  skipped: formatNumber(farm.member_checks_capped.skipped, 0),
                })}{' '}
                <SettingName setting={SP_SETTING.memberRequestsMax} testId="sp-capped-setting" />
              </span>
            </Notice>
          )}
        </Section>

        <Section id="certs" title={ti('s7.card.certs')}>
          {certs.length === 0 ? (
            <p className="m-0 text-[13.5px] text-ink-muted">{ti('s7.card.certsNone')}</p>
          ) : (
            <ul className="m-0 grid list-none gap-0.5 p-0 text-[13.5px]">
              {certs.map((w) => {
                const d = w.cert_days_left!;
                const st = certStatus(d, certW, certD);
                return (
                  <li
                    key={w.id}
                    className="flex min-w-0 flex-wrap items-center gap-x-2"
                    data-testid="sp-cert"
                    data-status={st}
                  >
                    <StatusBadge status={st} />
                    <bdi dir="ltr" className="min-w-0 break-all">
                      {w.host}
                    </bdi>
                    <span className="text-ink-muted">
                      {d <= 0
                        ? ti('s6.card.certExpired')
                        : ti('s6.card.certDays', { count: d, n: formatNumber(d, 0) })}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
          <p className="m-0 text-xs text-ink-subtle" data-testid="sp-certs-limits">
            {ti('s7.card.certLimits', {
              warning: formatNumber(certW, 0),
              down: formatNumber(certD, 0),
            })}{' '}
            <SettingName setting={SP_SETTING.certWarningDays} /> ·{' '}
            <SettingName setting={SP_SETTING.certDownDays} />
          </p>
        </Section>

        <Section id="sql" title={ti('s7.bind.sqlTitle')}>
          {farm.sql_instances.length === 0 ? (
            <p className="m-0 text-[13.5px] text-ink-muted" data-testid="sp-sql-none">
              {ti('s7.card.sqlNone')}
            </p>
          ) : (
            <ul className="m-0 grid list-none gap-0.5 p-0 text-[13.5px]">
              {farm.sql_instances.map((s) => (
                <li
                  key={s.binding_id}
                  data-testid="sp-sql-row"
                  data-missing={s.missing}
                  className="min-w-0"
                >
                  {s.missing ? (
                    <span className="inline-flex items-center gap-1 text-status-warning">
                      <StatusGlyph status="warning" />
                      {ti('s7.card.sqlMissing')}
                    </span>
                  ) : (
                    <bdi dir="auto" className="break-words">
                      {s.label ?? `#${s.binding_id}`}
                    </bdi>
                  )}
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section id="cdb" title={ti('s7.card.cdb')}>
          <p className="m-0 text-[13.5px]" data-testid="sp-cdb-count">
            {ti('s7.card.cdbCount', { count: cdb.count, n: formatNumber(cdb.count, 0) })}
            {cdb.hidden > 0 && (
              <span className="text-ink-muted" data-testid="sp-cdb-hidden">
                {' · '}
                {ti('s7.card.cdbHidden', { count: cdb.hidden, n: formatNumber(cdb.hidden, 0) })}
              </span>
            )}
          </p>
          {cdb.largest && (
            <p className="m-0 text-[13.5px]" data-testid="sp-cdb-largest">
              {ti('s7.card.cdbLargest')} <bdi dir="ltr">{cdb.largest.name}</bdi>{' '}
              <span className="text-ink-muted">
                ({ti('s7.card.gb', { gb: formatNumber(cdb.largest.size_mb / 1024, 1) })})
              </span>
            </p>
          )}
          <p
            className={cx('m-0 text-[13.5px]', cdb.over_warning > 0 && 'text-status-warning')}
            data-testid="sp-cdb-over"
            data-n={cdb.over_warning}
          >
            {cdb.over_warning > 0 && <StatusGlyph status="warning" className="me-1 inline" />}
            {ti('s7.card.cdbOver', {
              count: cdb.over_warning,
              n: formatNumber(cdb.over_warning, 0),
              gb: formatNumber(dbW, 0),
            })}{' '}
            <SettingName setting={SP_SETTING.contentDbWarningGb} />
          </p>
          {dbD > 0 ? (
            <p
              className={cx('m-0 text-[13.5px]', cdb.over_down > 0 && 'text-status-down')}
              data-testid="sp-cdb-over-down"
              data-n={cdb.over_down}
            >
              {cdb.over_down > 0 && <StatusGlyph status="down" className="me-1 inline" />}
              {ti('s7.card.cdbOverDown', {
                count: cdb.over_down,
                n: formatNumber(cdb.over_down, 0),
                gb: formatNumber(dbD, 0),
              })}{' '}
              <SettingName setting={SP_SETTING.contentDbDownGb} />
            </p>
          ) : (
            <p className="m-0 text-xs text-ink-subtle" data-testid="sp-cdb-nored">
              {ti('s7.card.cdbNoRed')} <SettingName setting={SP_SETTING.contentDbDownGb} />
            </p>
          )}
          <p className="m-0 text-xs text-ink-subtle">{ti('s7.card.cdbShownOnly')}</p>
        </Section>
      </div>
    </Card>
  );
}

/** Every farm card of a device: one per `sharepoint_farm` binding (nothing while OFF). */
export function FarmCards({ deviceId }: { deviceId: number }) {
  const ids = useSharePointBindingIds(deviceId);
  const qs = useQueries({
    queries: ids.map((id) => ({
      queryKey: qkSharePoint.farm(id),
      queryFn: () => sharePointApi.farm(id),
      staleTime: 15_000,
    })),
  });
  if (ids.length === 0) return null;
  return (
    <>
      {qs.map((q, i) =>
        q.data ? (
          <FarmCard key={ids[i]} farm={q.data} />
        ) : q.error ? (
          <ErrorBox key={ids[i]} error={q.error} />
        ) : null,
      )}
    </>
  );
}
