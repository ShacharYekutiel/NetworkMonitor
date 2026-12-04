// [infra-S4] S4-F4: the node of a cluster event in the event list (api.md § [infra-S4] "Event list":
// `infra_vendor_event` rows with the prefix `Cluster` carry `vendor.subject` = the node name). One
// optional tag in the row's title; nothing for any other row (every network event stays as it is).
import type { NmEvent } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { cx, TAG, TAG_TONE } from '../../ui';

type WithVendor = NmEvent & {
  vendor?: { subject?: string | null; channel?: string | null } | null;
};

/** The node of a cluster event, else null. */
export function clusterEventNode(ev: NmEvent): string | null {
  const v = (ev as WithVendor).vendor;
  if (ev.kind !== 'infra_vendor_event' || !v?.subject) return null;
  return ev.message.startsWith('Cluster ') ? v.subject : null;
}

export function VendorNodeTag({ ev }: { ev: NmEvent }) {
  const ti = useInfraT();
  const node = clusterEventNode(ev);
  if (!node) return null;
  return (
    <span className={cx(TAG, TAG_TONE.neutral)} data-testid="event-cluster-node">
      {ti('s4.events.node')} <bdi dir="ltr">{node}</bdi>
    </span>
  );
}
