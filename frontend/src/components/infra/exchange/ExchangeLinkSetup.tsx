// [1.11 stage D] (H1, api.md § [1.11 stage D] "What is removed") the Exchange organisation card is
// gone; its sensors are on the generic device page. What sets up or unblocks collection stays, on the
// organisation's link in the device's Templates tab (admins):
//  - "Confirm servers…": the organisation's servers from the stored set (GET …/members/preview, no
//    remote call), the same editor as the bind dialog, then POST …/members (new devices go to the
//    organisation device's group);
//  - the management-cmdlet account's rights: "Check now" (POST …/privileges/check), "Accept the
//    risk…" (explicit step, the digest shown is the one sent; 409 → check again), "Withdraw…".
// Running the cmdlets at all is a risk accepted on the device's PowerShell collection sensor
// (components/infra/sensors/RiskAcceptanceCard.tsx), no longer an opt-in here.
import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../../api/client';
import { endpoints, qk } from '../../../api/endpoints';
import {
  EXCHANGE_CMDLETS,
  exchangeApi,
  qkExchange,
  type ExchangeCmdlets,
  type ExchangeMemberItem,
} from '../../../api/infraExchange';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { Banner } from '../../kit';
import { StatusGlyph } from '../../Status';
import { useToast } from '../../toast';
import { Button, Checkbox, ErrorBox, Loading, Modal, Notice } from '../../ui';
import {
  ExchangeMembersEditor,
  exchangeBindInvalid,
  exchangeMembersBody,
  initialExchangeChoice,
  type ExchangeBindChoice,
} from '../bindings/ExchangeBindBlock';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';

/** Collection of the cmdlets waits: an excess account, the protection on, no acceptance of today's. */
export const cmdletsBlocked = (c: ExchangeCmdlets) =>
  c.privileges.state === 'excess' && c.privileges.blocking && !(c.risk.accepted && c.risk.current);

const cmdletsKey = (bindingId: number) => [...qkExchange.org(bindingId), 'cmdlets'] as const;

type Org = { bindingId: number; deviceId: number; name: string };

