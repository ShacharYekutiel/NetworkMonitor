// [dash-D1] The page every /dashboards* route shows while the `dashboards` feature is OFF, and the
// gate that picks it (architecture § IT.2.3 "Routes").
import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { EmptyState } from '../../components/kit';
import { DashboardIcon } from '../../components/icons';
import { buttonClass, Loading } from '../../components/ui';
import { useAuth } from '../../hooks/auth';
import { useInfraFeature } from '../../hooks/infraFeatures';
import { INFRA_FEATURES_ANCHOR } from '../../lib/infraFeatures';
import { useInfraT } from '../../i18n/infra';

export function DashFeatureOff() {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  return (
    <div data-testid="dash-feature-off">
      <EmptyState
        icon={DashboardIcon}
        title={ti('dash.off.title')}
        actions={
          isAdmin ? (
            <Link
              to={`/settings?tab=features#${INFRA_FEATURES_ANCHOR}`}
              className={buttonClass('primary')}
            >
              {ti('dash.off.admin')}
            </Link>
          ) : undefined
        }
      >
        {ti('dash.off.body')}
        {!isAdmin && (
          <>
            {' '}
            <span className="text-ink-subtle">{ti('dash.off.viewer')}</span>
          </>
        )}
      </EmptyState>
    </div>
  );
}

/** Renders `children` only while `dashboards` is ON; the feature-off page otherwise. */
export function DashGate({ children }: { children: ReactNode }) {
  const { on, loaded } = useInfraFeature('dashboards');
  if (!loaded) return <Loading />;
  return on ? <>{children}</> : <DashFeatureOff />;
}
