import type { Settings } from '../../api/types';
import { featuresFromSettings } from '../../lib/features';
import { AwsConnectionsCard } from './AwsConnectionsCard';
import { FlowLogSourcesCard } from './FlowLogSourcesCard';

/**
 * [4] Settings → AWS (architecture § 15.1.10): always visible, no feature toggle — a
 * connection is infrastructure and inert while nothing uses it. [1.10.0] The *VPC Flow Logs*
 * card under the connections only while `aws_flow_logs` is ON (architecture § 15.2.15).
 */
export function AwsTab({ settings }: { settings: Settings }) {
  const f = featuresFromSettings(settings);
  return (
    <div className="space-y-6" data-testid="aws-settings">
      <AwsConnectionsCard assistantOn={f.assistant} flowLogsOn={f.aws_flow_logs} />
      {f.aws_flow_logs && <FlowLogSourcesCard settings={settings} />}
    </div>
  );
}
