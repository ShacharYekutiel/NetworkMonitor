// [infra-F0] F0-F1: the server layout of the device page (architecture § IT.3.11). DevicePage renders it
// (one branch) when the device has `infra_kind` and an infra area is ON: header / health strips and
// the server's cards. [1.11 stage B] One tab bar for all devices: DevicePage draws the tab bar (the
// device's own tabs, the Templates tab and the server's Views / Windows event log tabs) and the
// bodies; this file gives the server's extra tab ids (`useServerTabs`), the remembered tab
// (`useServerTabMemory`) and the bodies of the two server-only tabs (`ServerTabBody`).
// [1.11 stage D] the cards follow the device's links (`GET /api/devices/{id}/sections`), not its kind.
// Tab choice (architecture § IT.3.11, IT-X3): the account preference `infra.server.tab`; `?tab=` wins;
// choosing a tab writes both. Without `?tab=` a remembered tab is put into the URL (replace), so the
// device page's own tab logic keeps reading the URL only; an unknown remembered id → the first tab.
import { useCallback, useEffect } from 'react';
import { deviceInfraKind, type InfraKind } from '../../../api/infra';
import { useInfraAreasOn } from '../../../hooks/infraFeatures';
import { useAccountPref } from '../../../hooks/prefs';
import type { PrefKey } from '../../../lib/prefs';
import { ServerStrips } from './ServerStrips';
import { ViewsTab } from './ViewsTab';
import { VcenterCards } from '../vsphere/VcenterCard';
import { useQuery } from '@tanstack/react-query';
import { endpoints, qk } from '../../../api/endpoints';
import { InfraWarningLine } from '../vsphere/InfraWarningMark';
import { SourceObjectStrip } from '../vsphere/SourceObjectStrip';
import { ClusterCards } from '../storage/ClusterCard';
import { useWinrmHost } from '../servers/PrivilegeCard';
import { FailoverClusterCards } from '../cluster/ClusterCard';
import { LogsTab } from './LogsTab';
import { WindowsCard } from './WindowsCard';
import { ClusterMemberStrip, SetupClusterBanner } from './ClusterMember';

// [infra-S3] `winlogs` only for a device with a `winrm` binding (the Windows event-log rows).
// [1.10 T1] its own id: `logs` is the device page's Syslog/Traps tab, and one id for both showed
// two "Logs" tabs selected together and hid the device's Syslog/Traps on a server.
// [1.11 stage B] the 1.10 `bindings` tab is the device's Templates tab (`templates`, every device;
// `?tab=bindings` still opens it).
export const SERVER_TABS = ['views', 'templates', 'winlogs'] as const;
export type ServerTab = (typeof SERVER_TABS)[number];
export const isServerTab = (k: string | null): k is ServerTab =>
  (SERVER_TABS as readonly string[]).includes(k ?? '');

// a preference key, not an i18n key (backticks keep it out of the i18n literal check)
const TAB_PREF = `infra.server.tab` as PrefKey;
const TAB_RE = /^[a-z][a-z0-9_-]{0,31}$/;
export const normalizeServerTab = (v: unknown): string | null | undefined =>
  typeof v === 'string' && TAB_RE.test(v) ? v : undefined;

/** The device's infra kind while an infra area is ON; null = today's device page. */

/** [1.9] owner round §5: the NetApp ONTAP card shows on a `service` or a `storage` device —
 * the ONTAP template applies to both (an ONTAP cluster is a storage array). */
export function showsOntapCard(kind: string | null | undefined): boolean {
  return kind === 'service' || kind === 'storage';
}

export function useServerKind(device: object | undefined): InfraKind | null {
  const on = useInfraAreasOn();
  return on && device ? deviceInfraKind(device) : null;
}

/**
 * [1.11 stage D] the server cards of the device page, by link (api.md § [1.11 stage D]
 * `GET /api/devices/{id}/sections` `cards`): one per schema-2 link with a card, whatever the
 * device's kind. `null` (no answer from the server): the 1.10 rule by kind.
 */
export type ServerCards = ReadonlySet<string> | null;

