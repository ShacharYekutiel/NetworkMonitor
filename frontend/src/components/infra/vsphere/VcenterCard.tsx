// [infra-S1] S1-F3: the "VMware" card of a vCenter (or standalone ESXi) device page (architecture
// § IT.6.10): version and collection state, inventory counts with a link to the VM list, the privilege
// state with check / accept (an explicit "I accept the risk" step) / withdraw (owner decision 4), the
// host devices summary with the "confirm hosts" dialog (owner decision 2), the inventory conditions and
// the promotion rules. Shown while `infra_virtualization` is ON for a device with a vSphere source;
// nothing is requested while the feature is OFF.
import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../../api/client';
import {
  qkVcenter,
  qkVsphere,
  vcenterApi,
  vsphereApi,
  type VsphereSource,
} from '../../../api/infraVsphere';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber } from '../../../lib/format';
import { Banner } from '../../kit';
import { useToast } from '../../toast';
import { Button, Card, Checkbox, ErrorBox, Loading, Modal, Notice, buttonClass } from '../../ui';
import { HostsChooser, type HostsValue } from '../bindings/VsphereBindBlock';
import { VersionBadge } from '../bindings/VersionBadge';
import { SupportText } from '../bindings/SupportText';
import { ConditionsSettings } from './ConditionsSettings';
import { PrivilegeReportView } from './PrivilegeReport';
import { PromotionRules } from './PromotionRules';

/** The permanent warning mark of a source (api.md `Device.infra_warnings`, derived from the source;
 * [infra-S2] the same rule for a storage source). */
export function sourceWarning(
  s: Pick<VsphereSource, 'privileges' | 'risk'>,
): 'excess_privileges_accepted' | 'excess_privileges' | 'privileges_unknown' | null {
  if (s.privileges.state === 'unknown') return 'privileges_unknown';
  if (s.privileges.state !== 'excess') return null;
  if (s.risk.accepted && s.risk.current) return 'excess_privileges_accepted';
  return s.privileges.blocking ? null : 'excess_privileges';
}

/** Every vSphere source of this device (one card each). */
export function VcenterCards({ deviceId }: { deviceId: number }) {
  const on = useInfraFeature('infra_virtualization').on;
  const q = useQuery({
    queryKey: qkVsphere.sources,
    queryFn: vsphereApi.sources,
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
        <VcenterCard key={s.binding_id} initial={s} />
      ))}
    </>
  );
}

function AcceptDialog({
  source,
  onClose,
  onDone,
}: {
  source: VsphereSource;
  onClose: () => void;
  onDone: (s: VsphereSource) => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [sure, setSure] = useState(false);
  const [changed, setChanged] = useState(false);
  const accept = useMutation({
    // the digest shown when the button is clicked (the source can be re-read at any time)
    mutationFn: (digest: string) => vcenterApi.acceptRisk(source.binding_id, digest),
    onSuccess: onDone,
    onError: (e) => {
      if (isApiError(e) && e.code === 'privileges_changed') {
        setChanged(true);
        setSure(false);
        void qc.invalidateQueries({ queryKey: qkVcenter.source(source.binding_id) });
      }
    },
  });
  return (
    <Modal
      open
      title={ti('s1.card.acceptTitle', { name: source.device_name })}
      onClose={onClose}
      testId="vc-accept-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            disabled={!sure || !source.privileges.digest}
            busy={accept.isPending}
            onClick={() => source.privileges.digest && accept.mutate(source.privileges.digest)}
            data-testid="vc-accept-do"
          >
            {ti('s1.card.acceptDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        {changed && (
          <Banner tone="warn" title={ti('s1.card.changed')}>
            <span data-testid="vc-accept-changed" />
          </Banner>
        )}
        <p className="m-0 text-[13.5px]">{ti('s1.card.acceptBody')}</p>
        <PrivilegeReportView report={source.privileges} title={false} />
        <Checkbox label={ti('s1.card.acceptCheck')} checked={sure} onChange={setSure} />
        {!(isApiError(accept.error) && accept.error.code === 'privileges_changed') && (
          <ErrorBox error={accept.error} />
        )}
      </div>
    </Modal>
  );
}

function WithdrawDialog({
  source,
  onClose,
  onDone,
}: {
  source: VsphereSource;
  onClose: () => void;
  onDone: (s: VsphereSource) => void;
}) {
  const ti = useInfraT();
  const w = useMutation({
    mutationFn: () => vcenterApi.withdrawRisk(source.binding_id),
    onSuccess: onDone,
  });
  return (
    <Modal
      open
      title={ti('s1.card.withdrawTitle', { name: source.device_name })}
      onClose={onClose}
      testId="vc-withdraw-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={w.isPending}
            onClick={() => w.mutate()}
            data-testid="vc-withdraw-do"
          >
            {ti('s1.card.withdrawDo')}
          </Button>
        </>
      }
    >
      <p className="m-0 text-[13.5px]">{ti('s1.card.withdrawBody')}</p>
      <ErrorBox error={w.error} />
    </Modal>
  );
}

