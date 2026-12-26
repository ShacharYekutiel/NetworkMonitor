// [infra-F0] F0-F1: the server layout of the device page (architecture § IT.3.11). DevicePage renders it
// (one branch) when the device has `infra_kind` and an infra area is ON: header / health strips, the
// tab bar with the device's own tabs plus Views and Templates (a select on a phone), and the body of
// the two infra tabs. The device's own tab bodies stay in DevicePage.
// Tab choice (architecture § IT.3.11, IT-X3): the account preference `infra.server.tab`; `?tab=` wins;
// choosing a tab writes both. Without `?tab=` a remembered tab is put into the URL (replace), so the
// device page's own tab logic keeps reading the URL only; an unknown remembered id → the first tab.
import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { deviceInfraKind, type InfraKind } from '../../../api/infra';
import { useInfraAreasOn } from '../../../hooks/infraFeatures';
import { useAccountPref } from '../../../hooks/prefs';
import type { PrefKey } from '../../../lib/prefs';
import { useInfraT } from '../../../i18n/infra';
import { SEG_TRACK, Select, cx, tabClass } from '../../ui';
import { BindingsTab } from '../bindings/BindingsTab';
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
import { InstanceCards } from '../sql/InstanceCard';
import { OrgCards } from '../exchange/OrgCard';
import { FarmCards } from '../sharepoint/FarmCard';
import { SharePointServerSections } from '../sharepoint/ServerSections';
import { LogsTab } from './LogsTab';
import { WindowsCard } from './WindowsCard';
import { ClusterMemberStrip, SetupClusterBanner } from './ClusterMember';

// [infra-S3] `winlogs` only for a device with a `winrm` binding (the Windows event-log rows).
// [1.10 T1] its own id: `logs` is the device page's Syslog/Traps tab, and one id for both showed
// two "Logs" tabs selected together and hid the device's Syslog/Traps on a server.
export const SERVER_TABS = ['views', 'bindings', 'winlogs'] as const;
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

export function ServerLayout({
  deviceId,
  kind,
  tabs,
  tab,
  fallback,
  onTab,
}: {
  deviceId: number;
  kind: InfraKind;
  /** the device page's own tabs (today's list) */
  tabs: readonly string[];
  /** the raw `?tab=` value */
  tab: string | null;
  /** the device page's resolved own tab */
  fallback: string;
  onTab: (k: string) => void;
}) {
  const { t } = useTranslation();
  const ti = useInfraT();
  // [infra-S3] the Windows host row (asked only while infra_servers is ON, for a server)
  const win = useWinrmHost(deviceId, kind === 'server');
  const mine: string[] = SERVER_TABS.filter((k) => k !== 'winlogs' || !!win.data);
  const all: string[] = [...tabs.slice(0, tabs.indexOf('sensors') + 1), ...mine, ...tabs.slice(tabs.indexOf('sensors') + 1)];
  // the device page's own query (same key: from the cache)
  const device = useQuery({ queryKey: qk.device(deviceId), queryFn: () => endpoints.device(deviceId) });
  const [saved, setSaved] = useAccountPref<string | null>(TAB_PREF, null, { normalize: normalizeServerTab });
  const current = isServerTab(tab) && mine.includes(tab) ? tab : fallback;
  // no `?tab=`: the remembered tab (unknown → the first tab) goes into the URL
  const remembered = tab === null && saved ? (all.includes(saved) ? saved : all[0]) : null;
  useEffect(() => {
    if (remembered && remembered !== current) onTab(remembered);
  }, [remembered, current, onTab]);
  const choose = (k: string) => {
    onTab(k);
    if (k !== saved) setSaved(k);
  };
  const label = (k: string) => (isServerTab(k) ? ti(`f0.tab.${k}`) : t(`devices.tab.${k}`));
  return (
    <>
      {/* [infra-S1] the vCenter's warning mark and the source-object strip of a promoted VM / host device */}
      {device.data && <InfraWarningLine device={device.data} />}
      {device.data && <SourceObjectStrip device={device.data} />}
      <ServerStrips deviceId={deviceId} kind={kind} />
      {/* [infra-S1] the VMware card of a vCenter / standalone ESXi device (nothing while the feature is OFF) */}
      {(kind === 'service' || kind === 'hypervisor') && <VcenterCards deviceId={deviceId} />}
      {/* [infra-S2] the NetApp ONTAP card of a cluster device (nothing while the feature is OFF) */}
      {showsOntapCard(kind) && <ClusterCards deviceId={deviceId} />}
      {/* [infra-S4] the failover cluster card of a cluster device (nothing while the feature is OFF) */}
      {kind === 'service' && <FailoverClusterCards deviceId={deviceId} />}
      {/* [infra-S3] the Windows server card (nothing while the feature is OFF or without a winrm binding) */}
      {kind === 'server' && win.data && <WindowsCard host={win.data} />}
      {/* [infra-S4] a cluster node: its cluster, or the banner to set up cluster monitoring */}
      {kind === 'server' && win.data && <ClusterMemberStrip host={win.data} />}
      {kind === 'server' && win.data && <SetupClusterBanner host={win.data} />}
      {/* [infra-S5] one card per SQL Server instance binding (nothing while the feature is OFF) */}
      <InstanceCards deviceId={deviceId} />
      {/* [infra-S7] the SharePoint server sections (nothing while the feature is OFF or unbound) */}
      {kind === 'server' && <SharePointServerSections deviceId={deviceId} />}
      {/* [infra-S6] the Exchange organisation card (nothing while the feature is OFF) */}
      {kind === 'service' && <OrgCards deviceId={deviceId} />}
      {/* [infra-S7] the SharePoint farm card (nothing while the feature is OFF) */}
      {kind === 'service' && <FarmCards deviceId={deviceId} />}
      <div className="sm:hidden">
        <Select aria-label={ti('f0.tabSelect')} value={current} onChange={(e) => choose(e.target.value)} data-testid="server-tab-select">
          {all.map((k) => (
            <option key={k} value={k}>
              {label(k)}
            </option>
          ))}
        </Select>
      </div>
      <div role="tablist" aria-label={t('ports.tabs')} className={cx(SEG_TRACK, 'hidden sm:flex')} data-testid="server-tabs">
        {all.map((k) => (
          <button key={k} type="button" role="tab" aria-selected={current === k} onClick={() => choose(k)} className={tabClass(current === k)}>
            {label(k)}
          </button>
        ))}
      </div>
      {current === 'views' && <ViewsTab deviceId={deviceId} />}
      {current === 'bindings' && <BindingsTab deviceId={deviceId} />}
      {current === 'winlogs' && <LogsTab deviceId={deviceId} />}
    </>
  );
}