export function ServerLayout({
  deviceId,
  kind,
  cards = null,
}: {
  deviceId: number;
  /** null: the device has no `infra_kind` (no strips), only the cards of its links */
  kind: InfraKind | null;
  cards?: ServerCards;
}) {
  // [infra-S3] the Windows host row (asked for a server, or a device with a Windows card)
  const winCard = cards ? cards.has('windows') : kind === 'server';
  const win = useWinrmHost(deviceId, winCard || kind === 'server');
  // the device page's own query (same key: from the cache)
  const device = useQuery({
    queryKey: qk.device(deviceId),
    queryFn: () => endpoints.device(deviceId),
  });
  const has = (card: string, byKind: boolean) => (cards ? cards.has(card) : byKind);
  return (
    <>
      {kind && (
        <>
          {/* [infra-S1] the vCenter's warning mark and the source-object strip of a promoted VM / host device */}
          {device.data && <InfraWarningLine device={device.data} />}
          {device.data && <SourceObjectStrip device={device.data} />}
          <ServerStrips deviceId={deviceId} kind={kind} />
        </>
      )}
      {/* [infra-S1] the VMware card of a vCenter / standalone ESXi device */}
      {has('vmware', kind === 'service' || kind === 'hypervisor') && (
        <VcenterCards deviceId={deviceId} />
      )}
      {/* [infra-S2] the NetApp ONTAP card of a cluster device */}
      {has('ontap', showsOntapCard(kind)) && <ClusterCards deviceId={deviceId} />}
      {/* [infra-S4] the failover cluster card of a cluster device */}
      {has('failover_cluster', kind === 'service') && <FailoverClusterCards deviceId={deviceId} />}
      {/* [infra-S3] the Windows server card (a winrm link with its host row) */}
      {winCard && win.data && <WindowsCard host={win.data} />}
      {/* [infra-S4] a cluster node: its cluster, or the banner to set up cluster monitoring */}
      {kind === 'server' && win.data && <ClusterMemberStrip host={win.data} />}
      {kind === 'server' && win.data && <SetupClusterBanner host={win.data} />}
      {/* [1.11 stage D] H1: no SQL Server, Exchange or SharePoint card any more (their sensors are on
          this page; their setup is on the link in the Templates tab) */}
    </>
  );
}

/** The server's tab ids (in order) for the device page's one tab bar; [] for today's page. */
export function useServerTabs(deviceId: number, kind: InfraKind | null): ServerTab[] {
  const win = useWinrmHost(deviceId, kind === 'server');
  if (!kind) return [];
  return SERVER_TABS.filter((k) => k !== 'winlogs' || !!win.data);
}

/**
 * The remembered tab of a server page (`infra.server.tab`): without `?tab=` it is put into the URL
 * (an unknown remembered id → the first tab); `choose` writes the preference. Off (`enabled` false):
 * nothing is read or written — today's device page.
 */
export function useServerTabMemory({
  enabled,
  all,
  tab,
  current,
  onTab,
}: {
  enabled: boolean;
  all: readonly string[];
  /** the raw `?tab=` value */
  tab: string | null;
  current: string;
  onTab: (k: string) => void;
}): (k: string) => void {
  const [saved, setSaved] = useAccountPref<string | null>(TAB_PREF, null, {
    normalize: normalizeServerTab,
  });
  // the 1.10 Templates tab id is the device's Templates tab now
  const want = saved === 'bindings' ? 'templates' : saved;
  const remembered = enabled && tab === null && want ? (all.includes(want) ? want : all[0]) : null;
  useEffect(() => {
    if (remembered && remembered !== current) onTab(remembered);
  }, [remembered, current, onTab]);
  return useCallback(
    (k: string) => {
      onTab(k);
      if (enabled && k !== saved) setSaved(k);
    },
    [enabled, onTab, saved, setSaved],
  );
}

/** The bodies of the server-only tabs (Views, Windows event log). */
export function ServerTabBody({ deviceId, tab }: { deviceId: number; tab: string }) {
  if (tab === 'views') return <ViewsTab deviceId={deviceId} />;
  if (tab === 'winlogs') return <LogsTab deviceId={deviceId} />;
  return null;
}
