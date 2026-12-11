// [infra-S6] S6-F3: the Exchange organisation card on the organisation device's page (api.md
// § [infra-S6] `ExchangeOrg`, `/api/infra/exchange/{binding_id}/…`; architecture § IT.11): versions and
// support, members (removed ones marked) and member notices, DAGs (monitored as a cluster or not),
// databases mounted on a server other than their preferred one (owner item 26), transport queues
// (item 24), certificates expiring soon (item 25), the collection state, and the management cmdlets
// (option B): OFF while the global toggle is off (with where to turn it on); otherwise the
// organisation's own opt-in — an explanation, the fixed list of approved commands (information, never
// editable), and an explicit confirm naming the risk — then the account's privilege report with
// check / accept (explicit step, digest sent, 409 read again) / withdraw, the serving server and
// server failures, and switching it off again (confirm). Viewers see the state, no actions. Nothing
// is requested while `infra_applications` is OFF. No command line or LDAP filter text is shown.
import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { infraApi, qkInfra } from '../../../api/infra';
import {
  EXCHANGE_CMDLETS,
  EXCHANGE_ORG_TEMPLATE,
  exchangeApi,
  qkExchange,
  type ExchangeCmdlets,
  type ExchangeMemberItem,
  type ExchangeOrg,
} from '../../../api/infraExchange';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { INFRA_FEATURES_ANCHOR } from '../../../lib/infraFeatures';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { Banner } from '../../kit';
import { StatusGlyph } from '../../Status';
import { useToast } from '../../toast';
import { Button, Card, Checkbox, ErrorBox, Loading, Modal, Notice } from '../../ui';
import { endpoints, qk } from '../../../api/endpoints';
import {
  ExchangeMembersEditor,
  exchangeBindInvalid,
  exchangeMembersBody,
  initialExchangeChoice,
  type ExchangeBindChoice,
} from '../bindings/ExchangeBindBlock';
import { SupportText } from '../bindings/SupportText';
import { VersionBadge } from '../bindings/VersionBadge';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { NetCause } from '../../NetCause';

/** The device's `exchange_org` binding ids (none while the feature is OFF: no request). */
export function useExchangeBindingIds(deviceId: number): number[] {
  const on = useInfraFeature('infra_applications').on;
  const b = useQuery({
    queryKey: qkInfra.bindings(deviceId),
    queryFn: () => infraApi.bindings(deviceId),
    enabled: on,
  });
  return on
    ? (b.data?.items ?? []).filter((x) => x.template_id === EXCHANGE_ORG_TEMPLATE).map((x) => x.id)
    : [];
}

/** Collection waits: an excess account, the protection on, and no acceptance of today's commands. */
export const cmdletsBlocked = (c: ExchangeCmdlets) =>
  c.opt_in &&
  c.privileges.state === 'excess' &&
  c.privileges.blocking &&
  !(c.risk.accepted && c.risk.current);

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
    <section className="grid gap-1.5" data-testid={`ex-${id}`}>
      <h3 className={h3}>{title}</h3>
      {children}
    </section>
  );
}

/**
 * Re-confirm the members (lead ruling): the organisation's servers from the stored set
 * (`GET …/members/preview`, no remote call), the same editor as the bind dialog, then `POST …/members`
 * with the rows chosen (built at the click). New devices go to the organisation device's group.
 */
