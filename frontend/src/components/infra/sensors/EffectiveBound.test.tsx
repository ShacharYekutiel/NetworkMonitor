// [infra-S5] Setting-backed bounds (owner items 19-21) and caps that name their setting:
// - ThresholdEditor: a sensor without `effective_thresholds` renders exactly as before (he / en,
//   390 px); with it, each bound says the value in force and its source — the setting named and
//   linked, the binding's parameter, or this sensor; the sensor's own value is never replaced by the
//   setting's (it stays after the setting changed, and the effective value is never sent).
// - The bind preview names a set's `max_setting` (linked).
// - The bindings tab: one GET /api/bindings/{id}/sets per binding row (none without sets), and a set
//   whose last sync was capped says "showing N of M — capped by <setting>" (linked).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { BindingPreview } from '../../../api/infra';
import type { Sensor } from '../../../api/types';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap, stubViewport, viewerUser } from '../../../test/dash';
import { ThresholdEditor } from '../../ThresholdEditor';
import { BindPreview } from '../bindings/BindPreview';
import { BindingsTab } from '../bindings/BindingsTab';
import { AuthResolved, waitForAuth } from '../testAuth';

const ch = (key: string, extra: object = {}) => ({
  key,
  unit: 'h',
  warning_min: null,
  warning_max: null,
  down_min: null,
  down_max: null,
  last_value: 12,
  status: 'up',
  ...extra,
});
const sensor = (channels: object[]): Sensor =>
  ({
    id: 77,
    device_id: 8,
    device_name: 'sql01',
    group_id: 1,
    name: 'Sales',
    type: 'infra',
    config: {},
    interval_s: 60,
    enabled: true,
    status: 'up',
    status_message: '',
    last_check_at: null,
    last_status_change_at: null,
    primary_channel: 'full_backup_age_h',
    channels,
    sort_order: 0,
    acknowledgement: null,
    in_maintenance: false,
    created_at: '',
    updated_at: '',
  }) as unknown as Sensor;
const fromSetting = (value: number, setting = 'infra_sql_backup_full_warning_h') => ({
  value,
  source: 'setting',
  setting,
  param: 'backup_full_warning_h',
});

