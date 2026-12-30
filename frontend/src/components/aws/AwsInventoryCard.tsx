// [1.10] Settings → AWS → *AWS inventory*, shown only while `cloud_inventory` is ON: the accounts
// with regions, last refresh and status (per-region error codes, truncated listings, the
// account-level error explained, the last Test); Edit, Test, Refresh now, Delete; *Add account*,
// *Refresh all now*; the expected IAM policy; the Limits section. /api/cloud/status is polled every 10 s only while a refresh runs or waits.
import { Fragment, useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import type { Settings } from '../../api/types';
import type {
  CloudAccount,
  CloudInventoryStatus,
  CloudStatusAccount,
} from '../../api/typesAwsInventory';
import { useAuth } from '../../hooks/auth';
import {
  accountErrorKey,
  accountHealth,
  regionProblems,
  type AccountHealth,
} from '../../lib/awsInventory';
import { formatDateTime } from '../../lib/format';
import { cardAnchor } from '../../lib/settingsIndex';
import { STATUS_SOFT, statusClass } from '../../lib/status';
import { PlusIcon } from '../icons';
import { StatusGlyph } from '../Status';
import { useToast } from '../toast';
import {
  Button,
  Card,
  ConfirmDialog,
  cx,
  Empty,
  ErrorBox,
  Loading,
  Notice,
  Table,
  td,
  th,
} from '../ui';
import { AwsInventoryAccountForm } from './AwsInventoryAccountForm';
import { AwsInventoryLimits } from './AwsInventoryLimits';
import {
  AwsInventoryPolicyPanel,
  AwsInventoryTestDialog,
  LastTestSummary,
} from './AwsInventoryTest';

export const INVENTORY_POLL_MS = 10_000;

const HEALTH_STATUS: Record<AccountHealth, string> = {
  ok: 'up',
  errors: 'down',
  never: 'unknown',
  running: 'warning',
  queued: 'warning',
  disabled: 'paused',
};

/** Something is refreshing or waiting: keep polling the status. */
export function inventoryBusy(s: CloudInventoryStatus | undefined): boolean {
  return !!s && (s.running || s.accounts.some((a) => a.running || a.queued));
}

function HealthChip({ health }: { health: AccountHealth }) {
  const { t } = useTranslation();
  const status = HEALTH_STATUS[health];
  return (
    <span
      className={cx(
        'inline-flex h-[22px] items-center gap-1 whitespace-nowrap rounded-full pe-2 ps-1.5 text-xs font-semibold',
        statusClass(status, STATUS_SOFT),
      )}
      data-health={health}
    >
      <StatusGlyph status={status} />
      {t(`awsInventory.health.${health}`)}
    </span>
  );
}

/** Account error explained and the regions with error codes / truncated listings (codes only). */
function AccountDetails({ a, live }: { a: CloudAccount; live: CloudStatusAccount | undefined }) {
  const { t } = useTranslation();
  const st = live?.status ?? a.status;
  const problems = regionProblems(st);
  const err = st?.error ?? null;
  if (!err && !problems.length && !a.last_test) return null;
  return (
    <div className="space-y-1.5 text-xs" data-testid="inv-details">
      {err && (
        <p className="text-status-down" data-account-error={err}>
          <bdi dir="ltr" className="font-mono">
            {err}
          </bdi>
          {' — '}
          {t(`awsInventory.accountError.${accountErrorKey(err)}`, {
            account: st?.identity?.account ?? '—',
            expected: a.account_id,
          })}
        </p>
      )}
      {problems.map((p) => (
        <div key={p.region} data-region={p.region}>
          <bdi dir="ltr" className="font-mono font-semibold">
            {p.region}
          </bdi>
          {p.errors.length > 0 && (
            <ul className="ms-4 list-disc">
              {p.errors.map(([action, code]) => (
                <li key={action} data-region-error={action}>
                  <bdi dir="ltr" className="font-mono">
                    {action}: {code}
                  </bdi>
                </li>
              ))}
            </ul>
          )}
          {p.truncated.length > 0 && (
            <p className="ms-4 text-status-warning" data-truncated={p.region}>
              {t('awsInventory.details.truncated')}{' '}
              <bdi dir="ltr" className="font-mono">
                {p.truncated.join(', ')}
              </bdi>
            </p>
          )}
        </div>
      ))}
      {a.last_test && <LastTestSummary lt={a.last_test} />}
    </div>
  );
}

export function AwsInventoryCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const { isAdmin } = useAuth();
  const q = useQuery({
    queryKey: qkAwsInventory.accounts,
    queryFn: endpointsAwsInventory.accounts,
  });
  const status = useQuery({
    queryKey: qkAwsInventory.status,
    queryFn: endpointsAwsInventory.status,
    refetchInterval: (query) => (inventoryBusy(query.state.data) ? INVENTORY_POLL_MS : false),
  });
  const [editing, setEditing] = useState<{ id: number | null } | null>(null);
  const [deleting, setDeleting] = useState<CloudAccount | null>(null);
  const [testing, setTesting] = useState<number | null>(null);
  const [runningMsg, setRunningMsg] = useState(false);
  const reload = () => {
    void qc.invalidateQueries({ queryKey: qkAwsInventory.accounts });
    void qc.invalidateQueries({ queryKey: qkAwsInventory.status });
  };
  const del = useMutation({
    mutationFn: (id: number) => endpointsAwsInventory.deleteAccount(id),
    onSuccess: () => {
      setDeleting(null);
      reload();
      toast.push('success', t('common.deleted'));
    },
  });
  const refresh = useMutation({
    mutationFn: (accountId: string | undefined) => endpointsAwsInventory.refresh(accountId),
    onMutate: () => setRunningMsg(false),
    onSuccess: (r) => {
      toast.push(
        r.started ? 'success' : 'info',
        t(r.started ? 'awsInventory.refresh.started' : 'awsInventory.refresh.notStarted'),
      );
      void qc.invalidateQueries({ queryKey: qkAwsInventory.status });
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'conflict') {
        setRunningMsg(true);
        void qc.invalidateQueries({ queryKey: qkAwsInventory.status });
      }
    },
  });
  const list = q.data ?? [];
  const live = new Map((status.data?.accounts ?? []).map((x) => [x.id, x]));
  const testingAccount = testing !== null ? (list.find((a) => a.id === testing) ?? null) : null;
  const current = editing?.id != null ? (list.find((a) => a.id === editing.id) ?? null) : null;
  const busy = inventoryBusy(status.data);
  // a refresh that just finished changed the accounts' stored status: reread them
  const wasBusy = useRef(false);
  useEffect(() => {
    if (wasBusy.current && !busy) void qc.invalidateQueries({ queryKey: qkAwsInventory.accounts });
    wasBusy.current = busy;
  }, [busy, qc]);
  const refreshError =
    isApiError(refresh.error) && refresh.error.code === 'conflict' ? null : refresh.error;

  return (
    <Card
      title={t('awsInventory.title')}
      anchor={cardAnchor('awsInventory')}
      actions={
        isAdmin ? (
          <>
            <Button
              size="sm"
              onClick={() => refresh.mutate(undefined)}
              busy={refresh.isPending && refresh.variables === undefined}
              disabled={list.length === 0}
              data-testid="inv-refresh-all"
            >
              {t('awsInventory.refresh.all')}
            </Button>
            <Button
              size="sm"
              variant="primary"
              onClick={() => setEditing({ id: null })}
              data-testid="inv-add"
            >
              <PlusIcon size={12} /> {t('awsInventory.accounts.add')}
            </Button>
          </>
        ) : undefined
      }
      bodyClassName="p-0"
    >
      <div data-testid="inv-card">
        <p className="px-[22px] pb-2 text-xs text-ink-muted">{t('awsInventory.intro')}</p>
        {busy && (
          <p className="px-[22px] pb-2 text-xs text-status-warning" data-testid="inv-busy">
            {t('awsInventory.refresh.inProgress')}
          </p>
        )}
        {runningMsg && (
          <Notice tone="warning" className="mx-4 mb-2 text-[13.5px]">
            <span role="alert" data-testid="inv-refresh-running">
              {t('awsInventory.refresh.running')}
            </span>
          </Notice>
        )}
        {q.isLoading && <Loading />}
        <ErrorBox error={q.error ?? refreshError} className="m-4" />
        {q.data && list.length === 0 && <Empty>{t('awsInventory.accounts.empty')}</Empty>}
        {list.length > 0 && (
          <Table>
            <thead>
              <tr>
                <th className={th}>{t('awsInventory.col.name')}</th>
                <th className={th}>{t('awsInventory.col.accountId')}</th>
                <th className={th}>{t('awsInventory.col.regions')}</th>
                <th className={th}>{t('awsInventory.col.enabled')}</th>
                <th className={th}>{t('awsInventory.col.lastRefresh')}</th>
                <th className={th}>{t('awsInventory.col.status')}</th>
                {isAdmin && <th className={th} />}
              </tr>
            </thead>
            <tbody>
              {list.map((a) => {
                const l = live.get(a.id);
                const last = l?.last_refresh ?? a.status?.last_refresh ?? null;
                return (
                  <Fragment key={a.id}>
                    <tr data-account={a.account_id}>
                      <td className={cx(td, 'font-medium')}>{a.name}</td>
                      <td className={td}>
                        <bdi dir="ltr" className="font-mono text-xs">
                          {a.account_id}
                        </bdi>
                      </td>
                      <td className={cx(td, 'max-w-[16rem] text-xs')}>
                        {a.all_regions ? (
                          t('awsInventory.allRegions')
                        ) : (
                          <bdi dir="ltr" className="break-words font-mono">
                            {a.regions.join(', ')}
                          </bdi>
                        )}
                      </td>
                      <td className={cx(td, 'text-xs')}>
                        {a.enabled ? t('common.yes') : t('common.no')}
                      </td>
                      <td className={cx(td, 'text-xs')}>{last ? formatDateTime(last) : '—'}</td>
                      <td className={td}>
                        <HealthChip health={accountHealth(a, l)} />
                      </td>
                      {isAdmin && (
                        <td className={cx(td, 'text-end')}>
                          <div className="flex flex-wrap justify-end gap-1">
                            <Button
                              size="sm"
                              onClick={() => setEditing({ id: a.id })}
                              data-testid="inv-edit"
                            >
                              {t('common.edit')}
                            </Button>
                            <Button
                              size="sm"
                              onClick={() => setTesting(a.id)}
                              data-testid="inv-row-test"
                            >
                              {t('awsInventory.test.button')}
                            </Button>
                            <Button
                              size="sm"
                              disabled={!a.enabled}
                              busy={refresh.isPending && refresh.variables === a.account_id}
                              onClick={() => refresh.mutate(a.account_id)}
                              data-testid="inv-refresh"
                            >
                              {t('awsInventory.refresh.now')}
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => setDeleting(a)}
                              data-testid="inv-delete"
                            >
                              {t('common.delete')}
                            </Button>
                          </div>
                        </td>
                      )}
                    </tr>
                    {(a.status?.error ||
                      l?.status?.error ||
                      a.last_test ||
                      regionProblems(l?.status ?? a.status).length > 0) && (
                      <tr data-account-details={a.account_id}>
                        <td className={cx(td, 'pt-0')} colSpan={isAdmin ? 7 : 6}>
                          <AccountDetails a={a} live={l} />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </Table>
        )}
        <AwsInventoryPolicyPanel />
        {isAdmin && (
          <details className="border-t border-line" data-anchor="inv-limits">
            <summary
              className="cursor-pointer select-none px-[22px] py-3 text-sm font-semibold"
              data-testid="inv-limits-toggle"
            >
              {t('awsInventory.limits.title')}
            </summary>
            <div className="px-[22px] pb-5">
              <AwsInventoryLimits settings={settings} />
            </div>
          </details>
        )}
      </div>
      {editing && (editing.id === null || current) && (
        <AwsInventoryAccountForm
          key={editing.id ?? 'new'}
          account={current}
          onClose={() => setEditing(null)}
          onSaved={(r) => {
            qc.setQueryData<CloudAccount[]>(qkAwsInventory.accounts, (old) => [
              ...(old ?? []).filter((x) => x.id !== r.id),
              r,
            ]);
            setEditing(null);
          }}
        />
      )}
      {testingAccount && (
        <AwsInventoryTestDialog account={testingAccount} onClose={() => setTesting(null)} />
      )}
      <ConfirmDialog
        open={!!deleting}
        title={t('common.delete')}
        message={deleting ? t('awsInventory.accounts.deleteConfirm', { name: deleting.name }) : ''}
        onConfirm={() => deleting && del.mutate(deleting.id)}
        onClose={() => {
          setDeleting(null);
          del.reset();
        }}
        busy={del.isPending}
        error={del.error}
      />
    </Card>
  );
}
