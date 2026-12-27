// [1.11 stage D] (H1, api.md § [1.11 stage D] "What is removed") the SQL Server instance card is
// gone; its sensors are on the generic device page. What sets up or unblocks collection stays, on the
// link in the device's Templates tab: the login's rights — "Check now" (POST …/privileges/check,
// whose answer is the instance as the server reads it), "Accept the risk…" (an explicit "I accept
// the risk" step; the digest shown is the one sent; 409 privileges_changed / conflict → check again)
// and "Withdraw…" —, and the availability-group device offer (POST …/ag/{ag}/device) for an AG
// replica. There is no read of the instance any more (GET /api/infra/sql/{id} answers 404): the
// panel shows what the last check of this page answered. Admins only. No statement text is shown.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../../api/client';
import { databasesSkippedOf, qkSql, sqlApi, type SqlSource } from '../../../api/infraSql';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { Banner } from '../../kit';
import { StatusGlyph } from '../../Status';
import { useToast } from '../../toast';
import { Button, Checkbox, ErrorBox, Modal, Notice } from '../../ui';
import { AgList, topologyKey } from '../bindings/SqlBindBlock';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { AgDialog, type AgOffer } from './AgDialog';

/** A source is blocked: an excess login, the protection on, and no acceptance of today's rights. */
export const sqlBlocked = (s: SqlSource) =>
  s.privileges.state === 'excess' && s.privileges.blocking && !(s.risk.accepted && s.risk.current);

function AcceptDialog({
  s,
  onClose,
  onDone,
}: {
  s: SqlSource;
  onClose: () => void;
  onDone: (n: SqlSource) => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [sure, setSure] = useState(false);
  const [changed, setChanged] = useState(false);
  const accept = useMutation({
    // the digest on screen when the button is clicked
    mutationFn: (digest: string) => sqlApi.acceptRisk(s.binding_id, digest),
    onSuccess: onDone,
    onError: (e) => {
      if (isApiError(e) && (e.code === 'privileges_changed' || e.code === 'conflict')) {
        setChanged(true);
        setSure(false);
        // no read endpoint: a fresh check brings today's rights (and digest) on screen
        void sqlApi
          .checkPrivileges(s.binding_id)
          .then((n) => qc.setQueryData(qkSql.source(s.binding_id), n))
          .catch(() => undefined);
      }
    },
  });
  const handled =
    isApiError(accept.error) &&
    (accept.error.code === 'privileges_changed' || accept.error.code === 'conflict');
  const p = s.privileges;
  return (
    <Modal
      open
      title={ti('s5.card.acceptTitle', { name: s.device_name })}
      onClose={onClose}
      testId="sql-accept-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            disabled={!sure || !p.digest || p.state !== 'excess'}
            busy={accept.isPending}
            onClick={() => p.digest && accept.mutate(p.digest)}
            data-testid="sql-accept-do"
          >
            {ti('s2.card.acceptDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        {changed && (
          <Banner tone="warn" title={ti('s2.card.changed')}>
            <span data-testid="sql-accept-changed" />
          </Banner>
        )}
        <p className="m-0 text-[13.5px]">{ti('s5.card.acceptBody')}</p>
        <PrivilegeReportView report={p} title={false} source="db" />
        <Checkbox label={ti('s2.card.acceptCheck')} checked={sure} onChange={setSure} />
        {!handled && <ErrorBox error={accept.error} />}
      </div>
    </Modal>
  );
}

function WithdrawDialog({
  s,
  onClose,
  onDone,
}: {
  s: SqlSource;
  onClose: () => void;
  onDone: (n: SqlSource) => void;
}) {
  const ti = useInfraT();
  const w = useMutation({ mutationFn: () => sqlApi.withdrawRisk(s.binding_id), onSuccess: onDone });
  return (
    <Modal
      open
      title={ti('s2.card.withdrawTitle', { name: s.device_name })}
      onClose={onClose}
      testId="sql-withdraw-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={w.isPending}
            onClick={() => w.mutate()}
            data-testid="sql-withdraw-do"
          >
            {ti('s2.card.withdrawDo')}
          </Button>
        </>
      }
    >
      <p className="m-0 text-[13.5px]">{ti('s5.card.withdrawBody')}</p>
      <ErrorBox error={w.error} />
    </Modal>
  );
}