function HostsConfirmDialog({
  source,
  onClose,
  onDone,
}: {
  source: VsphereSource;
  onClose: () => void;
  onDone: (s: VsphereSource) => void;
}) {
  const ti = useInfraT();
  const toast = useToast();
  const pv = useQuery({
    queryKey: qkVcenter.hosts(source.binding_id),
    queryFn: () => vcenterApi.hostsPreview(source.binding_id),
  });
  const [v, setV] = useState<HostsValue>({
    hostsNow: true,
    groupId: source.hosts.group_id,
    autoAdd: source.hosts.auto_add,
    overrides: {},
  });
  // the body is built by the click handler from the preview and choices on screen
  const confirm = useMutation({
    mutationFn: (body: Parameters<typeof vcenterApi.hostsConfirm>[1]) =>
      vcenterApi.hostsConfirm(source.binding_id, body),
    onSuccess: (r) => {
      toast.push(
        'success',
        ti('s1.hostsCard.done', { created: r.created, linked: r.linked, skipped: r.skipped }),
      );
      onDone(r.source);
    },
  });
  return (
    <Modal
      open
      wide
      title={ti('s1.hostsCard.confirmTitle', { name: source.device_name })}
      onClose={onClose}
      testId="vc-hosts-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            disabled={!pv.data || v.groupId === null}
            busy={confirm.isPending}
            onClick={() => {
              if (!pv.data || v.groupId === null) return;
              const overrides = Object.fromEntries(
                Object.entries(v.overrides).filter(([ref, c]) =>
                  pv.data.items.some((h) => h.ref === ref && h.proposed !== c),
                ),
              );
              confirm.mutate({
                group_id: v.groupId,
                auto_add: v.autoAdd,
                ...(Object.keys(overrides).length ? { overrides } : {}),
              });
            }}
            data-testid="vc-hosts-do"
          >
            {ti('s1.hostsCard.confirmDo')}
          </Button>
        </>
      }
    >
      {pv.isLoading && <Loading />}
      <ErrorBox error={pv.error} />
      {pv.data && <HostsChooser hosts={pv.data} value={v} onChange={setV} withNow={false} />}
      <ErrorBox error={confirm.error} />
    </Modal>
  );
}

