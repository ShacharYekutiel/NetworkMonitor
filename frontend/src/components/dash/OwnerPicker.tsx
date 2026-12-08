// [dash-D1] D1-F10: who owns a new / duplicated / imported dashboard: the caller (personal) or one of
// the caller's teams (`GET /api/teams/mine`; empty while the Teams feature is off).
import { useQuery } from '@tanstack/react-query';
import { dashApi, qkDash, type DashboardOwnerInput } from '../../api/dashboards';
import { useInfraT } from '../../i18n/infra';
import { Field, Select } from '../ui';

export function OwnerPicker({
  value,
  onChange,
}: {
  value: DashboardOwnerInput;
  onChange: (o: DashboardOwnerInput) => void;
}) {
  const ti = useInfraT();
  const teams = useQuery({
    queryKey: qkDash.teamsMine,
    queryFn: dashApi.teamsMine,
    staleTime: 60_000,
  });
  const items = teams.data?.items ?? [];
  return (
    <Field
      label={ti('dash.new.owner')}
      hint={teams.data && !items.length ? ti('dash.new.noTeams') : undefined}
    >
      <Select
        data-testid="owner-picker"
        value={value.kind === 'team' ? `t${value.team_id}` : 'p'}
        onChange={(e) =>
          onChange(
            e.target.value === 'p'
              ? { kind: 'personal' }
              : { kind: 'team', team_id: Number(e.target.value.slice(1)) },
          )
        }
      >
        <option value="p">{ti('dash.new.personal')}</option>
        {items.map((t) => (
          <option key={t.id} value={`t${t.id}`}>
            {ti('dash.new.team', { name: t.name })}
          </option>
        ))}
      </Select>
    </Field>
  );
}
