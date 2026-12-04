// [dash-D1] D1-F9: the earlier versions of a dashboard (newest first) and "Restore" (a new revision
// with that definition and name; If-Match of the current revision).
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import { dashApi, qkDash, type Dashboard, type DashboardRevision } from '../../api/dashboards';
import { useInfraT } from '../../i18n/infra';
import { useToast } from '../toast';
import { Button, ConfirmDialog, ErrorBox, Loading, Modal } from '../ui';

export function Revisions({ d, onClose }: { d: Dashboard; onClose: () => void }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const toast = useToast();
  const qc = useQueryClient();
  const [pick, setPick] = useState<DashboardRevision | null>(null);
  const q = useQuery({ queryKey: qkDash.revisions(d.id), queryFn: () => dashApi.revisions(d.id) });
  const fmt = (iso: string) =>
    new Date(iso).toLocaleString(i18n.language === 'he' ? 'he-IL' : 'en-GB', {
      dateStyle: 'short',
      timeStyle: 'short',
    });
  const restore = useMutation({
    // the revision on screen at the click (the dashboard is refreshed live): passed, not read here
    mutationFn: (a: { n: number; revision: number }) => dashApi.restore(d.id, a.n, a.revision),
    onSuccess: (saved) => {
      qc.setQueryData(qkDash.one(d.id), saved);
      void qc.invalidateQueries({ queryKey: qkDash.revisions(d.id) });
      toast.push('success', ti('dash.rev.restored'));
      setPick(null);
      onClose();
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'dashboard_changed') {
        toast.push('error', ti('dash.changedElsewhere'));
        void qc.invalidateQueries({ queryKey: qkDash.one(d.id) });
        void qc.invalidateQueries({ queryKey: qkDash.revisions(d.id) });
        setPick(null);
      }
    },
  });
  const items = q.data?.items ?? [];
  return (
    <>
      <Modal open sheet title={ti('dash.rev.title')} onClose={onClose} testId="revisions">
        {q.isLoading ? (
          <Loading />
        ) : q.error ? (
          <ErrorBox error={q.error} />
        ) : items.length <= 1 ? (
          <p className="m-0 text-sm text-ink-muted">{ti('dash.rev.empty')}</p>
        ) : (
          <ul className="m-0 grid list-none gap-1 p-0">
            {items.map((r) => (
              <li
                key={r.revision}
                data-testid="revision"
                className="flex items-center gap-3 rounded-lg px-3 py-2 hover:bg-chip"
              >
                <span className="grid min-w-0 flex-1">
                  <span dir="auto" className="truncate font-medium">
                    {r.name}
                  </span>
                  <span className="text-[13px] text-ink-muted">
                    {ti('dash.rev.meta', {
                      name: r.saved_by_name ?? '—',
                      time: fmt(r.saved_at),
                      count: r.widget_count,
                    })}
                  </span>
                </span>
                {r.revision === d.revision ? (
                  <span className="text-[13px] text-ink-muted">{ti('dash.rev.current')}</span>
                ) : (
                  <Button size="sm" onClick={() => setPick(r)} data-testid="revision-restore">
                    {ti('dash.rev.restore')}
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
      </Modal>
      <ConfirmDialog
        open={!!pick}
        title={ti('dash.rev.restoreTitle')}
        message={ti('dash.rev.restoreBody', { time: pick ? fmt(pick.saved_at) : '' })}
        confirmLabel={ti('dash.rev.restore')}
        busy={restore.isPending}
        error={restore.error}
        onConfirm={() => pick && restore.mutate({ n: pick.revision, revision: d.revision })}
        onClose={() => setPick(null)}
      />
    </>
  );
}
