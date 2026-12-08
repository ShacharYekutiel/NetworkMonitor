// [dash-D1] D1-F10: the dashboard's "more" menu in the view: shared with everyone (admins), team
// members may edit (team dashboards: creator or admin), export, delete (with the wall-screen
// confirmation of 409 dashboard_on_kiosk).
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../api/client';
import { dashApi, qkDash, type Dashboard } from '../../api/dashboards';
import { useInfraT } from '../../i18n/infra';
import { Popover } from '../kit';
import { useToast } from '../toast';
import { ConfirmDialog, ErrorBox, Switch } from '../ui';

export function DashMenu({ d }: { d: Dashboard }) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const toast = useToast();
  const navigate = useNavigate();
  const [confirm, setConfirm] = useState<null | 'delete' | { screens: string[] }>(null);
  const patch = useMutation({
    mutationFn: (body: { shared_all: boolean } | { team_can_edit: boolean }) =>
      dashApi.patch(d.id, body),
    onSuccess: (x) => {
      qc.setQueryData(qkDash.one(d.id), x);
      void qc.invalidateQueries({ queryKey: ['dashboards', 'list'] });
    },
  });
  const del = useMutation({
    mutationFn: (confirmKiosk: boolean) => dashApi.remove(d.id, confirmKiosk),
    onSuccess: () => {
      setConfirm(null);
      qc.removeQueries({ queryKey: qkDash.one(d.id) });
      void qc.invalidateQueries({ queryKey: ['dashboards', 'list'] });
      toast.push('success', ti('dash.vmenu.deleted'));
      navigate('/dashboards');
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'dashboard_on_kiosk')
        setConfirm({
          screens: (e.details ?? []).map((x) => String((x as { name?: unknown }).name ?? '')),
        });
    },
  });
  const isTeam = d.owner.kind === 'team';
  const row = 'flex items-center justify-between gap-4 rounded-lg px-2 py-2';
  return (
    <>
      <Popover
        label={ti('dash.vmenu.open')}
        button={<span aria-hidden="true">⋯</span>}
        testId="dash-menu"
        panelClassName="w-[min(320px,90vw)] !p-2"
      >
        <div className="grid gap-1 text-[14px]">
          {d.rights.can_share && (
            <label className={row}>
              <span>{ti('dash.vmenu.share')}</span>
              <Switch
                checked={d.shared_all}
                label={ti('dash.vmenu.share')}
                disabled={patch.isPending}
                onChange={(v) => patch.mutate({ shared_all: v })}
              />
            </label>
          )}
          {isTeam && d.rights.can_set_team_edit && (
            <label className={row}>
              <span>{ti('dash.vmenu.teamEdit')}</span>
              <Switch
                checked={d.team_can_edit}
                label={ti('dash.vmenu.teamEdit')}
                disabled={patch.isPending}
                onChange={(v) => patch.mutate({ team_can_edit: v })}
              />
            </label>
          )}
          <a
            href={dashApi.exportUrl(d.id)}
            download
            className="rounded-lg px-2 py-2 text-ink no-underline hover:bg-chip"
            data-testid="dash-export"
          >
            {ti('dash.vmenu.export')}
          </a>
          {d.rights.can_delete && (
            <button
              type="button"
              className="rounded-lg px-2 py-2 text-start text-status-down hover:bg-chip"
              onClick={() => setConfirm('delete')}
              data-testid="dash-delete"
            >
              {ti('dash.vmenu.delete')}
            </button>
          )}
          <ErrorBox error={patch.error} />
        </div>
      </Popover>
      <ConfirmDialog
        open={confirm === 'delete'}
        title={ti('dash.vmenu.deleteTitle')}
        message={ti('dash.vmenu.deleteBody', { name: d.name })}
        busy={del.isPending}
        error={isApiError(del.error) && del.error.code === 'dashboard_on_kiosk' ? null : del.error}
        onConfirm={() => del.mutate(false)}
        onClose={() => setConfirm(null)}
      />
      <ConfirmDialog
        open={!!confirm && typeof confirm === 'object'}
        title={ti('dash.vmenu.kioskTitle')}
        message={ti('dash.vmenu.kioskBody', {
          screens: confirm && typeof confirm === 'object' ? confirm.screens.join(', ') : '',
        })}
        confirmLabel={ti('dash.vmenu.deleteAnyway')}
        busy={del.isPending}
        onConfirm={() => del.mutate(true)}
        onClose={() => setConfirm(null)}
      />
    </>
  );
}
