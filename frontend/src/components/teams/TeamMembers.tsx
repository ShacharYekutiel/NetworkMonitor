// [teams-T] T-F1: the members of a team — a local team: chosen from the users (the complete list is
// saved); a directory team: read-only, with where each came from and the last sync.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../api/endpoints';
import { qkTeams, teamsApi, type Team } from '../../api/teams';
import { useInfraT } from '../../i18n/infra';
import { useToast } from '../toast';
import { Button, Checkbox, ErrorBox, Loading, Modal } from '../ui';

export function TeamMembers({ team, onClose }: { team: Team; onClose: () => void }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const members = useQuery({
    queryKey: qkTeams.members(team.id),
    queryFn: () => teamsApi.members(team.id),
  });
  const local = team.source === 'local';
  const users = useQuery({ queryKey: qk.users, queryFn: endpoints.users, enabled: local });
  const [chosen, setChosen] = useState<number[] | null>(null);
  const current = chosen ?? (members.data?.items ?? []).map((m) => m.user_id);
  const save = useMutation({
    mutationFn: () => teamsApi.setMembers(team.id, current),
    onSuccess: (r) => {
      qc.setQueryData(qkTeams.members(team.id), r);
      void qc.invalidateQueries({ queryKey: qkTeams.all });
      toast.push('success', ti('teams.mem.saved'));
      onClose();
    },
  });
  const fmt = (iso: string) =>
    new Date(iso).toLocaleString(i18n.language === 'he' ? 'he-IL' : 'en-GB', {
      dateStyle: 'short',
      timeStyle: 'short',
    });
  return (
    <Modal
      open
      sheet
      title={`${ti('teams.mem.title')} · ${team.name}`}
      onClose={onClose}
      testId="team-members"
      footer={
        local ? (
          <>
            <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
            <Button
              variant="primary"
              busy={save.isPending}
              onClick={() => save.mutate()}
              data-testid="members-save"
            >
              {ti('teams.mem.save')}
            </Button>
          </>
        ) : undefined
      }
    >
      {members.isLoading || (local && users.isLoading) ? (
        <Loading />
      ) : local ? (
        <div className="grid gap-1.5">
          <p className="m-0 mb-1 text-[13px] text-ink-muted">{ti('teams.mem.manual')}</p>
          {(users.data?.items ?? []).map((u) => (
            <Checkbox
              key={u.id}
              label={
                <>
                  <bdi dir="ltr">{u.username}</bdi>
                  {!u.is_active && (
                    <span className="ms-1.5 text-ink-muted">({ti('teams.mem.inactive')})</span>
                  )}
                </>
              }
              checked={current.includes(u.id)}
              onChange={(on) =>
                setChosen(on ? [...current, u.id] : current.filter((x) => x !== u.id))
              }
            />
          ))}
        </div>
      ) : (
        <div className="grid gap-2">
          <p className="m-0 text-[13px] text-ink-muted">{ti('teams.mem.directory')}</p>
          <ul className="m-0 grid list-none gap-1 p-0">
            {(members.data?.items ?? []).map((m) => (
              <li
                key={m.user_id}
                className="flex flex-wrap items-baseline gap-x-2 rounded-lg px-2 py-1.5 hover:bg-chip"
                data-testid="member-row"
              >
                <bdi dir="ltr" className="font-medium">
                  {m.username}
                </bdi>
                {m.display_name && <bdi className="text-ink-muted">{m.display_name}</bdi>}
                <span className="text-[12.5px] text-ink-muted">
                  · {ti(`teams.mem.origin.${m.origin}`)}
                </span>
                {m.synced_at && (
                  <span className="text-[12.5px] text-ink-muted">
                    · {ti('teams.mem.synced', { time: fmt(m.synced_at) })}
                  </span>
                )}
                {!m.is_active && (
                  <span className="text-[12.5px] text-ink-muted">· {ti('teams.mem.inactive')}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      <ErrorBox error={members.error ?? save.error} />
    </Modal>
  );
}