export function VcenterCard({ initial }: { initial: VsphereSource }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const b = initial.binding_id;
  const q = useQuery({
    queryKey: qkVcenter.source(b),
    queryFn: () => vcenterApi.source(b),
    initialData: initial,
    staleTime: 15_000,
  });
  const s = q.data;
  const [dialog, setDialog] = useState<'accept' | 'withdraw' | 'hosts' | null>(null);
  const put = (n: VsphereSource) => {
    qc.setQueryData(qkVcenter.source(b), n);
    void qc.invalidateQueries({ queryKey: qkVsphere.sources });
    setDialog(null);
  };
  const check = useMutation({
    mutationFn: () => vcenterApi.checkPrivileges(b),
    onSuccess: (n) => {
      qc.setQueryData(qkVcenter.source(b), n);
      toast.push('success', ti('s1.card.checked'));
    },
  });
  const mark = sourceWarning(s);
  const p = s.privileges;
  const c = s.counts;
  return (
    <Card
      title={ti('s1.card.title')}
      actions={
        <Link
          to={`/infra/vms?source=${b}`}
          className={buttonClass('secondary', 'sm')}
          data-testid="vc-open-list"
        >
          {ti('s1.card.openList')}
        </Link>
      }
    >
      <div className="grid gap-5" data-testid="vc-card" data-binding={b}>
        <div className="grid gap-1.5">
          <div className="flex flex-wrap items-center gap-2 text-[14px]">
            {s.api_type && (
              <span className="font-medium">{ti(`s1.card.apiType.${s.api_type}`)}</span>
            )}
            {s.version && (
              <bdi dir="ltr" className="text-ink-muted">
                {s.version}
                {s.build ? ` (${s.build})` : ''}
              </bdi>
            )}
            <VersionBadge status={s.version_status} phase={s.support?.phase} />
            <SupportText support={s.support} />
          </div>
          <p className="m-0 text-[13px] text-ink-muted" data-testid="vc-counts">
            {ti('s1.card.counts', {
              vm: formatNumber(c.vm, 0),
              promoted: formatNumber(c.promoted_vm, 0),
              removed: formatNumber(c.removed_vm, 0),
              // [1.9] owner round §4: templates apart from VMs (an older server: 0)
              template: formatNumber(c.template ?? 0, 0),
              removedTemplate: formatNumber(c.removed_template ?? 0, 0),
              host: formatNumber(c.host, 0),
              cluster: formatNumber(c.cluster, 0),
              datastore: formatNumber(c.datastore, 0),
            })}
          </p>
          <p className="m-0 text-[13px] text-ink-muted">
            {s.last_update_at
              ? ti('s1.card.lastUpdate', { time: formatDateTime(s.last_update_at) })
              : ti('s1.card.never')}
          </p>
          {s.stale && (
            <Notice tone="warning" className="text-[13px]">
              <span data-testid="vc-stale">{ti('s1.card.stale')}</span>
            </Notice>
          )}
        </div>

        <section className="grid gap-2" data-testid="vc-privileges">
          {mark && (
            <Banner
              tone={mark === 'privileges_unknown' ? 'warn' : 'down'}
              title={ti(`s1.card.mark.${mark}`)}
            >
              <span data-testid="vc-mark" data-mark={mark}>
                {mark === 'excess_privileges_accepted' && s.risk.accepted_at
                  ? ti('s1.card.accepted', {
                      user: s.risk.accepted_by ?? '—',
                      time: formatDateTime(s.risk.accepted_at),
                    })
                  : ''}
              </span>
            </Banner>
          )}
          <PrivilegeReportView report={p} />
          {p.state === 'excess' && s.risk.accepted && !s.risk.current && (
            <p className="m-0 text-[13px] text-status-down" data-testid="vc-accept-old">
              {ti('s1.card.acceptedOld')}
            </p>
          )}
          {isAdmin && (
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                busy={check.isPending}
                onClick={() => check.mutate()}
                data-testid="vc-check"
              >
                {ti('s1.card.check')}
              </Button>
              {p.state === 'excess' && !(s.risk.accepted && s.risk.current) && (
                <Button
                  size="sm"
                  variant="danger"
                  onClick={() => setDialog('accept')}
                  data-testid="vc-accept"
                >
                  {ti('s1.card.accept')}
                </Button>
              )}
              {s.risk.accepted && (
                <Button size="sm" onClick={() => setDialog('withdraw')} data-testid="vc-withdraw">
                  {ti('s1.card.withdraw')}
                </Button>
              )}
            </div>
          )}
          <ErrorBox error={check.error} />
        </section>

        {s.api_type !== 'HostAgent' && (
          <section className="grid gap-1.5" data-testid="vc-hosts">
            <h3 className="m-0 text-[15px] font-semibold">{ti('s1.hostsCard.title')}</h3>
            {!s.hosts.confirmed ? (
              <p className="m-0 text-[13.5px]" data-testid="vc-hosts-unconfirmed">
                {ti('s1.hostsCard.notConfirmed')}
              </p>
            ) : (
              <p className="m-0 text-[13.5px]" data-testid="vc-hosts-summary">
                {ti('s1.hostsCard.summary', {
                  devices: formatNumber(s.hosts.devices, 0),
                  group: s.hosts.group_name ?? '—',
                  auto: ti(s.hosts.auto_add ? 's1.hostsCard.yes' : 's1.hostsCard.no'),
                })}
              </p>
            )}
            {s.hosts.needs_decision > 0 && (
              <p className="m-0 text-[13px] text-status-warning">
                {ti('s1.hostsCard.needsDecision', { count: s.hosts.needs_decision })}
              </p>
            )}
            {s.hosts.not_added_limit > 0 && (
              <p className="m-0 text-[13px] text-status-warning" data-testid="vc-hosts-limit">
                {ti('s1.hostsCard.overLimit', {
                  count: s.hosts.not_added_limit,
                  cap: formatNumber(s.hosts.cap, 0),
                })}
              </p>
            )}
            {s.hosts.removed_with_device > 0 && (
              <p className="m-0 text-[13px] text-ink-muted">
                {ti('s1.hostsCard.removed', { count: s.hosts.removed_with_device })}
              </p>
            )}
            {isAdmin && (
              <div>
                <Button size="sm" onClick={() => setDialog('hosts')} data-testid="vc-hosts-confirm">
                  {ti('s1.hostsCard.confirm')}
                </Button>
              </div>
            )}
          </section>
        )}

        <ConditionsSettings bindingId={b} admin={isAdmin} />
        <PromotionRules bindingId={b} admin={isAdmin} />
      </div>
      {dialog === 'accept' && (
        <AcceptDialog source={s} onClose={() => setDialog(null)} onDone={put} />
      )}
      {dialog === 'withdraw' && (
        <WithdrawDialog source={s} onClose={() => setDialog(null)} onDone={put} />
      )}
      {dialog === 'hosts' && (
        <HostsConfirmDialog source={s} onClose={() => setDialog(null)} onDone={put} />
      )}
    </Card>
  );
}
