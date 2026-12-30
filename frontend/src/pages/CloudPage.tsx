// [1.10] The AWS cloud map (`/cloud`, feature `cloud_inventory`): Map, Resources and Changes tabs
// (`?tab=`), and the resource panel shared by all three. Routed only while the feature is ON
// (router.tsx `CloudRoute`); while OFF /cloud is an unknown path like any other.
import { useState } from 'react';
import { useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { CloudChangesView } from '../components/cloud/CloudChangesView';
import { CloudMapView } from '../components/cloud/CloudMapView';
import { CloudResourcePanel } from '../components/cloud/CloudResourcePanel';
import { CloudResourcesView } from '../components/cloud/CloudResourcesView';
import { TabBar } from '../components/TabBar';
import { PageHeader } from '../components/ui';

export const CLOUD_TABS = ['map', 'resources', 'changes'] as const;
export type CloudTab = (typeof CLOUD_TABS)[number];

export function CloudPage() {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const raw = params.get('tab');
  const tab: CloudTab = (CLOUD_TABS as readonly string[]).includes(raw ?? '')
    ? (raw as CloudTab)
    : 'map';
  // [idea-S2] `?resource=<id>` (a link from Find) opens that resource's panel
  const [openId, setOpenId] = useState<number | null>(() => {
    const id = Number(params.get('resource'));
    return Number.isInteger(id) && id > 0 ? id : null;
  });

  return (
    <div className="min-w-0" data-testid="cloud-page">
      <PageHeader title={t('cloud.title')} subtitle={t('cloud.subtitle')} back={false} />
      <div className="mb-4 min-w-0">
        <TabBar
          tabs={[...CLOUD_TABS]}
          value={tab}
          label={t('cloud.title')}
          idPrefix="cloud"
          onChange={(k) => setParams(k === 'map' ? {} : { tab: k }, { replace: true })}
          render={(k) => t(`cloud.tab.${k}`)}
        />
      </div>
      <div
        role="tabpanel"
        id="cloud-panel"
        aria-labelledby={`cloud-tab-${tab}`}
        className="min-w-0"
      >
        {tab === 'map' && <CloudMapView onOpen={setOpenId} />}
        {tab === 'resources' && <CloudResourcesView onOpen={setOpenId} />}
        {tab === 'changes' && <CloudChangesView />}
      </div>
      <CloudResourcePanel id={openId} onOpen={setOpenId} onClose={() => setOpenId(null)} />
    </div>
  );
}
