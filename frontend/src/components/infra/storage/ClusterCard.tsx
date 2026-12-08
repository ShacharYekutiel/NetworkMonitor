// [infra-S2] S2-F3: the "NetApp ONTAP" card of a cluster device page (server layout, `infra_kind =
// service`; architecture § IT.7.11): cluster name, ONTAP version with the version badge and the
// vendor-support phase, the account scope, the collection state (blocked / stale), the privilege
// state with check / accept (an explicit "I accept the risk" step, confirm dialog) / withdraw
// (confirm dialog) — S1 decision 4 applied to ONTAP —, the S1 warning mark, the inventory counts
// per set with the sets whose limit was reached, and links to the binding's tables. Shown while
// `infra_storage` is ON for a device with a storage source; nothing is requested while it is OFF.
import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { infraApi } from '../../../api/infra';
import { orderedSets, qkStorage, storageApi, type StorageSource } from '../../../api/infraStorage';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { Banner } from '../../kit';
import { StatusGlyph } from '../../Status';
import { useToast } from '../../toast';
import { Button, Card, Checkbox, ErrorBox, Modal, Notice } from '../../ui';
import { l10n } from '../../dash/widgetUtil';
import { storageSetName } from './setName';
import { SetCapLine } from './SetCapLine';
import { SupportText } from '../bindings/SupportText';
import { VersionBadge } from '../bindings/VersionBadge';
import { AccountScopeText } from '../credentials/StorageTestDialog';
import { useBindings } from '../server/ServerStrips';
import { viewAnchor } from '../server/ViewsTab';
import { sourceWarning } from '../vsphere/VcenterCard';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';

/** Every storage source of this device (one card each). */
export function ClusterCards({ deviceId }: { deviceId: number }) {
  const on = useInfraFeature('infra_storage').on;
  const q = useQuery({
    queryKey: qkStorage.sources,
    queryFn: storageApi.sources,
    enabled: on,
    staleTime: 30_000,
  });
  if (!on) return null;
  // a 409 (feature switched off meanwhile) or an older server: no card
  if (q.error) return null;
  const mine = (q.data?.items ?? []).filter((s) => s.device_id === deviceId);
  return (
    <>
      {mine.map((s) => (
        <ClusterCard key={s.binding_id} initial={s} />
      ))}
    </>
  );
}

function AcceptDialog({
  source,
  onClose,
  onDone,
}: {
  source: StorageSource;
  onClose: () => void;
  onDone: (s: StorageSource) => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [sure, setSure] = useState(false);
  const [changed, setChanged] = useState(false);
  const accept = useMutation({
    // the digest shown when the button is clicked (the source can be re-read at any time)
    mutationFn: (digest: string) => storageApi.acceptRisk(source.binding_id, digest),
    onSuccess: onDone,
    onError: (e) => {
      // the rights changed (or are no longer beyond read): show the current ones, accept again
      if (isApiError(e) && (e.code === 'privileges_changed' || e.code === 'conflict')) {
        setChanged(true);
        setSure(false);
        void qc.invalidateQueries({ queryKey: qkStorage.source(source.binding_id) });
      }
    },
  });
  const handled =
    isApiError(accept.error) &&
    (accept.error.code === 'privileges_changed' || accept.error.code === 'conflict');
  return (
    <Modal
      open
      title={ti('s2.card.acceptTitle', { name: source.device_name })}
      onClose={onClose}
      testId="sto-accept-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            disabled={!sure || !source.privileges.digest || source.privileges.state !== 'excess'}
            busy={accept.isPending}
            onClick={() => source.privileges.digest && accept.mutate(source.privileges.digest)}
            data-testid="sto-accept-do"
          >
            {ti('s2.card.acceptDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        {changed && (
          <Banner tone="warn" title={ti('s2.card.changed')}>
            <span data-testid="sto-accept-changed" />
          </Banner>
        )}
        <p className="m-0 text-[13.5px]">{ti('s2.card.acceptBody')}</p>
        <PrivilegeReportView report={source.privileges} title={false} source="storage" />
        <Checkbox label={ti('s2.card.acceptCheck')} checked={sure} onChange={setSure} />
        {!handled && <ErrorBox error={accept.error} />}
      </div>
    </Modal>
  );
}

function WithdrawDialog({
  source,
  onClose,
  onDone,
}: {
  source: StorageSource;
  onClose: () => void;
  onDone: (s: StorageSource) => void;
}) {
  const ti = useInfraT();
  const w = useMutation({
    mutationFn: () => storageApi.withdrawRisk(source.binding_id),
    onSuccess: onDone,
  });
  return (
    <Modal
      open
      title={ti('s2.card.withdrawTitle', { name: source.device_name })}
      onClose={onClose}
      testId="sto-withdraw-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={w.isPending}
            onClick={() => w.mutate()}
            data-testid="sto-withdraw-do"
          >
            {ti('s2.card.withdrawDo')}
          </Button>
        </>
      }
    >
      <p className="m-0 text-[13.5px]">{ti('s2.card.withdrawBody')}</p>
      <ErrorBox error={w.error} />
    </Modal>
  );
}

