import { Link, Navigate, Route, Routes, useLocation } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { endpoints, qk } from './api/endpoints';
import { infraFeatureOn, useInfraInUse } from './hooks/infraFeatures';
import { Layout } from './components/Layout';
import { Button, ErrorBox, Loading, buttonClass } from './components/ui';
import { useAuth } from './hooks/auth';
import { AccountPage } from './pages/AccountPage';
import { DashRoutes, HomeRoute } from './pages/dash/DashRoutes';
import { DevicePage } from './pages/DevicePage';
import { DiscoveryPage } from './pages/DiscoveryPage';
import { ScanPage } from './pages/ScanPage';
import { TemplatesPage } from './pages/TemplatesPage';
import { EventsPage } from './pages/EventsPage';
import { GroupPage } from './pages/GroupPage';
import { LoginPage } from './pages/Login';
import { NotificationsPage } from './pages/NotificationsPage';
import { SensorPage } from './pages/SensorPage';
import { SettingsPage } from './pages/SettingsPage';
import { SetupPage } from './pages/Setup';
import { UsersPage } from './pages/UsersPage';
import { MaintenancePage } from './pages/MaintenancePage';
import { TopologyPage } from './pages/TopologyPage';
import { FindPage } from './pages/FindPage';
import { LogsPage } from './pages/LogsPage';
import { AuditPage } from './pages/AuditPage';
import { UpgradeReportPage } from './pages/UpgradeReportPage'; // [1.11 F]
import { OperationsPage } from './pages/OperationsPage';
import { TokensPage } from './pages/TokensPage';
import { ConfigBackupsPage } from './pages/ConfigBackupsPage';
import { FlowsPage } from './pages/FlowsPage';
import { NewDevicesPage } from './pages/NewDevicesPage';
import { ReportsPage } from './pages/ReportsPage';
import { ReportRunPage } from './pages/ReportRunPage';
import { AckPage } from './pages/AckPage';
import { AssistantPage } from './pages/AssistantPage';
import { AssistantUsagePage } from './pages/AssistantUsagePage';
import { IncidentPage } from './pages/IncidentPage';
import { DigestPage } from './pages/DigestPage';
import { DeviceIncidentsPage } from './pages/DeviceIncidentsPage';
import { DeviceIncidentPage } from './pages/DeviceIncidentPage';
import { VmListRoute } from './pages/infra/VmListPage';
import { ServersPrivilegesRoute } from './pages/infra/ServersPrivilegesPage';
import { CloudPage } from './pages/CloudPage';
import { ConnectionHealthPage } from './pages/ConnectionHealthPage'; // [idea-S4]

/** An admin-only page opened by a viewer (e.g. a bookmarked /settings): the message and a way back. */
function Forbidden() {
  const { t } = useTranslation();
  return (
    <div className="grid justify-items-start gap-4" data-testid="forbidden">
      <ErrorBox error={new Error(t('errors.forbidden'))} />
      <Link to="/" className={buttonClass('primary')} data-testid="forbidden-home">
        {t('errors.backToDashboard')}
      </Link>
    </div>
  );
}

function AdminOnly({ children }: { children: ReactNode }) {
  const { isAdmin } = useAuth();
  if (!isAdmin) return <Forbidden />;
  return <>{children}</>;
}

function NotFound() {
  const { t } = useTranslation();
  return <ErrorBox error={new Error(t('errors.not_found'))} />;
}

/**
 * [1.10] `/cloud` exists only while `cloud_inventory` (an infrastructure-line toggle, read from the
 * cached /api/settings/public like the menu does) is ON. While OFF it is the very page of any
 * unknown path (`NotFound`); nothing of the cloud page is rendered or requested.
 */
function CloudRoute() {
  const q = useQuery({
    queryKey: qk.publicSettings,
    queryFn: endpoints.publicSettings,
    staleTime: 60_000,
  });
  if (infraFeatureOn(q.data?.features, 'cloud_inventory')) return <CloudPage />;
  // the settings are still on their way (a reload on /cloud): no error flash meanwhile
  if (q.isPending) return <Loading />;
  return <NotFound />;
}

/**
 * [idea-S4] `/connection-health` exists only while an infra area or the AWS inventory is ON (no toggle
 * of its own, as Find across the system); otherwise it is an unknown path like `/cloud` while OFF.
 */
function ConnHealthRoute() {
  // [1.11 stage D] infrastructure in use (no area switch any more) or the AWS inventory ON
  const inUse = useInfraInUse();
  const q = useQuery({
    queryKey: qk.publicSettings,
    queryFn: endpoints.publicSettings,
    staleTime: 60_000,
  });
  const on = inUse.on || infraFeatureOn(q.data?.features, 'cloud_inventory');
  if (on) return <ConnectionHealthPage />;
  if (q.isPending || !inUse.loaded) return <Loading />;
  return <NotFound />;
}

