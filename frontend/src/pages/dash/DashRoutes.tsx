// [dash-D1] Routes of the dashboard builder (architecture § IT.2.3). Mounted by router.tsx at
// `dashboards/*` inside the app shell; every route shows the feature-off page while `dashboards`
// is OFF. `/` is `HomeRoute` (today's page while OFF).
import { Route, Routes } from 'react-router';
import { PageHeader } from '../../components/ui';
import { DashGate } from './DashFeatureOff';
import { DashboardViewPage, HomeDashboard, TodayHome } from './DashboardView';
import { DashboardEditorPage } from './DashboardEditor';
import { DashboardList, NewDashboardPage } from './DashboardList';
import { useInfraFeature } from '../../hooks/infraFeatures';
import { useInfraT } from '../../i18n/infra';

/** Until the list / view / editor pages land (D1-F4, D1-F7, D1-F10). */
function DashPlaceholder() {
  const ti = useInfraT();
  return <PageHeader title={ti('dash.title')} />;
}

export function DashRoutes() {
  return (
    <DashGate>
      <Routes>
        <Route index element={<DashboardList />} />
        <Route path="new" element={<NewDashboardPage />} />
        <Route path="import" element={<DashPlaceholder />} />
        <Route path=":id" element={<DashboardViewPage />} />
        <Route path=":id/edit" element={<DashboardEditorPage />} />
        <Route path="*" element={<DashPlaceholder />} />
      </Routes>
    </DashGate>
  );
}

/**
 * `/`: today's home page while `dashboards` is OFF (the unchanged component, rendered at once,
 * also while the settings load); the home dashboard while ON.
 */
export function HomeRoute() {
  const { on } = useInfraFeature('dashboards');
  return on ? <HomeDashboard /> : <TodayHome />;
}
