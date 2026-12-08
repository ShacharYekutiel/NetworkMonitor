// [2b-3] Audit log helpers. Pure.
import type { TFunction } from 'i18next';

export const AUDIT_ACTION_PREFIXES = [
  'auth.',
  'device.',
  'group.',
  'sensor.',
  'alert_rule.',
  'notification_channel.',
  'maintenance_window.',
  'event_rule.',
  'topology_link.',
  'discovery_profile.',
  'discovery.',
  'user.',
  'api_token.',
  'settings.',
  'feature.',
  'ingest.',
  // [3]
  'config.',
  'flows.',
  'newdev.',
  'sso.',
  'report.',
  'kiosk_screen.',
  'chatack.',
  'channel.',
  // [3b]
  'assistant.',
  // [profiles]
  'connection_profile.',
];
export const AUDIT_ENTITY_TYPES = [
  'device',
  'group',
  'sensor',
  'alert_rule',
  'notification_channel',
  'maintenance_window',
  'event_rule',
  'topology_link',
  'discovery_profile',
  'user',
  'api_token',
  // [3b]
  'assistant_conversation',
  'assistant_message',
  // [profiles]
  'connection_profile',
];

/** A value of the `changes` diff as text: secrets stay "***", objects as compact JSON. */
export function changeText(v: unknown): string {
  if (v === null || v === undefined) return '—';
  if (typeof v === 'string') return v === '' ? '""' : v;
  if (typeof v === 'number' || typeof v === 'boolean') return String(v);
  try {
    return JSON.stringify(v);
  } catch {
    return String(v);
  }
}

export type ChangeRow = { field: string; old: string; new: string; secret: boolean };

export function changeRows(
  changes: Record<string, [unknown, unknown]> | null | undefined,
): ChangeRow[] {
  if (!changes) return [];
  return Object.entries(changes)
    .filter(([, v]) => Array.isArray(v))
    .map(([field, [o, n]]) => ({
      field,
      old: changeText(o),
      new: changeText(n),
      secret: o === '***' || n === '***',
    }))
    .sort((a, b) => a.field.localeCompare(b.field));
}

/** Failed/anonymous logins and deletions are highlighted. */
export function auditTone(action: string): 'bad' | 'warn' | 'normal' {
  if (action === 'auth.login_failed') return 'bad';
  if (action.endsWith('.delete') || action.endsWith('.revoke') || action === 'feature.disable')
    return 'warn';
  return 'normal';
}

/** "Alert rules · updated" from "alert_rule.update" (unknown verbs as words). */
export function auditActionTitle(t: TFunction, action: string): string {
  const dot = action.indexOf('.');
  const group = dot > 0 ? action.slice(0, dot) : action;
  const verb = dot > 0 ? action.slice(dot + 1) : '';
  // sign-ins read as one word ("Signed in"), the rest as "Alert rules · changed"
  if (group === 'auth' && verb) return t(`audit.authVerb.${verb}`, { defaultValue: action });
  const g = t(`audit.actionGroup.${group}`, { defaultValue: group });
  if (!verb) return g;
  return `${g} · ${t(`audit.verb.${verb}`, { defaultValue: verb.replace(/_/g, ' ') })}`;
}
