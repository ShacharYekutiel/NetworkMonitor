// [dash-D1] Block `home_header`: site picker, headline ("N need attention" / "All good"), subline.
// Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { useTranslation } from 'react-i18next';
import { ChevronIcon } from '../../icons';
import { useTree } from '../../../hooks/queries';
import { flattenGroups } from '../../../lib/tree';
import { useHomeDashboard, useHomeMap, useHomeSite } from './shared';

/** The scope group of the home (site picker chip; `?site=<group id>`). */
function SitePicker({
  value,
  onChange,
  name,
}: {
  value: number | null;
  onChange: (id: number | null) => void;
  name?: string;
}) {
  const { t } = useTranslation();
  const tree = useTree();
  const groups = tree.data ? flattenGroups(tree.data.groups).filter((g) => g.depth < 2) : [];
  const current =
    name ?? groups.find((g) => g.group.id === value)?.group.name ?? t('home.allSites');
  return (
    <label className="relative inline-flex h-8 items-center gap-1.5 rounded-full bg-chip pe-3 ps-3.5 text-sm font-medium text-ink-muted hover:text-ink">
      <span dir="auto">{value === null ? t('home.allSites') : current}</span>
      <ChevronIcon size={15} className="rotate-90" />
      <select
        aria-label={t('home.site')}
        className="absolute inset-0 cursor-pointer opacity-0"
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}
      >
        <option value="">{t('home.allSites')}</option>
        {groups.map(({ group, depth }) => (
          <option key={group.id} value={group.id}>
            {depth ? '   ' : ''}
            {group.name}
          </option>
        ))}
      </select>
    </label>
  );
}

export function HomeHeader() {
  const { t } = useTranslation();
  const { data } = useHomeDashboard();
  const [site, setSite] = useHomeSite();
  const map = useHomeMap(site);
  if (!data) return null;
  const n = data.problem_count ?? data.problem_sensors.length; // [1.8.1] not capped at 20
  return (
    <div className="grid justify-items-center gap-1.5 pt-[18px] text-center">
      <SitePicker value={site} name={map.data?.scope.name} onChange={setSite} />
      <h1 className="m-0 mt-2.5 text-[clamp(44px,6vw,76px)] font-semibold leading-none tracking-[-0.035em]">
        <span className="sr-only">{t('dashboard.title')}: </span>
        {n > 0 ? (
          <>
            <span className="num font-semibold text-status-down">{n}</span>{' '}
            {t('home.needAttention', { count: n })}
          </>
        ) : (
          t('home.allGood')
        )}
      </h1>
      <p className="m-0 mt-1.5 text-[17px] text-ink-muted">
        {t('home.subline', {
          sensors: t('dashboard.sensorCount', { count: data.sensor_counts.total }),
          devices: t('dashboard.deviceCount', { count: data.device_counts.total }),
        })}
        {n > 0 && ` · ${t('home.restOk')}`}
      </p>
    </div>
  );
}