function setup(
  o: { viewer?: boolean; lang?: 'en' | 'he' } = {},
  over?: (m: string, url: string, body: unknown) => { status: number; body?: unknown } | undefined,
) {
  return mockFetch((m, url, body) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return {
        status: 200,
        body: { user: { ...(o.viewer ? viewerUser : adminUser), language: o.lang ?? 'en' } },
      };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: o.lang ?? 'en', features: { infra_applications: true } },
      };
    return undefined;
  });
}
const showEditor = async (s: Sensor, readOnly = false) => {
  const r = render(
    <DashWrap>
      <ThresholdEditor sensor={s} readOnly={readOnly} />
      <AuthResolved />
    </DashWrap>,
  );
  // admin controls appear once the session is known (see ../testAuth.tsx)
  await waitForAuth();
  return r;
};
const input = (bound: string) =>
  screen.getByLabelText(
    new RegExp(`full_backup_age_h ${i18n.t(`thresholds.${bound}`)}$`),
  ) as HTMLInputElement;

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S5] ThresholdEditor: setting-backed bounds', () => {
  it.each(['en', 'he'] as const)(
    'a non-infra sensor renders exactly as before (%s, 390 px): no source line, label = caption + input',
    async (lang) => {
      stubViewport(390);
      await i18n.changeLanguage(lang);
      setup({ lang });
      const { container } = await showEditor(
        sensor([ch('ping_ms', { unit: 'ms', warning_max: 200 }), ch('loss_pct', { unit: '%' })]),
      );
      await waitFor(() => expect(i18n.language).toBe(lang));
      expect(screen.queryByTestId('effective-bound')).toBeNull();
      const labels = container.querySelectorAll('label');
      expect(labels).toHaveLength(8);
      for (const l of labels) {
        expect(l.children).toHaveLength(2);
        expect(l.children[0].tagName).toBe('SPAN');
        expect(l.children[1].tagName).toBe('INPUT');
      }
    },
  );

  it('from a setting: the value in force, the setting named and linked; the field stays empty and editable', async () => {
    setup();
    await showEditor(
      sensor([
        ch('full_backup_age_h', {
          effective_thresholds: {
            warning_max: fromSetting(168),
            down_max: {
              value: 400,
              source: 'param',
              setting: 'infra_sql_backup_full_down_h',
              param: 'backup_full_down_h',
            },
          },
        }),
      ]),
    );
    const lines = await screen.findAllByTestId('effective-bound');
    const w = lines.find((l) => l.dataset.bound === 'warning_max')!;
    expect(w).toHaveAttribute('data-source', 'setting');
    expect(w).toHaveTextContent('In force: 168 h · from setting Full backup age for warning');
    expect(within(w).getByRole('link', { name: 'Full backup age for warning' })).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_sql_backup_full_warning_h',
    );
    const d = lines.find((l) => l.dataset.bound === 'down_max')!;
    expect(d).toHaveTextContent("In force: 400 h · from this template link's parameter");
    expect(input('warning_max').value).toBe('');
    expect(input('warning_max').disabled).toBe(false);
  });

  it('viewer: the setting is named without a link', async () => {
    setup({ viewer: true });
    await showEditor(
      sensor([
        ch('full_backup_age_h', { effective_thresholds: { warning_max: fromSetting(168) } }),
      ]),
      true,
    );
    await waitForAuth('viewer'); // absent controls below mean "viewer", not "loading"
    await waitFor(() =>
      expect(screen.getByTestId('effective-bound')).toHaveTextContent(
        'Full backup age for warning',
      ),
    );
    expect(within(screen.getByTestId('effective-bound')).queryByRole('link')).toBeNull();
  });

  it('the sensor’s own value wins: it stays after the setting changed, and the effective value is never sent', async () => {
    const calls = setup({}, (m, url, body) =>
      m === 'PATCH' && url === '/api/sensors/77'
        ? {
            status: 200,
            body: sensor([ch('full_backup_age_h', { warning_max: 100, ...(body as object) })]),
          }
        : undefined,
    );
    const own = (settingValue: number) =>
      sensor([
        ch('full_backup_age_h', {
          warning_max: 100,
          effective_thresholds: {
            warning_max: {
              value: 100,
              source: 'sensor',
              setting: 'infra_sql_backup_full_warning_h',
              param: 'backup_full_warning_h',
            },
            down_max: fromSetting(settingValue, 'infra_sql_backup_full_down_h'),
          },
        }),
      ]);
    const v = await showEditor(own(336));
    const w = () =>
      screen.getAllByTestId('effective-bound').find((l) => l.dataset.bound === 'warning_max')!;
    await waitFor(() => expect(w()).toHaveTextContent('In force: 100 h · set on this sensor'));
    expect(input('warning_max').value).toBe('100');
    // the setting changed (336 → 500): the refetched sensor still carries its own 100
    v.rerender(
      <DashWrap>
        <ThresholdEditor sensor={own(500)} readOnly={false} />
      </DashWrap>,
    );
    await waitFor(() =>
      expect(
        screen.getAllByTestId('effective-bound').find((l) => l.dataset.bound === 'down_max'),
      ).toHaveTextContent('500'),
    );
    expect(input('warning_max').value).toBe('100');
    expect(w()).toHaveAttribute('data-source', 'sensor');
    // saving another bound sends only that bound: never the setting's value, never the override
    fireEvent.change(input('warning_min'), { target: { value: '1' } });
    fireEvent.click(screen.getByRole('button', { name: i18n.t('thresholds.save') }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.find((c) => c.method === 'PATCH')!.body).toEqual({
      channels: [{ key: 'full_backup_age_h', warning_min: 1 }],
    });
  });

  it('Hebrew at 390 px: the source in Hebrew', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    setup({ lang: 'he' });
    await showEditor(
      sensor([
        ch('full_backup_age_h', { effective_thresholds: { warning_max: fromSetting(168) } }),
      ]),
    );
    expect(await screen.findByTestId('effective-bound')).toHaveTextContent(
      'מההגדרה גיל גיבוי מלא לאזהרה',
    );
  });
});

describe('[infra-S6] status_from channels (B7 83e1217): effective_thresholds.status', () => {
  const statusOf = (value: string) => ({
    value,
    source: 'setting',
    setting: 'infra_exchange_db_not_preferred_status',
    param: null,
  });

  it.each(['en', 'he'] as const)(
    'a channel with only the status key: one line "Status: from setting <name> (<value>)", linked (%s)',
    async (lang) => {
      await i18n.changeLanguage(lang);
      setup({ lang });
      const { container } = await showEditor(
        sensor([
          ch('databases_not_preferred', {
            unit: '',
            effective_thresholds: { status: statusOf('off') },
          }),
        ]),
      );
      const line = await screen.findByTestId('effective-status');
      await waitFor(() => expect(line).toHaveAttribute('data-value', 'off'));
      expect(screen.getAllByTestId('effective-status')).toHaveLength(1);
      expect(screen.queryByTestId('effective-bound')).toBeNull();
      const name = i18n.t('infra.limits.name.infra_exchange_db_not_preferred_status', {
        lng: lang,
      });
      expect(line).toHaveTextContent(name);
      expect(line).toHaveTextContent(i18n.t('infra.s6.bound.statusValue.off', { lng: lang }));
      expect(within(line).getByRole('link', { name })).toHaveAttribute(
        'href',
        '/settings?tab=features#infra-limit-infra_exchange_db_not_preferred_status',
      );
      // the four inputs are still there and editable
      expect(container.querySelectorAll('input')).toHaveLength(4);
      await i18n.changeLanguage('en');
    },
  );

  it('the extra key beside setting-backed bounds: both shown, nothing breaks; an unknown value is ignored', async () => {
    setup();
    const v = await showEditor(
      sensor([
        ch('full_backup_age_h', {
          effective_thresholds: { warning_max: fromSetting(168), status: statusOf('down') },
        }),
      ]),
    );
    expect(await screen.findByTestId('effective-bound')).toHaveTextContent('In force: 168 h');
    expect(screen.getByTestId('effective-status')).toHaveTextContent(
      'Status: from setting Database not on its preferred server (down)',
    );
    v.unmount();
    await showEditor(
      sensor([ch('full_backup_age_h', { effective_thresholds: { status: { value: 'purple' } } })]),
    );
    await waitFor(() => expect(screen.getAllByRole('textbox').length).toBeGreaterThan(0));
    expect(screen.queryByTestId('effective-status')).toBeNull();
  });
});

