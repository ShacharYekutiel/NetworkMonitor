// [dash-D1] Block `home_map`: the overview map hero (and "Edit map" for admins). Renders nothing
// when the server has no map or the map is empty (the block collapses).
// Moved unchanged from pages/Dashboard.tsx (architecture § IT.2.5).
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { EditIcon } from '../../icons';
import { HomeMap } from '../HomeMap';
import { MapEditSheet } from '../MapEditSheet';
import { useAuth } from '../../../hooks/auth';
import { useHomeMap, useHomeSite } from './shared';

export function HomeMapBlock() {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const [site] = useHomeSite();
  const map = useHomeMap(site);
  const [editMap, setEditMap] = useState(false);
  const showMap = !!map.data && map.data.nodes.length > 0;
  return (
    <>
      {showMap && (
        <div className="relative -mx-6 mt-2 pb-2 pt-10">
          <div
            aria-hidden="true"
            className="stage-bg pointer-events-none absolute inset-0 [mask-image:radial-gradient(ellipse_62%_58%_at_50%_46%,#000_40%,transparent_100%)]"
          />
          {isAdmin && (
            <button
              type="button"
              onClick={() => setEditMap(true)}
              className="absolute end-6 top-[18px] z-[3] inline-flex h-[34px] items-center gap-2 rounded-full bg-surface px-3.5 text-[13.5px] font-medium text-ink shadow-[0_0_0_1px_var(--border),var(--shadow-card)]"
            >
              <EditIcon size={15} /> {t('home.map.edit')}
            </button>
          )}
          <div className="relative px-6">
            <HomeMap map={map.data!} onSetup={isAdmin ? () => setEditMap(true) : undefined} />
          </div>
        </div>
      )}
      {isAdmin && <MapEditSheet open={editMap} onClose={() => setEditMap(false)} />}
    </>
  );
}
