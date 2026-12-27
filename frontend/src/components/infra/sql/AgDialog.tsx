// [infra-S5] S5-F4: the availability-group device offer (owner item 22; api.md § [infra-S5]
// `POST /api/infra/sql/{binding_id}/ag/{ag}/device`; architecture § IT.10.9). Confirm-only: the
// device is created with the listener's DNS name as its host, in the replica's own group, and every
// bound replica is linked to it (`member_of`). Nothing is editable here; an AG without a listener
// cannot be offered (no host). An AG device that already exists (409 conflict) reads the instance
// again. [1.11 stage D] there is no instance read any more (H1): the panel shows the last check, so a
// created device is written into it, and a conflict runs the check again. Admins only; while `infra_sql_ag_device_auto` is ON the server creates it on its own.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../../api/client';
import { endpoints, qk } from '../../../api/endpoints';
import { qkSql, sqlApi, type SqlSource } from '../../../api/infraSql';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { useToast } from '../../toast';
import { Button, ErrorBox, Modal, Notice } from '../../ui';

export type AgOffer = { ag: string; listener: string | null };

/** The request body: the replica's group; the host is the listener (the server's default). */
export const agDeviceBody = (groupId: number) => ({ group_id: groupId });

export function AgDialog({
  source: s,
  offer,
  onClose,
}: {
  source: SqlSource;
  offer: AgOffer;
  onClose: () => void;
}) {
  const ti = useInfraT();
  const toast = useToast();
  const qc = useQueryClient();
  const dev = useQuery({
    queryKey: qk.device(s.device_id),
    queryFn: () => endpoints.device(s.device_id),
  });
  const groupId = dev.data?.group_id ?? null;
  const group = useQuery({
    queryKey: qk.group(groupId ?? 0),
    queryFn: () => endpoints.group(groupId!),
    enabled: groupId !== null,
  });
  const create = useMutation({
    mutationFn: (body: { group_id: number }) => sqlApi.agDevice(s.binding_id, offer.ag, body),
    onSuccess: (r) => {
      toast.push(
        'success',
        ti('s5.ag.created', { count: r.linked_replicas, n: formatNumber(r.linked_replicas, 0) }),
      );
      qc.setQueryData<SqlSource | null>(qkSql.source(s.binding_id), (old) =>
        old
          ? {
              ...old,
              ag: old.ag.map((a) => (a.ag === offer.ag ? { ...a, device_id: r.device_id } : a)),
            }
          : old,
      );
      void qc.invalidateQueries({ queryKey: qk.tree });
      onClose();
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'conflict')
        void sqlApi
          .checkPrivileges(s.binding_id)
          .then((n) => qc.setQueryData(qkSql.source(s.binding_id), n))
          .catch(() => undefined);
    },
  });
  const exists = isApiError(create.error) && create.error.code === 'conflict';
  const noHost = !offer.listener;
  return (
    <Modal
      open
      onClose={onClose}
      title={ti('s5.ag.title', { ag: offer.ag })}
      testId="sql-ag-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            disabled={noHost || groupId === null || exists}
            busy={create.isPending}
            onClick={() => groupId !== null && create.mutate(agDeviceBody(groupId))}
            data-testid="sql-ag-create"
          >
            {ti('s5.ag.create')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3 text-[13.5px]">
        <p className="m-0">{ti('s5.ag.body')}</p>
        <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
          <dt className="text-ink-muted">{ti('s5.ag.name')}</dt>
          <dd className="m-0 min-w-0 break-words">
            <bdi dir="ltr">{offer.ag}</bdi>
          </dd>
          <dt className="text-ink-muted">{ti('s5.ag.host')}</dt>
          <dd className="m-0 min-w-0 break-words" data-testid="sql-ag-host">
            {offer.listener ? (
              <bdi dir="ltr" className="font-mono text-[12.5px]">
                {offer.listener}
              </bdi>
            ) : (
              <span className="text-ink-muted">—</span>
            )}
          </dd>
          <dt className="text-ink-muted">{ti('s5.ag.group')}</dt>
          <dd className="m-0 min-w-0 break-words" data-testid="sql-ag-group">
            {group.data?.name ?? '…'}
          </dd>
        </dl>
        <p className="m-0 text-xs text-ink-muted">{ti('s5.ag.note')}</p>
        {noHost && (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="sql-ag-nolistener">{ti('s5.ag.noListener')}</span>
          </Notice>
        )}
        {exists ? (
          <Notice tone="neutral" className="text-[13px]">
            <span data-testid="sql-ag-exists">{ti('s5.ag.exists')}</span>
          </Notice>
        ) : (
          <ErrorBox error={create.error} />
        )}
      </div>
    </Modal>
  );
}