/** The binding's tables (views) as links into the Views tab. */
function ViewLinks({ deviceId, bindingId }: { deviceId: number; bindingId: number }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const b = useBindings(deviceId);
  const binding = b.data?.items.find((x) => x.id === bindingId);
  const tpl = useQuery({
    queryKey: ['infra', 'template', binding?.template_id ?? ''],
    queryFn: () => infraApi.template(binding!.template_id),
    enabled: !!binding && binding.view_ids.length > 0,
    staleTime: 5 * 60_000,
  });
  if (!binding?.view_ids.length) return null;
  const name = (v: string) => {
    const t = tpl.data?.views?.find((x) => x.id === v);
    return (t && l10n(t.title, i18n.language)) || v;
  };
  return (
    <section className="grid gap-1.5" data-testid="sto-views">
      <h3 className="m-0 text-[15px] font-semibold">{ti('s2.card.views')}</h3>
      <ul className="m-0 flex list-none flex-wrap gap-x-4 gap-y-1 p-0 text-[13.5px]">
        {binding.view_ids.map((v) => (
          <li key={v}>
            <Link
              to={`?tab=views#${viewAnchor(bindingId, v)}`}
              className="text-accent-ink underline-offset-2 hover:underline"
              data-testid="sto-view-link"
              data-view={v}
            >
              <bdi dir="auto">{name(v)}</bdi>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function ClusterCard({ initial }: { initial: StorageSource }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const b = initial.binding_id;
  const q = useQuery({
    queryKey: qkStorage.source(b),
    queryFn: () => storageApi.source(b),
    initialData: initial,
    staleTime: 15_000,
  });
  const s = q.data;
  const [dialog, setDialog] = useState<'accept' | 'withdraw' | null>(null);
  const put = (n: StorageSource) => {
    qc.setQueryData(qkStorage.source(b), n);
    void qc.invalidateQueries({ queryKey: qkStorage.sources });
    setDialog(null);
  };
  const check = useMutation({
    mutationFn: () => storageApi.checkPrivileges(b),
    onSuccess: (n) => {
      qc.setQueryData(qkStorage.source(b), n);
      void qc.invalidateQueries({ queryKey: qkStorage.sources });
      toast.push('success', ti('s2.card.checked'));
    },
  });
  const mark = sourceWarning(s);
  const p = s.privileges;
  const blocked = s.collection?.state === 'blocked';
  const sets = orderedSets([...Object.keys(s.counts), ...s.capped.map((c) => c.set)]);
  return (
    <Card title={ti('s2.card.title')}>
      <div className="grid gap-5" data-testid="sto-card" data-binding={b}>
        <div className="grid gap-1.5">
          <div className="flex flex-wrap items-center gap-2 text-[14px]">
            {s.cluster.name && (
              <span className="font-medium" data-testid="sto-cluster">
                <bdi dir="auto">{s.cluster.name}</bdi>
              </span>
            )}
            {s.cluster.version && (
              <bdi dir="ltr" className="text-ink-muted" data-testid="sto-version">
                ONTAP {s.cluster.version}
              </bdi>
            )}
            <VersionBadge status={s.version_status} phase={s.support?.phase} />
            <SupportText support={s.support} />
          </div>
          {s.account.scope && (
            <p className="m-0 text-[13.5px]">
              <AccountScopeText scope={s.account.scope} svm={s.account.svm} />
            </p>
          )}
          {blocked && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="sto-blocked" className="inline-flex items-center gap-1.5">
                <StatusGlyph status="down" size={14} />
                {ti('s2.card.blocked')}
              </span>
            </Notice>
          )}
          {s.stale && !blocked && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="sto-stale">{ti('s2.card.stale')}</span>
            </Notice>
          )}
        </div>

        <section className="grid gap-2" data-testid="sto-privileges">
          {mark && (
            <Banner
              tone={mark === 'privileges_unknown' ? 'warn' : 'down'}
              title={ti(`s1.card.mark.${mark}`)}
            >
              <span data-testid="sto-mark" data-mark={mark}>
                {mark === 'excess_privileges_accepted' && s.risk.accepted_at
                  ? ti('s2.card.accepted', {
                      user: s.risk.accepted_by ?? '—',
                      time: formatDateTime(s.risk.accepted_at),
                    })
                  : ''}
              </span>
            </Banner>
          )}
          <PrivilegeReportView report={p} source="storage" />
          {p.state === 'excess' && s.risk.accepted && !s.risk.current && (
            <p className="m-0 text-[13px] text-status-down" data-testid="sto-accept-old">
              {ti('s2.card.acceptedOld')}
            </p>
          )}
          {isAdmin && (
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                busy={check.isPending}
                onClick={() => check.mutate()}
                data-testid="sto-check"
              >
                {ti('s2.card.check')}
              </Button>
              {p.state === 'excess' && !(s.risk.accepted && s.risk.current) && (
                <Button
                  size="sm"
                  variant="danger"
                  onClick={() => setDialog('accept')}
                  data-testid="sto-accept"
                >
                  {ti('s2.card.accept')}
                </Button>
              )}
              {s.risk.accepted && (
                <Button size="sm" onClick={() => setDialog('withdraw')} data-testid="sto-withdraw">
                  {ti('s2.card.withdraw')}
                </Button>
              )}
            </div>
          )}
          <ErrorBox error={check.error} />
        </section>

        {sets.length > 0 && (
          <section className="grid gap-1.5" data-testid="sto-counts">
            <h3 className="m-0 text-[15px] font-semibold">{ti('s2.card.inventory')}</h3>
            <ul className="m-0 grid list-none grid-cols-1 gap-x-6 gap-y-1 p-0 text-[13.5px] sm:grid-cols-2">
              {sets.map((k) => {
                const capped = s.capped.some((c) => c.set === k);
                return (
                  <li
                    key={k}
                    className="flex min-w-0 items-baseline justify-between gap-3"
                    data-testid="sto-count"
                    data-set={k}
                    data-capped={capped}
                  >
                    <span className="min-w-0">{storageSetName(ti, k)}</span>
                    <span className="num shrink-0 font-medium">
                      {k in s.counts ? formatNumber(s.counts[k], 0) : '—'}
                    </span>
                  </li>
                );
              })}
            </ul>
            {s.capped.length > 0 && (
              <div className="grid gap-1.5" data-testid="sto-capped">
                {s.capped.map((c) => (
                  <SetCapLine
                    key={`${c.set}-${c.limit}`}
                    cap={c}
                    admin={isAdmin}
                    onChanged={() => {
                      toast.push('success', ti('s2.cap.saved'));
                      void qc.invalidateQueries({ queryKey: qkStorage.source(b) });
                      void qc.invalidateQueries({ queryKey: qkStorage.sources });
                    }}
                  />
                ))}
              </div>
            )}
          </section>
        )}

        <ViewLinks deviceId={s.device_id} bindingId={b} />
      </div>
      {dialog === 'accept' && (
        <AcceptDialog source={s} onClose={() => setDialog(null)} onDone={put} />
      )}
      {dialog === 'withdraw' && (
        <WithdrawDialog source={s} onClose={() => setDialog(null)} onDone={put} />
      )}
    </Card>
  );
}
