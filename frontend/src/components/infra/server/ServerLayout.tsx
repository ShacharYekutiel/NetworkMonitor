// [infra-F0] F0-F1: the server layout of the device page (architecture § IT.3.11). DevicePage renders it
// (one branch) when the device has `infra_kind` and an infra area is ON: header / health strips, the
// tab bar with the device's own tabs plus Views and Templates (a select on a phone), and the body of
// the two infra tabs. The device's own tab bodies stay in DevicePage.
import { useTranslation } from 'react-i18next';
import { deviceInfraKind, type InfraKind } from '../../../api/infra';
import { useInfraAreasOn } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { SEG_TRACK, Select, cx, tabClass } from '../../ui';
import { BindingsTab } from '../bindings/BindingsTab';
import { ServerStrips } from './ServerStrips';
import { ViewsTab } from './ViewsTab';

export const SERVER_TABS = ['views', 'bindings'] as const;
export type ServerTab = (typeof SERVER_TABS)[number];
export const isServerTab = (k: string | null): k is ServerTab =>
  (SERVER_TABS as readonly string[]).includes(k ?? '');

/** The device's infra kind while an infra area is ON; null = today's device page. */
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
  const current = isServerTab(tab) ? tab : fallback;
  const all: string[] = [...tabs.slice(0, tabs.indexOf('sensors') + 1), ...SERVER_TABS, ...tabs.slice(tabs.indexOf('sensors') + 1)];
  const label = (k: string) => (isServerTab(k) ? ti(`f0.tab.${k}`) : t(`devices.tab.${k}`));
  return (
    <>
      <ServerStrips deviceId={deviceId} kind={kind} />
      <div className="sm:hidden">
        <Select aria-label={ti('f0.tabSelect')} value={current} onChange={(e) => onTab(e.target.value)} data-testid="server-tab-select">
          {all.map((k) => (
            <option key={k} value={k}>
              {label(k)}
            </option>
          ))}
        </Select>
      </div>
      <div role="tablist" aria-label={t('ports.tabs')} className={cx(SEG_TRACK, 'hidden sm:flex')} data-testid="server-tabs">
        {all.map((k) => (
          <button key={k} type="button" role="tab" aria-selected={current === k} onClick={() => onTab(k)} className={tabClass(current === k)}>
            {label(k)}
          </button>
        ))}
      </div>
      {current === 'views' && <ViewsTab deviceId={deviceId} />}
      {current === 'bindings' && <BindingsTab deviceId={deviceId} />}
    </>
  );
}
