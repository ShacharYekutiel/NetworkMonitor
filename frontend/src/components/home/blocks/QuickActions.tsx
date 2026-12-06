// [dash-D1] Block `quick_actions`: the row of round quick actions (and the add device / group
// dialogs they open). Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import { DeviceFormModal, GroupFormModal } from '../../EntityForms';
import { AlertIcon, ClockIcon, FolderIcon, PlusIcon, SearchIcon, WrenchIcon } from '../../icons';
import { useShell } from '../../shell/shellContext';
import { cx } from '../../ui';
import { useAuth } from '../../../hooks/auth';
import { scrollToProblems, useHomeDashboard, useShowMap, type IconC } from './shared';

/** Round 62px quick action with its label (prototype .qa). */
function QuickAction({
  icon: Icon,
  label,
  to,
  onClick,
  on,
}: {
  icon: IconC;
  label: string;
  to?: string;
  onClick?: () => void;
  on?: boolean;
}) {
  const inner = (
    <>
      <span
        className={cx(
          'inline-flex h-[62px] w-[62px] items-center justify-center rounded-full shadow-card transition-transform duration-500 ease-premium group-hover:-translate-y-[3px] group-active:scale-[0.94]',
          on ? 'bg-accent text-accent-on' : 'bg-surface text-ink',
        )}
      >
        <Icon size={22} strokeWidth={1.7} />
      </span>
      {label}
    </>
  );
  const cls =
    'group grid justify-items-center gap-2.5 text-[13.5px] font-medium text-ink-muted no-underline transition-colors hover:text-ink';
  return (
    <li>
      {to ? (
        <Link to={to} className={cls}>
          {inner}
        </Link>
      ) : (
        <button type="button" onClick={onClick} className={cls}>
          {inner}
        </button>
      )}
    </li>
  );
}

export function QuickActions() {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const navigate = useNavigate();
  const shell = useShell();
  const { data } = useHomeDashboard();
  const showMap = useShowMap();
  const [addGroup, setAddGroup] = useState(false);
  const [addDevice, setAddDevice] = useState(false);
  if (!data) return null;
  const n = data.problem_count ?? data.problem_sensors.length; // [1.8.1] not capped at 20
  return (
    <>
      <ul
        aria-label={t('home.quick')}
        className={cx(
          'relative z-[2] m-0 flex list-none flex-wrap justify-center gap-x-[clamp(18px,4vw,44px)] gap-y-5 p-0',
          showMap ? 'mt-2' : 'mt-10',
        )}
      >
        <QuickAction
          icon={AlertIcon}
          label={t('home.qa.problems')}
          onClick={scrollToProblems}
          on={n > 0}
        />
        <QuickAction icon={ClockIcon} label={t('home.qa.events')} to="/events" />
        <QuickAction icon={WrenchIcon} label={t('home.qa.maintenance')} to="/maintenance" />
        <QuickAction icon={SearchIcon} label={t('home.qa.find')} to="/find" />
        <QuickAction
          icon={FolderIcon}
          label={t('home.qa.devices')}
          onClick={() => shell.openMenu('inventory')}
        />
        {isAdmin && (
          <QuickAction
            icon={PlusIcon}
            label={t('devices.add')}
            onClick={() => setAddDevice(true)}
          />
        )}
        {isAdmin && (
          <QuickAction icon={PlusIcon} label={t('groups.add')} onClick={() => setAddGroup(true)} />
        )}
      </ul>
      <GroupFormModal open={addGroup} onClose={() => setAddGroup(false)} parentId={null} />
      <DeviceFormModal
        open={addDevice}
        onClose={() => setAddDevice(false)}
        onCreated={(d) => navigate(`/devices/${d.id}`)}
      />
    </>
  );
}
