import type { Settings } from '../../api/types';
import { featuresFromSettings } from '../../lib/features';
import { infraFeaturesFromSettings } from '../../lib/infraFeatures';
import { AwsConnectionsCard } from './AwsConnectionsCard';
import { AwsInventoryCard } from './AwsInventoryCard';
import { FlowLogSourcesCard } from './FlowLogSourcesCard';

/**
 * [4] Settings → AWS (architecture § 15.1.10): always visible, no feature toggle — a
 * connection is infrastructure and inert while nothing uses it. [1.10.0] The *VPC Flow Logs*
 * card under the connections only while `aws_flow_logs` is ON (architecture § 15.2.15).
 * [1.10] The *AWS inventory* card only while `aws_inventory` (`feature_aws_inventory_enabled`,
 * an infrastructure-line toggle) is ON; while OFF nothing of it renders or is requested.
 */
export function AwsTab({ settings }: { settings: Settings }) {
  const f = featuresFromSettings(settings);
  const inventoryOn = infraFeaturesFromSettings(settings).aws_inventory;
  return (
    <div className="space-y-6" data-testid="aws-settings">
      <AwsConnectionsCard assistantOn={f.assistant} flowLogsOn={f.aws_flow_logs} />
      {f.aws_flow_logs && <FlowLogSourcesCard settings={settings} />}
      {inventoryOn && <AwsInventoryCard settings={settings} />}
    </div>
  );
}