export function AppRoutes() {
  const { state, bootError, retry, loggedOut } = useAuth();
  const location = useLocation();
  const { t } = useTranslation();

  if (state === 'loading')
    return (
      <div className="flex h-screen items-center justify-center">
        <Loading />
      </div>
    );
  if (state === 'error')
    return (
      <div className="mx-auto mt-24 max-w-md space-y-3 p-4">
        <ErrorBox error={bootError} />
        <Button onClick={retry}>{t('common.retry')}</Button>
      </div>
    );
  if (state === 'setup')
    return (
      <Routes>
        <Route path="/setup" element={<SetupPage />} />
        <Route path="*" element={<Navigate to="/setup" replace />} />
      </Routes>
    );
  if (state === 'anonymous')
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="*"
          element={
            // [1.7.0] after a logout the next account starts on the dashboard, not on the page
            // the previous one was on; an expired session returns to where it was
            <Navigate
              to="/login"
              replace
              state={loggedOut ? null : { from: location.pathname + location.search }}
            />
          }
        />
      </Routes>
    );
  return (
    <Routes>
      <Route path="/login" element={<Navigate to="/" replace />} />
      <Route path="/setup" element={<Navigate to="/" replace />} />
      {/* [3] outside the app shell */}
      <Route path="/ack" element={<AckPage />} />
      <Route element={<Layout />}>
        {/* [dash-D1] today's page while `dashboards` is OFF; the builder's routes */}
        <Route index element={<HomeRoute />} />
        <Route path="dashboards/*" element={<DashRoutes />} />
        <Route path="groups/:id" element={<GroupPage />} />
        <Route path="devices/:id" element={<DevicePage />} />
        <Route path="sensors/:id" element={<SensorPage />} />
        <Route path="events" element={<EventsPage />} />
        {/* [grouping] device incidents: viewers and admins */}
        <Route path="device-incidents" element={<DeviceIncidentsPage />} />
        <Route path="device-incidents/:id" element={<DeviceIncidentPage />} />
        <Route path="account" element={<AccountPage />} />
        <Route path="templates" element={<TemplatesPage />} />
        <Route path="maintenance" element={<MaintenancePage />} />
        <Route path="topology" element={<TopologyPage />} />
        <Route path="find" element={<FindPage />} />
        <Route path="logs" element={<LogsPage />} />
        <Route path="tokens" element={<TokensPage />} />
        {/* [ops] My operations: every role, own operations only */}
        <Route path="operations" element={<OperationsPage />} />
        <Route path="operations/:id" element={<OperationsPage />} />
        {/* [3] */}
        <Route path="config-backups" element={<ConfigBackupsPage />} />
        <Route path="flows" element={<FlowsPage />} />
        {/* [1.10] the AWS cloud map; an unknown path while `cloud_inventory` is OFF */}
        <Route path="cloud" element={<CloudRoute />} />
        {/* [idea-S4] an unknown path while `connection_health` is OFF */}
        <Route path="connection-health" element={<ConnHealthRoute />} />
        <Route path="new-devices" element={<NewDevicesPage />} />
        <Route path="reports" element={<ReportsPage />} />
        <Route path="reports/runs/:id" element={<ReportRunPage />} />
        {/* [infra-S1] the VM list; the feature-off page while `infra_virtualization` is OFF */}
        <Route path="infra/vms" element={<VmListRoute />} />
        {/* [infra-S3] Windows servers whose account rights need attention (bulk accept) */}
        <Route path="infra/servers" element={<ServersPrivilegesRoute />} />
        {/* [3b] assistant (admins only) */}
        {(['assistant', 'assistant/c/:id'] as const).map((p) => (
          <Route
            key={p}
            path={p}
            element={
              <AdminOnly>
                <AssistantPage />
              </AdminOnly>
            }
          />
        ))}
        <Route
          path="assistant/usage"
          element={
            <AdminOnly>
              <AssistantUsagePage />
            </AdminOnly>
          }
        />
        {(['assistant/digests', 'assistant/digests/:day'] as const).map((p) => (
          <Route
            key={p}
            path={p}
            element={
              <AdminOnly>
                <DigestPage />
              </AdminOnly>
            }
          />
        ))}
        <Route
          path="incidents/:id"
          element={
            <AdminOnly>
              <IncidentPage />
            </AdminOnly>
          }
        />
        <Route
          path="audit"
          element={
            <AdminOnly>
              <AuditPage />
            </AdminOnly>
          }
        />
        <Route
          path="upgrade-report"
          element={
            <AdminOnly>
              <UpgradeReportPage />
            </AdminOnly>
          }
        />
        <Route
          path="discovery"
          element={
            <AdminOnly>
              <DiscoveryPage />
            </AdminOnly>
          }
        />
        <Route
          path="discovery/scans/:id"
          element={
            <AdminOnly>
              <ScanPage />
            </AdminOnly>
          }
        />
        <Route
          path="notifications"
          element={
            <AdminOnly>
              <NotificationsPage />
            </AdminOnly>
          }
        />
        <Route
          path="settings"
          element={
            <AdminOnly>
              <SettingsPage />
            </AdminOnly>
          }
        />
        <Route
          path="users"
          element={
            <AdminOnly>
              <UsersPage />
            </AdminOnly>
          }
        />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}
