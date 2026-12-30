// Premium shell: the sections of the ☰ menu (docs/design-system/premium/BUILD.md § 3.2) and the
// remembered "pinned" choice. Pure, so the visibility rules are unit-tested.
import type { Features } from '../api/types';
import { flowsPageOn, ingestOn } from './features';

export type MenuIconKey =
  | 'home'
  | 'dashboards'
  | 'assistant'
  | 'events'
  | 'deviceIncidents'
  | 'logs'
  | 'map'
  | 'flows'
  | 'cloud'
  | 'connHealth'
  | 'find'
  | 'newDevices'
  | 'backups'
  | 'discovery'
  | 'templates'
  | 'vms'
  | 'maintenance'
  | 'reports'
  | 'notifications'
  | 'settings'
  | 'users'
  | 'audit'
  | 'tokens'
  | 'account'
  | 'myOperations';

export type MenuItem = {
  key: string;
  to: string;
  /** i18n key of the label (also the accessible name of the link) */
  label: string;
  icon: MenuIconKey;
  /** show the open "down" count next to it */
  badge?: 'down';
};
export type MenuSection = { key: string; items: MenuItem[] };

type Ctx = {
  isAdmin: boolean;
  features: Partial<Features>;
  /** [dash-D1] the `dashboards` toggle (an infra-line feature, not in FEATURE_NAMES) */
  dashboards?: boolean;
  /** [infra-S1] the `infra_virtualization` toggle: the VM list */
  vms?: boolean;
  /** [infra-S3] the `infra_servers` toggle: the Windows servers' rights */
  servers?: boolean;
  /** [1.10] the `cloud_inventory` toggle: the AWS cloud map */
  cloud?: boolean;
  /** [idea-S4] the connection health page: an infra area or the AWS inventory is ON */
  connHealth?: boolean;
};

/** Sections and their entries for this user; disabled features and admin-only pages are left out. */
export function menuSections({
  isAdmin,
  features: f,
  dashboards,
  vms,
  servers,
  cloud,
  connHealth,
}: Ctx): MenuSection[] {
  const on = (x: boolean | undefined) => !!x;
  const sections: { key: string; items: (MenuItem | false)[] }[] = [
    {
      key: 'monitor',
      items: [
        { key: 'dashboard', to: '/', label: 'nav.dashboard', icon: 'home' },
        // [dash-D1]
        on(dashboards) && {
          key: 'dashboards',
          to: '/dashboards',
          label: 'infra.dash.menu',
          icon: 'dashboards',
        },
        isAdmin &&
          on(f.assistant) && {
            key: 'assistant',
            to: '/assistant',
            label: 'nav.assistant',
            icon: 'assistant',
          },
        { key: 'events', to: '/events', label: 'nav.events', icon: 'events', badge: 'down' },
        // [grouping] alerts: device incidents (every user; acknowledging is for admins)
        {
          key: 'deviceIncidents',
          to: '/device-incidents',
          label: 'nav.deviceIncidents',
          icon: 'deviceIncidents',
        },
        ingestOn(f as Features) && { key: 'logs', to: '/logs', label: 'nav.logs', icon: 'logs' },
        { key: 'map', to: '/topology', label: 'nav.map', icon: 'map' },
        flowsPageOn(f) && { key: 'flows', to: '/flows', label: 'nav.flows', icon: 'flows' },
        on(cloud) && { key: 'cloud', to: '/cloud', label: 'cloud.menu', icon: 'cloud' }, // [1.10]
        // [idea-S4]
        on(connHealth) && {
          key: 'connHealth',
          to: '/connection-health',
          label: 'infra.connHealth.menu',
          icon: 'connHealth',
        },
        { key: 'find', to: '/find', label: 'nav.find', icon: 'find' },
      ],
    },
    {
      key: 'equipment',
      items: [
        on(f.new_device_alerts) && {
          key: 'newDevices',
          to: '/new-devices',
          label: 'nav.newDevices',
          icon: 'newDevices',
        },
        on(f.config_backup) && {
          key: 'backups',
          to: '/config-backups',
          label: 'nav.backups',
          icon: 'backups',
        },
        isAdmin && {
          key: 'discovery',
          to: '/discovery',
          label: 'nav.discovery',
          icon: 'discovery',
        },
        { key: 'templates', to: '/templates', label: 'nav.templates', icon: 'templates' },
        on(vms) && { key: 'vms', to: '/infra/vms', label: 'infra.s1.menu', icon: 'vms' }, // [infra-S1]
        on(servers) && {
          key: 'servers',
          to: '/infra/servers',
          label: 'infra.s3.menu',
          icon: 'vms',
        }, // [infra-S3]
      ],
    },
    {
      key: 'operations',
      items: [
        { key: 'maintenance', to: '/maintenance', label: 'nav.maintenance', icon: 'maintenance' },
        on(f.reports) && { key: 'reports', to: '/reports', label: 'nav.reports', icon: 'reports' },
        isAdmin && {
          key: 'notifications',
          to: '/notifications',
          label: 'nav.notifications',
          icon: 'notifications',
        },
        // [ops] every signed-in user (own operations)
        { key: 'myOperations', to: '/operations', label: 'nav.myOperations', icon: 'myOperations' },
      ],
    },
    {
      key: 'admin',
      items: [
        isAdmin && { key: 'settings', to: '/settings', label: 'nav.settings', icon: 'settings' },
        isAdmin && { key: 'users', to: '/users', label: 'nav.users', icon: 'users' },
        isAdmin && on(f.audit) && { key: 'audit', to: '/audit', label: 'nav.audit', icon: 'audit' },
        { key: 'tokens', to: '/tokens', label: 'nav.tokens', icon: 'tokens' },
        { key: 'account', to: '/account', label: 'nav.account', icon: 'account' },
      ],
    },
  ];
  return sections
    .map((s) => ({ key: s.key, items: s.items.filter((i): i is MenuItem => !!i) }))
    .filter((s) => s.items.length > 0);
}

