// [dash-D1] D1-F10: deleting a user who owns personal dashboards (409 user_has_dashboards): delete
// them, give them to a user, or give them to a team (owner rule 4: the choice is the admin's).
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { dashApi } from '../../api/dashboards';
import { endpoints, qk } from '../../api/endpoints';
import type { User } from '../../api/types';
import { useInfraT } from '../../i18n/infra';
import { RADIO } from '../kit';
import { Button, ErrorBox, Field, Modal, Select } from '../ui';

type Choice = 'delete' | 'user' | 'team';

export function UserDeleteDashboards({
  user,
  count,
  onDone,
  onClose,
}: {
  user: User;
  count: number;
  onDone: () => void;
  onClose: () => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const [choice, setChoice] = useState<Choice>('delete');
  const [toUser, setToUser] = useState<number | null>(null);
  const [toTeam, setToTeam] = useState<number | null>(null);
  const users = useQuery({ queryKey: qk.users, queryFn: endpoints.users });
  const teams = useQuery({ queryKey: ['teams', 'all'], queryFn: dashApi.teams, retry: false });
  const others = (users.data?.items ?? []).filter((u) => u.id !== user.id && u.is_active);
  const teamItems = teams.data?.items ?? [];
  const del = useMutation({
    mutationFn: () =>
      dashApi.deleteUser(
        user.id,
        choice === 'delete'
          ? { dashboards: 'delete' }
          : choice === 'user'
            ? { dashboards: 'transfer', to_user_id: toUser! }
            : { dashboards: 'transfer', to_team_id: toTeam! },
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.users });
      onDone();
    },
  });
  const ready = choice === 'delete' || (choice === 'user' ? toUser !== null : toTeam !== null);
  const opt = (c: Choice, label: string) => (
    <label className="flex items-center gap-2 text-[14.5px]">
      <input
        type="radio"
        className={RADIO}
        name="udel"
        checked={choice === c}
        onChange={() => setChoice(c)}
        data-choice={c}
      />
      {label}
    </label>
  );
  return (
    <Modal
      open
      title={ti('dash.udel.title', { name: user.username })}
      onClose={onClose}
      testId="user-dashboards"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={del.isPending}
            disabled={!ready}
            onClick={() => del.mutate()}
            data-testid="udel-confirm"
          >
            {ti('dash.udel.confirm')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        <p className="m-0 text-sm">{ti('dash.udel.body', { name: user.username, count })}</p>
        <div role="radiogroup" className="grid gap-2">
          {opt('delete', ti('dash.udel.delete'))}
          {opt('user', ti('dash.udel.toUser'))}
          {choice === 'user' && (
            <Field label={ti('dash.udel.pickUser')}>
              <Select
                data-testid="udel-user"
                value={toUser ?? ''}
                onChange={(e) => setToUser(e.target.value ? Number(e.target.value) : null)}
              >
                <option value="">—</option>
                {others.map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.username}
                  </option>
                ))}
              </Select>
            </Field>
          )}
          {teamItems.length > 0 && opt('team', ti('dash.udel.toTeam'))}
          {choice === 'team' && (
            <Field label={ti('dash.udel.pickTeam')}>
              <Select
                data-testid="udel-team"
                value={toTeam ?? ''}
                onChange={(e) => setToTeam(e.target.value ? Number(e.target.value) : null)}
              >
                <option value="">—</option>
                {teamItems.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </Select>
            </Field>
          )}
        </div>
        <ErrorBox error={del.error} />
      </div>
    </Modal>
  );
}