function SqlPrivileges({ s }: { s: SqlSource }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [dialog, setDialog] = useState<'accept' | 'withdraw' | null>(null);
  const put = (n: SqlSource) => {
    qc.setQueryData(qkSql.source(n.binding_id), n);
    setDialog(null);
  };
  const check = useMutation({
    mutationFn: () => sqlApi.checkPrivileges(s.binding_id),
    onSuccess: (n) => {
      put(n);
      toast.push('success', ti('s5.card.checked'));
    },
  });
  const p = s.privileges;
  const r = s.risk;
  return (
    <section className="grid gap-2" data-testid="sql-privileges" data-state={p.state}>
      <h3 className="m-0 text-[15px] font-semibold">{ti('s5.card.privTitle')}</h3>
      {r.accepted && r.current && (
        <Banner tone="down" title={ti('s5.card.acceptedMark')}>
          <span data-testid="sql-accepted">
            {r.accepted_at
              ? ti('s2.card.accepted', {
                  user: r.accepted_by ?? '—',
                  time: formatDateTime(r.accepted_at),
                })
              : ''}
          </span>
        </Banner>
      )}
      {/* the skip-rule count is the card's own line below (with the setting's link) */}
      <PrivilegeReportView report={p} title={false} source="db" omitNotes={['databases_skipped']} />
      {/* [infra-S5] owner item 40: databases the skip rule kept the check out of (a count only;
          [1.11 stage D] the setting is no longer shown) */}
      {databasesSkippedOf(p) !== null && (
        <p
          className="m-0 text-[13px] text-ink-muted"
          data-testid="sql-dbs-skipped"
          data-n={databasesSkippedOf(p)}
        >
          {ti('s5.card.dbsSkipped', {
            count: databasesSkippedOf(p)!,
            n: formatNumber(databasesSkippedOf(p)!, 0),
          })}
        </p>
      )}
      {p.state === 'excess' && r.accepted && !r.current && (
        <p className="m-0 text-[13px] text-status-down" data-testid="sql-accept-old">
          {ti('s2.card.acceptedOld')}
        </p>
      )}
      {isAdmin && (
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            busy={check.isPending}
            onClick={() => check.mutate()}
            data-testid="sql-check"
          >
            {ti('s5.card.check')}
          </Button>
          {p.state === 'excess' && !(r.accepted && r.current) && (
            <Button
              size="sm"
              variant="danger"
              onClick={() => setDialog('accept')}
              data-testid="sql-accept"
            >
              {ti('s2.card.accept')}
            </Button>
          )}
          {r.accepted && (
            <Button size="sm" onClick={() => setDialog('withdraw')} data-testid="sql-withdraw">
              {ti('s2.card.withdraw')}
            </Button>
          )}
        </div>
      )}
      <ErrorBox error={check.error} />
      {dialog === 'accept' && <AcceptDialog s={s} onClose={() => setDialog(null)} onDone={put} />}
      {dialog === 'withdraw' && (
        <WithdrawDialog s={s} onClose={() => setDialog(null)} onDone={put} />
      )}
    </section>
  );
}

/** The answer of the last check on this page (no read endpoint: nothing is fetched). */
function useCheckedSource(bindingId: number) {
  return useQuery<SqlSource | null>({
    queryKey: qkSql.source(bindingId),
    queryFn: () => null,
    enabled: false,
    staleTime: Infinity,
  });
}

/**
 * The setup of a SQL Server instance link (Templates tab, admins): the rights check with accept /
 * withdraw, and the AG device offer of an availability-group replica.
 */
export function SqlLinkSetup({ bindingId }: { bindingId: number }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const src = useCheckedSource(bindingId);
  const [agOffer, setAgOffer] = useState<AgOffer | null>(null);
  const check = useMutation({
    mutationFn: () => sqlApi.checkPrivileges(bindingId),
    onSuccess: (n) => {
      qc.setQueryData(qkSql.source(bindingId), n);
      toast.push('success', ti('s5.card.checked'));
    },
  });
  if (!isAdmin) return null;
  const s = src.data ?? null;
  const inst = s?.about?.instance_name ?? null;
  const withAg = !!s && (s.topology === 'ag_replica' || s.topology === 'fci_ag');
  return (
    <section className="grid gap-2" data-testid="link-setup-sql" aria-label={ti('s5.setup.title')}>
      <div className="text-[13px] font-medium text-ink-muted">{ti('s5.setup.title')}</div>
      {!s ? (
        <>
          <p className="m-0 text-[13px] text-ink-muted">{ti('s5.setup.intro')}</p>
          <div>
            <Button
              size="sm"
              busy={check.isPending}
              onClick={() => check.mutate()}
              data-testid="sql-check"
            >
              {ti('s5.card.check')}
            </Button>
          </div>
          <ErrorBox error={check.error} />
        </>
      ) : (
        <>
          {sqlBlocked(s) && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="sql-blocked" className="inline-flex items-start gap-1.5">
                <span className="mt-0.5 shrink-0">
                  <StatusGlyph status="down" size={14} />
                </span>
                {ti('s5.card.blocked')}
              </span>
            </Notice>
          )}
          <SqlPrivileges s={s} />
          {withAg && (
            <section
              className="grid gap-1.5"
              data-testid="sql-topology"
              data-topology={topologyKey(s.topology, inst)}
            >
              <h3 className="m-0 text-[15px] font-semibold">{ti('s5.topo.title')}</h3>
              <AgList
                ags={s.ag}
                testId="sql-ag"
                action={(a) => (
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setAgOffer(a)}
                    data-testid="sql-ag-offer"
                  >
                    {ti('s5.ag.offer')}
                  </Button>
                )}
              />
              {agOffer && <AgDialog source={s} offer={agOffer} onClose={() => setAgOffer(null)} />}
            </section>
          )}
        </>
      )}
    </section>
  );
}