describe('[infra-S5] caps name their setting', () => {
  it('bind preview: the set’s max_setting is named and linked', async () => {
    setup();
    const p = {
      template_id: 'mssql_instance',
      template_version: 1,
      params: {},
      detected_version: null,
      version_status: null,
      infra_kind_change: null,
      queries: [],
      sensors: [],
      sets: [
        {
          set: 'databases',
          name: { en: 'Databases', he: 'מסדי נתונים' },
          query: 'databases',
          rows: 900,
          dropped: { duplicate_key: 0, missing_key: 0, excluded: 0 },
          instances: 900,
          with_sensor: 500,
          capped: 400,
          rows_only: 0,
          max: 500,
          max_clamped_from: null,
          sample: [],
          max_setting: 'infra_sql_database_sensor_max',
        },
      ],
      views: [],
      dashboards: [],
      collection_status_sensor: true,
      warnings: [],
    } as unknown as BindingPreview;
    render(
      <DashWrap>
        <BindPreview p={p} tpl={undefined} />
        <AuthResolved />
      </DashWrap>,
    );
    await waitForAuth(); // the setting link is an admin's
    const s = await screen.findByTestId('preview-max-setting');
    expect(s).toHaveTextContent('Raise: Databases with their own sensor');
    await waitFor(() =>
      expect(within(s).getByRole('link')).toHaveAttribute(
        'href',
        '/settings?tab=features#infra-limit-infra_sql_database_sensor_max',
      ),
    );
  });

  it('bindings tab: one sets request per binding with sets; a capped set says showing N of M — capped by the setting', async () => {
    const calls = setup({}, (_m, url) => {
      if (url === '/api/devices/8/bindings')
        return {
          status: 200,
          body: {
            items: [
              {
                id: 5,
                template_id: 'mssql_instance',
                template_name: { en: 'SQL Server instance', he: 'SQL' },
                template_version: 1,
                instance_key: '',
                params: {},
                state: 'active',
                version_status: null,
                queries: [],
                upgrade_available: null,
                sensor_count: 3,
                set_count: 2,
                view_ids: [],
              },
              {
                id: 6,
                template_id: 'http_api',
                template_name: { en: 'API', he: 'API' },
                template_version: 1,
                instance_key: '',
                params: {},
                state: 'active',
                version_status: null,
                queries: [],
                upgrade_available: null,
                sensor_count: 1,
                set_count: 0,
                view_ids: [],
              },
            ],
          },
        };
      if (url === '/api/bindings/5/sets')
        return {
          status: 200,
          body: {
            items: [
              {
                id: 1,
                binding_id: 5,
                set_key: 'databases',
                name: { en: 'Databases', he: 'מסדי נתונים' },
                max_instances: 500,
                capped: true,
                last_sync_at: null,
                last_sync_result: { capped: 400, limit_setting: 'infra_sql_database_sensor_max' },
                counts: { present: 900, missing: 0, monitored: 500, ignored: 0 },
              },
              {
                id: 2,
                binding_id: 5,
                set_key: 'jobs',
                name: { en: 'Jobs', he: 'משימות' },
                max_instances: 500,
                capped: false,
                last_sync_at: null,
                last_sync_result: { capped: 0 },
                counts: { present: 3, missing: 0, monitored: 0, ignored: 0 },
              },
            ],
          },
        };
      return undefined;
    });
    render(
      <DashWrap>
        <BindingsTab deviceId={8} />
        <AuthResolved />
      </DashWrap>,
    );
    await waitForAuth(); // the setting link is an admin's
    const line = await screen.findByTestId('set-capped');
    expect(line).toHaveAttribute('data-set', 'databases');
    expect(line).toHaveTextContent(
      'Databases: showing 500 of 900 — capped by Databases with their own sensor',
    );
    expect(within(line).getByRole('link')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_sql_database_sensor_max',
    );
    expect(screen.getAllByTestId('set-capped')).toHaveLength(1);
    expect(calls.filter((c) => c.url === '/api/bindings/5/sets')).toHaveLength(1);
    expect(calls.some((c) => c.url === '/api/bindings/6/sets')).toBe(false);
  });
});