/** Re-confirm the members (lead ruling): stored set → editor → POST …/members. */
function MembersDialog({ org, onClose }: { org: Org; onClose: () => void }) {
  const ti = useInfraT();
  const toast = useToast();
  const qc = useQueryClient();
  const pv = useQuery({
    queryKey: qkExchange.membersPreview(org.bindingId),
    queryFn: () => exchangeApi.membersPreview(org.bindingId),
  });
  const dev = useQuery({
    queryKey: qk.device(org.deviceId),
    queryFn: () => endpoints.device(org.deviceId),
  });
  const [edited, setEdited] = useState<ExchangeBindChoice | null>(null);
  const rows = { servers: pv.data?.items ?? [] };
  const value = edited ?? initialExchangeChoice(rows);
  // a created server goes to the organisation device's group: confirm waits for the device's answer
  const groupPending =
    !dev.data && exchangeMembersBody(rows, value, null).some((i) => i.action === 'create');
  const confirm = useMutation({
    mutationFn: (items: ExchangeMemberItem[]) => exchangeApi.members(org.bindingId, items),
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
      title={ti('s6.card.membersTitle', { name: org.name })}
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
  c,
  onClose,
  onDone,
}: {
  org: Org;
  c: ExchangeCmdlets;
  onClose: () => void;
  onDone: (c: ExchangeCmdlets) => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [sure, setSure] = useState(false);
  const [changed, setChanged] = useState(false);
  const p = c.privileges;
  const accept = useMutation({
    mutationFn: (digest: string) => exchangeApi.acceptRisk(org.bindingId, digest),
    onSuccess: onDone,
    onError: (e) => {
      if (isApiError(e) && (e.code === 'privileges_changed' || e.code === 'conflict')) {
        setChanged(true);
        setSure(false);
        // no read endpoint: a fresh check brings today's rights (and digest) on screen
        void exchangeApi
          .checkPrivileges(org.bindingId)
          .then((n) => qc.setQueryData(cmdletsKey(org.bindingId), n))
          .catch(() => undefined);
      }
    },
  });
  const handled =
    isApiError(accept.error) &&
    (accept.error.code === 'privileges_changed' || accept.error.code === 'conflict');
  return (
    <Modal
      open
      title={ti('s6.card.acceptTitle', { name: org.name })}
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

/** The cmdlet account's rights after a check of this page (nothing is fetched on its own). */
function Rights({ org }: { org: Org }) {
  const ti = useInfraT();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery<ExchangeCmdlets | null>({
    queryKey: cmdletsKey(org.bindingId),
    queryFn: () => null,
    enabled: false,
    staleTime: Infinity,
  });
  const [dialog, setDialog] = useState<'accept' | 'withdraw' | null>(null);
  const put = (n: ExchangeCmdlets) => {
    qc.setQueryData(cmdletsKey(org.bindingId), n);
    setDialog(null);
  };
  const check = useMutation({
    mutationFn: () => exchangeApi.checkPrivileges(org.bindingId),
    onSuccess: (n) => {
      put(n);
      toast.push('success', ti('s6.card.checked'));
    },
  });
  const withdraw = useMutation({
    mutationFn: () => exchangeApi.withdrawRisk(org.bindingId),
    onSuccess: put,
  });
  const c = q.data ?? null;
  const r = c?.risk;
  return (
    <section className="grid gap-2" data-testid="ex-cmdlets" data-checked={c ? 'true' : 'false'}>
      <h3 className="m-0 text-[15px] font-semibold">{ti('s6.card.cmdletsTitle')}</h3>
      {!c && <p className="m-0 text-[13px] text-ink-muted">{ti('s6.setup.rightsIntro')}</p>}
      {c && cmdletsBlocked(c) && (
        <Notice tone="warning" className="text-[13px]">
          <span data-testid="ex-cmdlets-blocked" className="inline-flex items-start gap-1.5">
            <span className="mt-0.5 shrink-0">
              <StatusGlyph status="down" size={14} />
            </span>
            {ti('s6.card.blocked')}
          </span>
        </Notice>
      )}
      {c && r?.accepted && r.current && (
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
      {c && <PrivilegeReportView report={c.privileges} title={false} source="exchange" />}
      {c && c.privileges.state === 'excess' && r?.accepted && !r.current && (
        <p className="m-0 text-[13px] text-status-down" data-testid="ex-accept-old">
          {ti('s2.card.acceptedOld')}
        </p>
      )}
      {c && (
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
      )}
      {c && <CmdletList />}
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          busy={check.isPending}
          onClick={() => check.mutate()}
          data-testid="ex-check"
        >
          {ti('s6.card.check')}
        </Button>
        {c && c.privileges.state === 'excess' && !(r?.accepted && r.current) && (
          <Button
            size="sm"
            variant="danger"
            onClick={() => setDialog('accept')}
            data-testid="ex-accept"
          >
            {ti('s2.card.accept')}
          </Button>
        )}
        {c && r?.accepted && (
          <Button size="sm" onClick={() => setDialog('withdraw')} data-testid="ex-withdraw">
            {ti('s2.card.withdraw')}
          </Button>
        )}
      </div>
      <ErrorBox error={check.error} />
      {dialog === 'accept' && c && (
        <AcceptDialog org={org} c={c} onClose={() => setDialog(null)} onDone={put} />
      )}
      {dialog === 'withdraw' && (
        <Modal
          open
          title={ti('s2.card.withdrawTitle', { name: org.name })}
          onClose={() => setDialog(null)}
          testId="ex-withdraw-dialog"
          footer={
            <>
              <Button onClick={() => setDialog(null)}>{ti('dash.set.cancel')}</Button>
              <Button
                variant="danger"
                busy={withdraw.isPending}
                onClick={() => withdraw.mutate()}
                data-testid="ex-withdraw-do"
              >
                {ti('s2.card.withdrawDo')}
              </Button>
            </>
          }
        >
          <p className="m-0 text-[13.5px]">{ti('s6.card.withdrawBody')}</p>
          <ErrorBox error={withdraw.error} />
        </Modal>
      )}
    </section>
  );
}

/** The setup of an Exchange organisation link (Templates tab, admins). */
export function ExchangeLinkSetup({
  bindingId,
  deviceId,
  name,
}: {
  bindingId: number;
  deviceId: number;
  name: string;
}) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const [members, setMembers] = useState(false);
  if (!isAdmin) return null;
  const org = { bindingId, deviceId, name };
  return (
    <section
      className="grid gap-3"
      data-testid="link-setup-exchange"
      aria-label={ti('s6.setup.title')}
    >
      <div className="text-[13px] font-medium text-ink-muted">{ti('s6.setup.title')}</div>
      <div className="grid gap-1.5">
        <p className="m-0 text-[13px] text-ink-muted">{ti('s6.setup.membersIntro')}</p>
        <div>
          <Button size="sm" onClick={() => setMembers(true)} data-testid="ex-members-open">
            {ti('s6.card.membersOpen')}
          </Button>
        </div>
      </div>
      {members && <MembersDialog org={org} onClose={() => setMembers(false)} />}
      <Rights org={org} />
    </section>
  );
}
