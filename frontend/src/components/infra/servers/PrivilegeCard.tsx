// [infra-S3] S3-F3: the Windows account's rights on one server (api.md § [infra-S3] `WinrmHost`,
// `/api/infra/servers/{device_id}/privileges/{check,accept}`; architecture § IT.8.6), as S2's cluster
// card: the privilege report (`source="winrm"`), who accepted the risk and when, an acceptance that no
// longer covers today's rights, and for admins "check now", "accept the risk…" (an explicit "I accept
// the risk" step in a dialog; the digest shown is the one sent; 409 privileges_changed / conflict →
// the card is read again and the user accepts again) and "withdraw…" (confirm). Viewers see the
// state, no actions. `useWinrmHost` is asked only while `infra_servers` is ON; a 404 (no `winrm`
// binding) shows nothing.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../../api/client';
import { qkServers, serversApi, type WinrmHost } from '../../../api/infraServers';
import { useAuth } from '../../../hooks/auth';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime } from '../../../lib/format';
import { Banner } from '../../kit';
import { useToast } from '../../toast';
import { Button, Checkbox, ErrorBox, Modal } from '../../ui';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';

/** The server's WinRM host row; disabled while the feature is OFF (no request) or not a server. */
export function useWinrmHost(deviceId: number, enabled = true) {
  const on = useInfraFeature('infra_servers').on;
  return useQuery({
    queryKey: qkServers.host(deviceId),
    queryFn: () => serversApi.host(deviceId),
    enabled: on && enabled,
    // 404 = no winrm binding: not an error worth retrying
    retry: false,
    staleTime: 15_000,
  });
}

function AcceptDialog({
  host,
  onClose,
  onDone,
}: {
  host: WinrmHost;
  onClose: () => void;
  onDone: (h: WinrmHost) => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [sure, setSure] = useState(false);
  const [changed, setChanged] = useState(false);
  const accept = useMutation({
    // the digest on screen when the button is clicked (the host can be re-read at any time)
    mutationFn: (digest: string) => serversApi.acceptRisk(host.device_id, digest),
    onSuccess: onDone,
    onError: (e) => {
      if (isApiError(e) && (e.code === 'privileges_changed' || e.code === 'conflict')) {
        setChanged(true);
        setSure(false);
        void qc.invalidateQueries({ queryKey: qkServers.host(host.device_id) });
      }
    },
  });
  const handled =
    isApiError(accept.error) &&
    (accept.error.code === 'privileges_changed' || accept.error.code === 'conflict');
  const p = host.privileges;
  return (
    <Modal
      open
      title={ti('s3.card.acceptTitle', { name: host.device_name })}
      onClose={onClose}
      testId="win-accept-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            disabled={!sure || !p.digest || p.state !== 'excess'}
            busy={accept.isPending}
            onClick={() => p.digest && accept.mutate(p.digest)}
            data-testid="win-accept-do"
          >
            {ti('s2.card.acceptDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        {changed && (
          <Banner tone="warn" title={ti('s2.card.changed')}>
            <span data-testid="win-accept-changed" />
          </Banner>
        )}
        <p className="m-0 text-[13.5px]">{ti('s3.card.acceptBody')}</p>
        <PrivilegeReportView report={p} title={false} source="winrm" />
        <Checkbox label={ti('s2.card.acceptCheck')} checked={sure} onChange={setSure} />
        {!handled && <ErrorBox error={accept.error} />}
      </div>
    </Modal>
  );
}

function WithdrawDialog({
  host,
  onClose,
  onDone,
}: {
  host: WinrmHost;
  onClose: () => void;
  onDone: (h: WinrmHost) => void;
}) {
  const ti = useInfraT();
  const w = useMutation({
    mutationFn: () => serversApi.withdrawRisk(host.device_id),
    onSuccess: onDone,
  });
  return (
    <Modal
      open
      title={ti('s2.card.withdrawTitle', { name: host.device_name })}
      onClose={onClose}
      testId="win-withdraw-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={w.isPending}
            onClick={() => w.mutate()}
            data-testid="win-withdraw-do"
          >
            {ti('s2.card.withdrawDo')}
          </Button>
        </>
      }
    >
      <p className="m-0 text-[13.5px]">{ti('s3.card.withdrawBody')}</p>
      <ErrorBox error={w.error} />
    </Modal>
  );
}

export function PrivilegeCard({ host }: { host: WinrmHost }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [dialog, setDialog] = useState<'accept' | 'withdraw' | null>(null);
  const d = host.device_id;
  const put = (n: WinrmHost) => {
    qc.setQueryData(qkServers.host(d), n);
    void qc.invalidateQueries({ queryKey: [...qkServers.all, 'list'] });
    setDialog(null);
  };
  const check = useMutation({
    mutationFn: () => serversApi.checkPrivileges(d),
    onSuccess: (n) => {
      put(n);
      toast.push('success', ti('s3.card.checked'));
    },
  });
  const p = host.privileges;
  const r = host.risk;
  return (
    <section className="grid gap-2" data-testid="win-privileges" data-state={p.state}>
      <h3 className="m-0 text-[15px] font-semibold">{ti('s3.card.privTitle')}</h3>
      {r.accepted && r.current && (
        <Banner tone="down" title={ti('s3.card.acceptedMark')}>
          <span data-testid="win-accepted">
            {r.accepted_at
              ? ti('s2.card.accepted', {
                  user: r.accepted_by ?? '—',
                  time: formatDateTime(r.accepted_at),
                })
              : ''}
          </span>
        </Banner>
      )}
      <PrivilegeReportView report={p} title={false} source="winrm" />
      {p.state === 'excess' && r.accepted && !r.current && (
        <p className="m-0 text-[13px] text-status-down" data-testid="win-accept-old">
          {ti('s2.card.acceptedOld')}
        </p>
      )}
      {isAdmin && (
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            busy={check.isPending}
            onClick={() => check.mutate()}
            data-testid="win-check"
          >
            {ti('s3.card.check')}
          </Button>
          {p.state === 'excess' && !(r.accepted && r.current) && (
            <Button
              size="sm"
              variant="danger"
              onClick={() => setDialog('accept')}
              data-testid="win-accept"
            >
              {ti('s2.card.accept')}
            </Button>
          )}
          {r.accepted && (
            <Button size="sm" onClick={() => setDialog('withdraw')} data-testid="win-withdraw">
              {ti('s2.card.withdraw')}
            </Button>
          )}
        </div>
      )}
      <ErrorBox error={check.error} />
      {dialog === 'accept' && (
        <AcceptDialog host={host} onClose={() => setDialog(null)} onDone={put} />
      )}
      {dialog === 'withdraw' && (
        <WithdrawDialog host={host} onClose={() => setDialog(null)} onDone={put} />
      )}
    </section>
  );
}
