// [ops] The operation detail's parameter values in words (en + he); raw values only for free text
// and for values the app has no label for.
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import i18n from '../i18n';
import type { DeviceTemplate } from '../api/types';
import type { Operation, OperationKind } from '../api/operations';
import { paramValue } from './opParams';

const TEMPLATES = [
  {
    id: 'hpe_comware',
    name: { en: 'HPE Comware switch', he: 'מתג HPE Comware' },
    priority: 10,
  },
  { id: 'cisco_ios', name: { en: 'Cisco IOS', he: 'Cisco IOS' }, priority: 5 },
] as unknown as DeviceTemplate[];

const op = (kind: OperationKind, params: Operation['params'] = {}) => ({ kind, params });
const v = (kind: OperationKind, key: string, params: Operation['params'] = {}) =>
  paramValue(i18n.t.bind(i18n), op(kind, params), key, params[key], {
    templates: TEMPLATES,
    lang: i18n.language,
  });

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('[ops] paramValue', () => {
  it('template.apply: the template display name (any vendor) and the ports choice', () => {
    const p = { template_id: 'hpe_comware', template_name: 'HPE Comware', interfaces: 'all' };
    expect(v('template.apply', 'template_id', p)).toBe('HPE Comware switch');
    expect(v('template.apply', 'template_id', { template_id: 'cisco_ios' })).toBe('Cisco IOS');
    expect(v('template.apply', 'interfaces', p)).toBe('All');
    expect(v('template.apply', 'interfaces', { interfaces: 'important' })).toBe('Important ports');
    expect(v('template.apply', 'interfaces', { interfaces: 'none' })).toBe('None');
    expect(v('template.apply', 'interfaces', { interfaces: 12 })).toBe('12');
    // free text stays as it is
    expect(v('template.apply', 'template_name', p)).toBe('HPE Comware');
  });

  it('unknown values fall back to the raw value', () => {
    expect(v('template.apply', 'template_id', { template_id: 'acme_os' })).toBe('acme_os');
    expect(v('template.apply', 'interfaces', { interfaces: 'some_new' })).toBe('some_new');
    expect(v('sensors.bulk_impact', 'impact', { impact: 'odd' })).toBe('odd');
    expect(v('sensors.create_many', 'type', { type: 'future_type' })).toBe('future_type');
    expect(v('alert_rule.existing_problems', 'action', { action: 'other' })).toBe('other');
    expect(v('export.audit_csv', 'entity_type', { entity_type: 'gizmo' })).toBe('gizmo');
  });

  it('the other enum-like values, as their own screens label them', () => {
    expect(v('alert_rule.existing_problems', 'action', { action: 'summary' })).toBe(
      'Send one summary message per channel',
    );
    expect(v('alert_rule.existing_problems', 'action', { action: 'notify' })).toBe(
      'Notify them as new problems',
    );
    expect(v('syslog.cleanup', 'action', { action: 'drop' })).toBe('Drop');
    expect(v('syslog.cleanup', 'action', { action: 'keep', keep_n: 5 })).toBe('Keep newest 5');
    expect(v('sensors.bulk_impact', 'impact', { impact: 'critical' })).toBe('Critical');
    expect(v('sensors.bulk_severity', 'severity_down', { severity_down: 'major' })).toBe('Major');
    expect(v('sensors.bulk_severity', 'severity_warning', { severity_warning: null })).toBe(
      'Automatic (by the mapping)',
    );
    expect(v('sensors.bulk_event_noise', 'flap', { flap: 'off' })).toBe('Off');
    expect(v('sensors.bulk_event_noise', 'debounce_polls', { debounce_polls: null })).toBe(
      'Inherit',
    );
    expect(v('sensors.create_many', 'type', { type: 'ping' })).toBe('Ping');
    expect(v('sensors.create_many', 'type', { type: 'mixed' })).toBe('Several types');
    expect(v('export.assistant_table', 'source', { source: 'data' })).toBe(
      'Full data from the system',
    );
    expect(v('export.assistant_table', 'format', { format: 'xlsx' })).toBe('Excel (.xlsx)');
    expect(v('export.audit_csv', 'entity_type', { entity_type: 'device' })).toBe('Device');
    expect(v('export.audit_csv', 'action', { action: 'device.' })).toBe('Devices');
    expect(v('event_rules.enable_many', 'enabled', { enabled: true })).toBe('Yes');
    // a name is never translated, even when it looks like a key
    expect(v('discovery.scan', 'profile_name', { profile_name: 'all' })).toBe('all');
  });

  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    expect(v('template.apply', 'template_id', { template_id: 'hpe_comware' })).toBe(
      'מתג HPE Comware',
    );
    expect(v('template.apply', 'interfaces', { interfaces: 'all' })).toBe('הכול');
    expect(v('template.apply', 'interfaces', { interfaces: 'important' })).toBe('פורטים חשובים');
    expect(v('alert_rule.existing_problems', 'action', { action: 'summary' })).toBe(
      'לשלוח הודעת סיכום אחת לכל ערוץ',
    );
    expect(v('sensors.bulk_impact', 'impact', { impact: 'critical' })).toBe('קריטי');
    expect(v('sensors.bulk_event_noise', 'debounce', { debounce: 'inherit' })).toBe('בירושה');
    expect(v('sensors.create_many', 'type', { type: 'mixed' })).toBe('כמה סוגים');
    expect(v('export.audit_csv', 'entity_type', { entity_type: 'device' })).toBe('התקן');
    expect(v('template.apply', 'template_id', { template_id: 'acme_os' })).toBe('acme_os');
  });
});