function MembersDialog({ org, onClose }: { org: ExchangeOrg; onClose: () => void }) {
  const ti = useInfraT();
  const toast = useToast();
  const qc = useQueryClient();
  const pv = useQuery({
    queryKey: qkExchange.membersPreview(org.binding_id),
    queryFn: () => exchangeApi.membersPreview(org.binding_id),
  });
  const dev = useQuery({
    queryKey: qk.device(org.device_id),
    queryFn: () => endpoints.device(org.device_id),
  });
  const [edited, setEdited] = useState<ExchangeBindChoice | null>(null);
  const rows = { servers: pv.data?.items ?? [] };
  const value = edited ?? initialExchangeChoice(rows);
  // a created server goes to the organisation device's group, read by `dev`: until it has answered
  // the body would carry no group_id (the server would pick another group), so confirm waits for it
  const groupPending =
    !dev.data && exchangeMembersBody(rows, value, null).some((i) => i.action === 'create');
  const confirm = useMutation({
    mutationFn: (items: ExchangeMemberItem[]) => exchangeApi.members(org.binding_id, items),
    onSuccess: (r) => {
      toast.push(
        'success',
        ti('s6.card.membersDone', {
          linked: formatNumber(r.linked, 0),
          created: formatNumber(r.created, 0),
          skipped: formatNumber(r.skipped, 0),
        }),
      );
      void qc.invalidateQueries({ queryKey: qkExchange.all });
      void qc.invalidateQueries({ queryKey: qk.tree });
      onClose();
    },
    onError: (e) => {
      // the stored set changed since the preview: read it again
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
      title={ti('s6.card.membersTitle', { name: org.org?.name ?? org.device_name })}
      onClose={onClose}
      testId="ex-members-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            disabled={
              !pv.data || !rows.servers.length || exchangeBindInvalid(rows, value) || groupPending
            }
            busy={confirm.isPending}
            onClick={() =>
              confirm.mutate(exchangeMembersBody(rows, value, dev.data?.group_id ?? null))
            }
            data-testid="ex-members-do"
          >
            {ti('s6.card.membersDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        {pv.isLoading && <Loading />}
        <ErrorBox error={pv.error} />
        <ErrorBox error={dev.error} />
        {pv.data && rows.servers.length === 0 && (
          <p className="m-0 text-[13.5px] text-ink-muted">{ti('s6.card.membersNone')}</p>
        )}
        {rows.servers.length > 0 && (
          <ExchangeMembersEditor servers={rows.servers} value={value} onChange={setEdited} />
        )}
        <ErrorBox error={confirm.error} />
      </div>
    </Modal>
  );
}

function OptInDialog({
  org,
  onClose,
  onDone,
}: {
  org: ExchangeOrg;
  onClose: () => void;
  onDone: (c: ExchangeCmdlets) => void;
}) {
  const ti = useInfraT();
  const [sure, setSure] = useState(false);
  const on = useMutation({
    mutationFn: () => exchangeApi.setCmdlets(org.binding_id, true),
    onSuccess: onDone,
  });
  const noCred = isApiError(on.error) && on.error.code === 'no_psrp_credential';
  return (
    <Modal
      open
      title={ti('s6.card.optInTitle', { name: org.org?.name ?? org.device_name })}
      onClose={onClose}
      testId="ex-optin-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            disabled={!sure}
            busy={on.isPending}
            onClick={() => on.mutate()}
            data-testid="ex-optin-do"
          >
            {ti('s6.card.optInDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3 text-[13.5px]">
        <p className="m-0">{ti('s6.card.optInBody')}</p>
        <CmdletList />
        <Notice tone="warning" className="text-[13px]">
          <span data-testid="ex-optin-risk">{ti('s6.card.optInRisk')}</span>
        </Notice>
        <Checkbox label={ti('s6.card.optInCheck')} checked={sure} onChange={setSure} />
        {noCred ? (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="ex-optin-nocred">{ti('s6.card.noCredential')}</span>
          </Notice>
        ) : (
          <ErrorBox error={on.error} />
        )}
      </div>
    </Modal>
  );
}

/** The fixed approved commands: information, never editable. */
function CmdletList() {
  const ti = useInfraT();
  return (
    <div className="grid gap-1" data-testid="ex-cmdlets-list">
      <span className="text-xs font-medium text-ink-muted">{ti('s6.card.cmdletsList')}</span>
      <ul className="m-0 grid list-none gap-0.5 rounded-lg bg-chip p-2 text-[12.5px]">
        {EXCHANGE_CMDLETS.map((c) => (
          <li key={c}>
            <code dir="ltr" className="font-mono">
              {c}
            </code>
          </li>
        ))}
      </ul>
      <span className="text-xs text-ink-subtle">{ti('s6.card.cmdletsFixed')}</span>
    </div>
  );
}

function AcceptDialog({
  org,
  onClose,
  onDone,
}: {
  org: ExchangeOrg;
  onClose: () => void;
  onDone: (c: ExchangeCmdlets) => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [sure, setSure] = useState(false);
  const [changed, setChanged] = useState(false);
  const p = org.cmdlets.privileges;
  const accept = useMutation({
    mutationFn: (digest: string) => exchangeApi.acceptRisk(org.binding_id, digest),
    onSuccess: onDone,
    onError: (e) => {
      if (isApiError(e) && (e.code === 'privileges_changed' || e.code === 'conflict')) {
        setChanged(true);
        setSure(false);
        void qc.invalidateQueries({ queryKey: qkExchange.org(org.binding_id) });
      }
    },
  });
  const handled =
    isApiError(accept.error) &&
    (accept.error.code === 'privileges_changed' || accept.error.code === 'conflict');
  return (
    <Modal
      open
      title={ti('s6.card.acceptTitle', { name: org.org?.name ?? org.device_name })}
      onClose={onClose}
      testId="ex-accept-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            disabled={!sure || !p.digest || p.state !== 'excess'}
            busy={accept.isPending}
            onClick={() => p.digest && accept.mutate(p.digest)}
            data-testid="ex-accept-do"
          >
            {ti('s2.card.acceptDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        {changed && (
          <Banner tone="warn" title={ti('s2.card.changed')}>
            <span data-testid="ex-accept-changed" />
          </Banner>
        )}
        <p className="m-0 text-[13.5px]">{ti('s6.card.acceptBody')}</p>
        <PrivilegeReportView report={p} title={false} source="exchange" />
        <Checkbox label={ti('s2.card.acceptCheck')} checked={sure} onChange={setSure} />
        {!handled && <ErrorBox error={accept.error} />}
      </div>
    </Modal>
  );
}

function Cmdlets({ org }: { org: ExchangeOrg }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const c = org.cmdlets;
  const [dialog, setDialog] = useState<'optin' | 'off' | 'accept' | 'withdraw' | null>(null);
  const put = (n: ExchangeCmdlets) => {
    qc.setQueryData(qkExchange.org(org.binding_id), { ...org, cmdlets: n });
    void qc.invalidateQueries({ queryKey: [...qkExchange.all, 'list'] });
    setDialog(null);
  };
  const off = useMutation({
    mutationFn: () => exchangeApi.setCmdlets(org.binding_id, false),
    onSuccess: put,
  });
  const check = useMutation({
    mutationFn: () => exchangeApi.checkPrivileges(org.binding_id),
    onSuccess: (n) => {
      put(n);
      toast.push('success', ti('s6.card.checked'));
    },
  });
  const withdraw = useMutation({
    mutationFn: () => exchangeApi.withdrawRisk(org.binding_id),
    onSuccess: put,
  });
  const r = c.risk;
  const state = !c.feature_on
    ? c.feature_state === 'inactive'
      ? 'feature_inactive'
      : 'feature_off'
    : !c.opt_in
      ? 'not_opted'
      : cmdletsBlocked(c)
        ? 'blocked'
        : 'on';
  return (
    <section
      className="grid gap-2 rounded-xl border border-line p-4"
      data-testid="ex-cmdlets"
      data-state={state}
    >
      <h3 className={h3}>{ti('s6.card.cmdletsTitle')}</h3>
      {!c.feature_on ? (
        <p
          className="m-0 text-[13.5px] text-ink-muted"
          data-testid="ex-cmdlets-off"
          data-inactive={c.feature_state === 'inactive'}
        >
          {c.feature_state === 'inactive'
            ? ti('s6.card.featureInactive')
            : ti('s6.card.featureOff')}{' '}
          {isAdmin && (
            <Link
              to={`/settings?tab=features#${INFRA_FEATURES_ANCHOR}`}
              className="text-accent-ink underline underline-offset-2"
            >
              {ti('s6.card.featureLink')}
            </Link>
          )}
        </p>
      ) : !c.opt_in ? (
        <>
          <p className="m-0 text-[13.5px]" data-testid="ex-cmdlets-notopted">
            {ti('s6.card.notOpted')}
          </p>
          <p className="m-0 text-[13px] text-ink-muted">{ti('s6.card.optionA')}</p>
          {!c.credential && (
            <p className="m-0 text-[13px] text-ink-muted" data-testid="ex-cmdlets-nocred">
              {ti('s6.card.noCredential')}
            </p>
          )}
          {isAdmin && (
            <div>
              <Button size="sm" onClick={() => setDialog('optin')} data-testid="ex-optin">
                {ti('s6.card.optIn')}
              </Button>
            </div>
          )}
        </>
      ) : (
        <>
          <p className="m-0 text-[13.5px]" data-testid="ex-cmdlets-on">
            {ti('s6.card.optedBy', {
              user: c.opt_in_by ?? '—',
              time: c.opt_in_at ? formatDateTime(c.opt_in_at) : '—',
            })}
          </p>
          {cmdletsBlocked(c) && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="ex-cmdlets-blocked" className="inline-flex items-start gap-1.5">
                <span className="mt-0.5 shrink-0">
                  <StatusGlyph status="down" size={14} />
                </span>
                {ti('s6.card.blocked')}
              </span>
            </Notice>
          )}
          {r.accepted && r.current && (
            <Banner tone="down" title={ti('s6.card.acceptedMark')}>
              <span data-testid="ex-accepted">
                {r.accepted_at
                  ? ti('s2.card.accepted', {
                      user: r.accepted_by ?? '—',
                      time: formatDateTime(r.accepted_at),
                    })
                  : ''}
              </span>
            </Banner>
          )}
          <PrivilegeReportView report={c.privileges} title={false} source="exchange" />
          {c.privileges.state === 'excess' && r.accepted && !r.current && (
            <p className="m-0 text-[13px] text-status-down" data-testid="ex-accept-old">
              {ti('s2.card.acceptedOld')}
            </p>
          )}
          <p className="m-0 text-[13px] text-ink-muted" data-testid="ex-serving">
            {c.serving_server ? (
              <>
                {ti('s6.card.serving')}{' '}
                <Link
                  to={`/devices/${c.serving_server.device_id}`}
                  className="text-accent-ink underline underline-offset-2"
                >
                  {c.serving_server.name}
                </Link>
              </>
            ) : (
              ti('s6.card.servingNone')
            )}
          </p>
          {c.server_failures.length > 0 && (
            <ul
              className="m-0 grid list-none gap-0.5 p-0 text-[13px]"
              data-testid="ex-server-failures"
            >
              {c.server_failures.map((f) => (
                <li key={f.device_id} className="text-status-warning">
                  <bdi dir="ltr">{f.name}</bdi>:{' '}
                  {ti(`s6.psrp.reason.${f.reason}`, { defaultValue: f.reason })}{' '}
                  <span className="text-ink-muted">({formatDateTime(f.at)})</span>
                </li>
              ))}
            </ul>
          )}
          <CmdletList />
          {isAdmin && (
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                busy={check.isPending}
                onClick={() => check.mutate()}
                data-testid="ex-check"
              >
                {ti('s6.card.check')}
              </Button>
              {c.privileges.state === 'excess' && !(r.accepted && r.current) && (
                <Button
                  size="sm"
                  variant="danger"
                  onClick={() => setDialog('accept')}
                  data-testid="ex-accept"
                >
                  {ti('s2.card.accept')}
                </Button>
              )}
              {r.accepted && (
                <Button size="sm" onClick={() => setDialog('withdraw')} data-testid="ex-withdraw">
                  {ti('s2.card.withdraw')}
                </Button>
              )}
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setDialog('off')}
                data-testid="ex-optout"
              >
                {ti('s6.card.optOut')}
              </Button>
            </div>
          )}
          <ErrorBox error={check.error} />
        </>
      )}
      {dialog === 'optin' && <OptInDialog org={org} onClose={() => setDialog(null)} onDone={put} />}
      {dialog === 'accept' && (
        <AcceptDialog org={org} onClose={() => setDialog(null)} onDone={put} />
      )}
      {(dialog === 'off' || dialog === 'withdraw') && (
        <Modal
          open
          title={ti(dialog === 'off' ? 's6.card.optOutTitle' : 's2.card.withdrawTitle', {
            name: org.org?.name ?? org.device_name,
          })}
          onClose={() => setDialog(null)}
          testId={dialog === 'off' ? 'ex-optout-dialog' : 'ex-withdraw-dialog'}
          footer={
            <>
              <Button onClick={() => setDialog(null)}>{ti('dash.set.cancel')}</Button>
              <Button
                variant="danger"
                busy={off.isPending || withdraw.isPending}
                onClick={() => (dialog === 'off' ? off.mutate() : withdraw.mutate())}
                data-testid={dialog === 'off' ? 'ex-optout-do' : 'ex-withdraw-do'}
              >
                {ti(dialog === 'off' ? 's6.card.optOutDo' : 's2.card.withdrawDo')}
              </Button>
            </>
          }
        >
          <p className="m-0 text-[13.5px]">
            {ti(dialog === 'off' ? 's6.card.optOutBody' : 's6.card.withdrawBody')}
          </p>
          <ErrorBox error={off.error ?? withdraw.error} />
        </Modal>
      )}
    </section>
  );
}

export function OrgCard({ org }: { org: ExchangeOrg }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const [members, setMembers] = useState(false);
  const { i18n } = useTranslation();
  const names = new Map(org.members.map((m) => [m.device_id, m.name]));
  const name = (id: number) => names.get(id) ?? `#${id}`;
  const c = org.collection;
  return (
    <Card
      title={org.org ? ti('s6.card.title', { name: org.org.name }) : ti('s6.card.titleUnknown')}
    >
      <div className="grid gap-5" data-testid="ex-card" data-binding={org.binding_id}>
        <div className="grid gap-1.5">
          <div className="flex flex-wrap items-center gap-2 text-[14px]">
            <VersionBadge status={org.version_status} phase={org.support?.phase} />
            <SupportText support={org.support} />
          </div>
          <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]" data-testid="ex-versions">
            {org.versions.map((v) => (
              <li key={v.version} className="flex flex-wrap items-center gap-2">
                <bdi dir="ltr">{v.version}</bdi>
                <span className="text-ink-muted">
                  {ti('s6.bind.servers', { count: v.servers, n: formatNumber(v.servers, 0) })}
                </span>
                <VersionBadge status={v.version_status} phase={v.support?.phase} />
                <SupportText support={v.support} />
              </li>
            ))}
          </ul>
          {c && (c.state === 'failed' || c.state === 'backoff') && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="ex-failed" data-step={c.error_step ?? ''}>
                {ti('s3.card.failed', { step: c.error_step ?? '—' })}{' '}
                {serverText(c.error, c.error_l10n, i18n.language)}
              </span>
              <NetCause cause={c.cause} hints={c.hints} className="mt-1" />
            </Notice>
          )}
          {org.stale && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="ex-stale">{ti('s6.card.stale')}</span>
            </Notice>
          )}
        </div>

        <Section
          id="members"
          title={ti('s6.card.members', { n: formatNumber(org.members.length, 0) })}
        >
          <ul className="m-0 flex list-none flex-wrap gap-x-4 gap-y-1 p-0 text-[13.5px]">
            {org.members.map((m) => (
              <li
                key={m.device_id}
                data-testid="ex-member"
                data-removed={m.removed}
                data-self={m.self ? 'true' : undefined}
              >
                <Link
                  to={`/devices/${m.device_id}`}
                  className="text-accent-ink underline underline-offset-2"
                >
                  <bdi dir="ltr">{m.name}</bdi>
                </Link>
                {m.version && (
                  <bdi dir="ltr" className="text-ink-muted">
                    {' '}
                    {m.version}
                  </bdi>
                )}
                {m.removed && (
                  <span className="text-status-warning"> · {ti('s6.card.removed')}</span>
                )}
                {m.self && (
                  <span className="text-ink-muted" data-testid="ex-member-self">
                    {' '}
                    · {ti('s6.card.selfMember')}
                  </span>
                )}
              </li>
            ))}
          </ul>
          {isAdmin && (
            <div>
              <Button size="sm" onClick={() => setMembers(true)} data-testid="ex-members-open">
                {ti('s6.card.membersOpen')}
              </Button>
            </div>
          )}
          {members && <MembersDialog org={org} onClose={() => setMembers(false)} />}
          {org.member_notices.length > 0 && (
            <ul className="m-0 grid list-none gap-0.5 p-0 text-[13px]" data-testid="ex-notices">
              {org.member_notices.map((n) => (
                <li key={`${n.server}-${n.at}`} data-change={n.change}>
                  {ti(`s6.card.notice.${n.change}`, { server: n.server })}{' '}
                  <span className="text-ink-muted">({formatDateTime(n.at)})</span>
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section id="dags" title={ti('s6.card.dags')}>
          {org.dags.length === 0 ? (
            <p className="m-0 text-[13.5px] text-ink-muted">{ti('s6.card.none')}</p>
          ) : (
            <ul className="m-0 grid list-none gap-0.5 p-0 text-[13.5px]">
              {org.dags.map((d) => (
                <li key={d.name} data-testid="ex-dag">
                  <bdi dir="ltr" className="font-medium">
                    {d.name}
                  </bdi>{' '}
                  <span className="text-ink-muted">
                    · {ti('s6.bind.servers', { count: d.servers, n: formatNumber(d.servers, 0) })} ·{' '}
                    {d.cluster_binding_id !== null
                      ? ti('s6.card.dagCluster')
                      : ti('s6.card.dagNoCluster')}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section id="notpreferred" title={ti('s6.card.notPreferred')}>
          {org.databases_not_preferred.length === 0 ? (
            <p className="m-0 text-[13.5px] text-ink-muted">{ti('s6.card.allPreferred')}</p>
          ) : (
            <ul className="m-0 grid list-none gap-0.5 p-0 text-[13.5px]">
              {org.databases_not_preferred.map((d) => (
                <li
                  key={d.database}
                  className="text-status-warning"
                  data-testid="ex-notpreferred-row"
                >
                  {ti('s6.card.notPreferredRow', {
                    database: d.database,
                    on: d.mounted_on,
                    preferred: d.preferred,
                  })}
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section id="queues" title={ti('s6.card.queues')}>
          {org.queues.length === 0 ? (
            <p className="m-0 text-[13.5px] text-ink-muted">{ti('s6.card.notRead')}</p>
          ) : (
            <ul className="m-0 grid list-none gap-0.5 p-0 text-[13.5px]">
              {org.queues.map((q) => (
                <li key={q.device_id} data-testid="ex-queue">
                  <bdi dir="ltr">{name(q.device_id)}</bdi>:{' '}
                  {ti('s6.card.queueRow', {
                    total: formatNumber(q.total, 0),
                    poison: formatNumber(q.poison, 0),
                  })}
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section id="certs" title={ti('s6.card.certs')}>
          {org.certificates_expiring.length === 0 ? (
            <p className="m-0 text-[13.5px] text-ink-muted">{ti('s6.card.certsNone')}</p>
          ) : (
            <ul className="m-0 grid list-none gap-0.5 p-0 text-[13.5px]">
              {org.certificates_expiring.map((x) => (
                <li
                  key={`${x.device_id}-${x.port}-${x.subject_cn}`}
                  className={x.days_left <= 0 ? 'text-status-down' : 'text-status-warning'}
                  data-testid="ex-cert"
                >
                  <bdi dir="ltr">{x.subject_cn}</bdi> ·{' '}
                  <bdi dir="ltr">{`${name(x.device_id)}:${x.port}`}</bdi> ·{' '}
                  {x.days_left <= 0
                    ? ti('s6.card.certExpired')
                    : ti('s6.card.certDays', {
                        count: x.days_left,
                        n: formatNumber(x.days_left, 0),
                      })}
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Cmdlets org={org} />
      </div>
    </Card>
  );
}

/** Every organisation card of a device: one per `exchange_org` binding (nothing while OFF). */
export function OrgCards({ deviceId }: { deviceId: number }) {
  const ids = useExchangeBindingIds(deviceId);
  const qs = useQueries({
    queries: ids.map((id) => ({
      queryKey: qkExchange.org(id),
      queryFn: () => exchangeApi.org(id),
      staleTime: 15_000,
    })),
  });
  if (ids.length === 0) return null;
  return (
    <>
      {qs.map((q, i) =>
        q.data ? (
          <OrgCard key={ids[i]} org={q.data} />
        ) : q.error ? (
          <ErrorBox key={ids[i]} error={q.error} />
        ) : null,
      )}
    </>
  );
}
