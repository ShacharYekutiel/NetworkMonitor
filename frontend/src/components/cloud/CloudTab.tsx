import { useTranslation } from 'react-i18next';
import type { Settings } from '../../api/types';
import { featuresFromSettings } from '../../lib/features';
import { infraFeaturesFromSettings } from '../../lib/infraFeatures';
import { AwsConnectionsCard } from '../aws/AwsConnectionsCard';
import { AwsInventoryCard } from '../aws/AwsInventoryCard';
import { FlowLogSourcesCard } from '../aws/FlowLogSourcesCard';
import { CloudDevicesCard } from './CloudDevicesCard';

/**
 * [1.11 stage I] Settings → Cloud: one part per provider (AWS is the first), then what is shared
 * by every provider. Was Settings → AWS ([4], architecture § 15.1.10); `?tab=aws` redirects here.
 * The AWS part as in 1.10: the connections always (inert while nothing uses them), the traffic
 * sources only while `cloud_traffic` is ON, the inventory accounts only while `cloud_inventory`
 * is ON. The shared *Cloud devices* card (H12) only while `cloud_inventory` is ON.
 */
export function CloudTab({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const f = featuresFromSettings(settings);
  const inventoryOn = infraFeaturesFromSettings(settings).cloud_inventory;
  return (
    <div className="space-y-6" data-testid="cloud-settings">
      <section className="space-y-6" data-testid="aws-settings" aria-labelledby="cloud-part-aws">
        <h2 id="cloud-part-aws" className="m-0 text-[15px] font-semibold text-ink">
          {t('cloudTab.provider.aws')}
        </h2>
        <AwsConnectionsCard assistantOn={f.assistant} flowLogsOn={f.cloud_traffic} />
        {f.cloud_traffic && <FlowLogSourcesCard settings={settings} />}
        {inventoryOn && <AwsInventoryCard settings={settings} />}
      </section>
      {inventoryOn && <CloudDevicesCard settings={settings} />}
    </div>
  );
}