/** The entry that matches the current path (the longest `to` that prefixes it). */
export function activeMenuKey(sections: MenuSection[], pathname: string): string | null {
  let best: MenuItem | null = null;
  for (const s of sections)
    for (const i of s.items) {
      const hit =
        i.to === '/' ? pathname === '/' : pathname === i.to || pathname.startsWith(`${i.to}/`);
      if (hit && (!best || i.to.length > best.to.length)) best = i;
    }
  return best?.key ?? null;
}

export const MENU_PIN_KEY = 'netmon.menu.pinned';
export const MENU_TAB_KEY = 'netmon.menu.tab';
export type MenuTab = 'screens' | 'inventory';

/**
 * [prefs] The menu state follows the account (`menu.pinned`, `menu.tab`); this browser's
 * old values are read once for the adoption (and signed out). Storage may be unavailable.
 */
export function readPinned(storage: Pick<Storage, 'getItem'> | undefined = safeStorage()): boolean {
  try {
    return storage?.getItem(MENU_PIN_KEY) === '1';
  } catch {
    return false;
  }
}

export function writePinned(
  pinned: boolean,
  storage: Pick<Storage, 'setItem'> | undefined = safeStorage(),
): void {
  try {
    storage?.setItem(MENU_PIN_KEY, pinned ? '1' : '0');
  } catch {
    /* ignore */
  }
}

export function readMenuTab(
  storage: Pick<Storage, 'getItem'> | undefined = safeStorage(),
): MenuTab {
  try {
    return storage?.getItem(MENU_TAB_KEY) === 'inventory' ? 'inventory' : 'screens';
  } catch {
    return 'screens';
  }
}

export function writeMenuTab(
  tab: MenuTab,
  storage: Pick<Storage, 'setItem'> | undefined = safeStorage(),
): void {
  try {
    storage?.setItem(MENU_TAB_KEY, tab);
  } catch {
    /* ignore */
  }
}

/** [prefs] The earlier per-browser browser values (undefined when this browser never chose). */
export function legacyPinned(
  storage: Pick<Storage, 'getItem'> | undefined = safeStorage(),
): boolean | undefined {
  try {
    const v = storage?.getItem(MENU_PIN_KEY);
    return v === '1' ? true : v === '0' ? false : undefined;
  } catch {
    return undefined;
  }
}

export function legacyMenuTab(
  storage: Pick<Storage, 'getItem'> | undefined = safeStorage(),
): MenuTab | undefined {
  try {
    const v = storage?.getItem(MENU_TAB_KEY);
    return v === 'inventory' || v === 'screens' ? v : undefined;
  } catch {
    return undefined;
  }
}

function safeStorage(): Storage | undefined {
  try {
    return typeof localStorage === 'undefined' ? undefined : localStorage;
  } catch {
    return undefined;
  }
}
