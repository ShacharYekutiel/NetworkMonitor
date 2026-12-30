import { afterAll, describe, expect, it } from 'vitest';
import i18n from '../i18n';
import { stepFailure, stepLabel } from './assistant';

// [1.10] Every tool of the backend allow-list (backend/netmon/assistant/tools.py ORDER).
const BACKEND_TOOLS = [
  'search_devices',
  'get_device',
  'list_problems',
  'search_sensors',
  'get_sensor_history',
  'list_events',
  'list_maintenance',
  'topology_neighbors',
  'topology_path',
  'get_device_ports',
  'find_mac_or_ip',
  'availability',
  'list_groups',
  'get_timeline',
  'search_syslog',
  'syslog_stats',
  'search_traps',
  'flow_top',
  'flow_interface_series',
  'list_new_devices',
  'config_versions',
  'config_diff',
  'config_search',
  'list_notification_channels',
  'search_knowledge',
  'export_table',
  'list_cloud_connections',
  'list_cloud_resources',
  'list_cloud_changes',
  'list_infra_objects',
  'get_infra_status',
  'flow_search',
  'flow_requests_replies',
  'flow_filter_check',
];

const step = (tool: string) => ({ tool, label_key: `assistant.tool.${tool}` });

describe('[1.10] tool step labels', () => {
  afterAll(() => i18n.changeLanguage('en'));

  it.each(['en', 'he'])(
    'every backend tool has its own label in %s, never the raw id',
    async (lng) => {
      await i18n.changeLanguage(lng);
      const generic = i18n.t('assistant.tool.generic');
      for (const tool of BACKEND_TOOLS) {
        const label = stepLabel(i18n.t, step(tool));
        if (tool.includes('_')) expect(label, tool).not.toContain(tool);
        expect(label, tool).not.toBe(tool);
        expect(label, tool).not.toBe(generic);
      }
    },
  );

  it('an unknown tool reads as the generic "Working…" in both languages', async () => {
    await i18n.changeLanguage('en');
    expect(stepLabel(i18n.t, step('brand_new_tool'))).toBe('Working…');
    expect(stepLabel(i18n.t, { tool: 'x_y', label_key: '' })).toBe('Working…');
    expect(stepLabel(i18n.t, { tool: 'Weird Tool', label_key: 'other.key' })).toBe('Working…');
    await i18n.changeLanguage('he');
    const he = stepLabel(i18n.t, step('brand_new_tool'));
    expect(he).toBe('עובד…');
    expect(he).not.toContain('brand_new_tool');
  });

  it('a failed step shows the reason in words, never the raw code', async () => {
    await i18n.changeLanguage('en');
    expect(stepFailure(i18n.t, 'feature_disabled')).toBe('failed: this feature is turned off');
    expect(stepFailure(i18n.t, 'some_new_code')).toBe('failed');
    expect(stepFailure(i18n.t, null)).toBe('failed');
    await i18n.changeLanguage('he');
    for (const code of [
      'feature_disabled',
      'not_found',
      'invalid_arguments',
      'timeout',
      'range_too_large',
      'unknown_tool',
      'internal',
      'some_new_code',
    ]) {
      const s = stepFailure(i18n.t, code);
      expect(s, code).not.toContain(code);
      expect(s.startsWith('נכשל'), code).toBe(true);
    }
  });
});
