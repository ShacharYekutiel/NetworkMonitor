// [teams-T] T-F1: Settings › Users › Teams (admins; feature `teams` ON): the teams, a new / edit
// form, members, and deleting with the dashboards choice (409 team_has_dashboards).
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../api/client';
import { qkTeams, teamsApi, type Team } from '../../api/teams';
import { useInfraT } from '../../i18n/infra';
import { ActionRow, RADIO } from '../kit';
import { UsersIcon } from '../icons';
import { Button, Chip, ConfirmDialog, Empty, ErrorBox, GroupList, Loading, Modal } from '../ui';
import { TeamForm } from './TeamForm';
import { TeamMembers } from './TeamMembers';

function DeleteTeam({ team, onClose }: { team: Team; onClose: () => void }) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [choice, setChoice] = useState<'personal' | 'delete'>('personal');
  const [count, setCount] = useState<number | null>(null);
  const del = useMutation({
    mutationFn: (dash?: 'personal' | 'delete') => teamsApi.remove(team.id, dash),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkTeams.all });
      void qc.invalidateQueries({ queryKey: ['dashboards'] });
      onClose();
    },
    onError: (e) => {
      if (isApiError(e) && e.code === 'team_has_dashboards')
        setCount(Number(e.details?.[0]?.count ?? 0));
    },
  });
  if (count === null)
    return (
      <ConfirmDialog
        open
        title={ti('teams.del.title', { name: team.name })}
        message={ti('teams.del.body')}
        busy={del.isPending}
        error={del.error}
        onConfirm={() => del.mutate(undefined)}
        onClose={onClose}
      />
    );
  return (
    <Modal
      open
      title={ti('teams.del.title', { name: team.name })}
      onClose={onClose}
      testId="team-delete-dashboards"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={del.isPending}
            onClick={() => del.mutate(choice)}
            data-testid="team-delete-confirm"
          >
            {ti('teams.del.confirm')}
          </Button>
        </>
      }
    >
      <div className="grid gap-2 text-[14.5px]" role="radiogroup">
        <p className="m-0 text-sm">{ti('teams.del.dash', { count })}</p>
        {(['personal', 'delete'] as const).map((c) => (
          <label key={c} className="flex items-center gap-2">
            <input
              type="radio"
              className={RADIO}
              name="team-dash"
              checked={choice === c}
              onChange={() => setChoice(c)}
            />
            {ti(c === 'personal' ? 'teams.del.toPersonal' : 'teams.del.delete')}
          </label>
        ))}
      </div>
    </Modal>
  );
}

export function TeamsTab() {
  const ti = useInfraT();
  const q = useQuery({ queryKey: qkTeams.all, queryFn: () => teamsApi.list() });
  const [form, setForm] = useState<Team | 'new' | null>(null);
  const [members, setMembers] = useState<Team | null>(null);
  const [deleting, setDeleting] = useState<Team | null>(null);
  const items = q.data?.items ?? [];
  return (
    <div data-testid="teams-tab">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <p className="m-0 max-w-[640px] text-sm text-ink-muted">{ti('teams.intro')}</p>
        <Button variant="primary" onClick={() => setForm('new')} data-testid="team-add">
          {ti('teams.add')}
        </Button>
      </div>
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} className="mb-3" />
      {q.data && !items.length && <Empty>{ti('teams.none')}</Empty>}
      {items.length > 0 && (
        <GroupList label={ti('teams.title')}>
          {items.map((t) => (
            <ActionRow
              key={t.id}
              testId="team-row"
              wrap
              icon={<UsersIcon size={18} />}
              onClick={() => setMembers(t)}
              title={<bdi>{t.name}</bdi>}
              subtitle={
                <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span>{ti(`teams.source.${t.source}`)}</span>
                  <span>· {ti('teams.members', { count: t.member_count })}</span>
                  <span>· {ti('teams.dashboards', { count: t.dashboard_count })}</span>
                  {t.directory_missing && (
                    <Chip
                      className="!h-6 bg-status-warning-soft text-status-warning"
                      title={ti('teams.missing')}
                    >
                      {ti('teams.missing')}
                    </Chip>
                  )}
                </span>
              }
              end={
                <>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => setForm(t)}
                    data-testid="team-edit"
                  >
                    {ti('teams.edit')}
                  </Button>
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={() => setDeleting(t)}
                    data-testid="team-remove"
                  >
                    {ti('teams.remove')}
                  </Button>
                </>
              }
            />
          ))}
        </GroupList>
      )}
      {form && <TeamForm team={form === 'new' ? null : form} onClose={() => setForm(null)} />}
      {members && <TeamMembers team={members} onClose={() => setMembers(null)} />}
      {deleting && <DeleteTeam team={deleting} onClose={() => setDeleting(null)} />}
    </div>
  );
}
