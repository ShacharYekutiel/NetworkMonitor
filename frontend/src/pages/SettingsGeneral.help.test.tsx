// [help] Settings → General: every setting has its (i) help (with the help ON).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import i18n from '../i18n';
import type { Settings } from '../api/types';
import { expectEveryFieldHasHelp } from '../test/help';
import { mountWithHelp } from '../test/helpMount';
import { GeneralCard, PortsCard, SmtpCard } from './SettingsPage';
import { ImportantPortsCard, SensorEventNoiseCard } from '../components/settings/NoiseSettings';
import { SecurityCard } from '../components/settings/SecuritySettings';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const STORED = {
  smtp: {
    host: 'mail.example.net',
    port: 587,
    security: 'starttls',
    username: 'netmon',
    password: null,
    password_set: true,
    from_address: 'netmon@example.net',
    from_name: 'NetMonitor',
  },
  retention_days: 90,
  event_retention_days: 365,
  default_interval_s: 60,
  default_language: 'en',
  public_base_url: 'https://netmon.example.net',
  timezone: 'UTC',
  topology_refresh_min: 30,
  port_inventory_min: 10,
  uplink_mac_threshold: 5,
  port_mac_retention_days: 30,
  reverse_dns: true,
  important_port_criteria: ['uplink', 'lag', 'trunk', 'irf'],
  important_port_description_pattern: 'core-uplink',
  important_port_auto_sensor: true,
  egress_allow_loopback: false,
  session_max_age_h: 168,
  login_ip_max_failures: 20,
  login_user_slowdown_after: 5,
  frame_ancestors: ['https://wall.example.net'],
} as unknown as Settings;

describe('[help] Settings → General', () => {
  for (const lang of ['en', 'he'] as const) {
    it(`every field of every card has help (${lang})`, async () => {
      await i18n.changeLanguage(lang);
      const { container } = mountWithHelp(
        <>
          <GeneralCard settings={STORED} />
          <PortsCard settings={STORED} />
          <SensorEventNoiseCard settings={STORED} />
          <ImportantPortsCard settings={STORED} />
          <SmtpCard settings={STORED} />
          <SecurityCard settings={STORED} />
        </>,
        { settings: STORED },
      );
      const r = expectEveryFieldHasHelp(container);
      expect(r).toEqual({ fields: 39, covered: 39 });
      await i18n.changeLanguage('en');
    });
  }
});
