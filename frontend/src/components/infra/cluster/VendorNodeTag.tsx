// [infra-S4] S4-F4: the node of a cluster event in the event list (api.md § [infra-S4] "Event list":
// `infra_vendor_event` rows with the prefix `Cluster` carry `vendor.subject` = the node name). One
// optional tag in the row's title; nothing for any other row (every network event stays as it is).
// [infra-S6] S6-F4: rows with the prefix `Exchange` (architecture § IT.11.8 `exch_events`: subject =
// the Exchange server) get the same kind of tag, "Exchange server <name>". No change to EventsPage.
// [infra-S7] S7-F4: rows with the prefix `SharePoint` (architecture § IT.12.6 `sp_events`: subject =
// the server) get "SharePoint server <name>".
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

/** [infra-S6] The Exchange server of an Exchange vendor event, else null. */
export function exchangeEventServer(ev: NmEvent): string | null {
  const v = (ev as WithVendor).vendor;
  if (ev.kind !== 'infra_vendor_event' || !v?.subject) return null;
  return ev.message.startsWith('Exchange ') ? v.subject : null;
}

/** [infra-S7] The SharePoint server of a SharePoint vendor event, else null. */
export function sharePointEventServer(ev: NmEvent): string | null {
  const v = (ev as WithVendor).vendor;
  if (ev.kind !== 'infra_vendor_event' || !v?.subject) return null;
  return ev.message.startsWith('SharePoint ') ? v.subject : null;
}

export function VendorNodeTag({ ev }: { ev: NmEvent }) {
  const ti = useInfraT();
  const sp = sharePointEventServer(ev);
  if (sp)
    return (
      <span className={cx(TAG, TAG_TONE.neutral)} data-testid="event-sharepoint-server">
        {ti('s7.events.server')} <bdi dir="ltr">{sp}</bdi>
      </span>
    );
  const server = exchangeEventServer(ev);
  if (server)
    return (
      <span className={cx(TAG, TAG_TONE.neutral)} data-testid="event-exchange-server">
        {ti('s6.events.server')} <bdi dir="ltr">{server}</bdi>
      </span>
    );
  const node = clusterEventNode(ev);
  if (!node) return null;
  return (
    <span className={cx(TAG, TAG_TONE.neutral)} data-testid="event-cluster-node">
      {ti('s4.events.node')} <bdi dir="ltr">{node}</bdi>
    </span>
  );
}
