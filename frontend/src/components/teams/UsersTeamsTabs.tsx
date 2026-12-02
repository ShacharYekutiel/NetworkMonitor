// [teams-T] T-F1: the Users / Teams switch of Settings › Users, shown only while `teams` is ON
// (the tab is kept in the URL, `?tab=teams`).
import { useSearchParams } from 'react-router';
import { useInfraFeature } from '../../hooks/infraFeatures';
import { useInfraT } from '../../i18n/infra';
import { SegmentedControl } from '../ui';

export type UsersTab = 'users' | 'teams';

export function useUsersTab(): [UsersTab, (t: UsersTab) => void, boolean] {
  const on = useInfraFeature('user_teams').on;
  const [params, setParams] = useSearchParams();
  const tab: UsersTab = on && params.get('tab') === 'teams' ? 'teams' : 'users';
  const set = (t: UsersTab) => {
    const next = new URLSearchParams(params);
    if (t === 'teams') next.set('tab', 'teams');
    else next.delete('tab');
    setParams(next, { replace: true });
  };
  return [tab, set, on];
}

export function UsersTeamsTabs({
  value,
  onChange,
}: {
  value: UsersTab;
  onChange: (t: UsersTab) => void;
}) {
  const ti = useInfraT();
  return (
    <SegmentedControl
      label={ti('teams.title')}
      className="mb-4"
      value={value}
      onChange={onChange}
      options={[
        { value: 'users', label: ti('teams.tab.users') },
        { value: 'teams', label: ti('teams.tab.teams') },
      ]}
    />
  );
}
