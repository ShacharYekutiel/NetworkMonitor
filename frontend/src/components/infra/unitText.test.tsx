// [infra-S1] Units from param_defs / template params in the viewer's language: the condition
// settings of the vCenter card ("Warning after (days)" → "(ימים)") and the bind dialog's parameter
// form; symbols (%, KB/s) and unknown codes as they come.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../../i18n';
import type { ConditionInfo } from '../../api/infraVsphere';
import type { TemplateParam } from '../../api/infra';
import { mockFetch } from '../../test/v13';
import { DashWrap, dashRoutes } from '../../test/dash';
import { ConditionsSettings } from './vsphere/ConditionsSettings';
import { initialParamValues, ParamsForm, type ParamValues } from './bindings/ParamsForm';
import { KNOWN_UNITS, unitText } from './unitText';

const ti = (k: string) => i18n.t(`infra.${k}`);
const cond: ConditionInfo = {
  condition: 'snapshot_age',
  name: { en: 'Old snapshots', he: 'תמונות מצב ישנות' },
  enabled: true,
  params: { warning_days: 3, down_days: 14 },
  param_defs: [
    {
      key: 'warning_days',
      type: 'integer',
      min: 1,
      max: 3650,
      unit: 'days',
      label: { en: 'Warning after', he: 'אזהרה אחרי' },
    },
    {
      key: 'down_days',
      type: 'integer',
      min: 1,
      max: 3650,
      unit: 'days',
      label: { en: 'Down after', he: 'תקלה אחרי' },
    },
  ],
  sensor_id: 6,
  objects: { down: 0, warning: 0 },
};
const pct: ConditionInfo = {
  ...cond,
  condition: 'guest_disk_full',
  name: { en: 'Guest disk full', he: 'דיסק האורח מלא' },
  params: { warning_pct: 85, down_pct: 95 },
  param_defs: [
    {
      key: 'warning_pct',
      type: 'integer',
      min: 1,
      max: 100,
      unit: '%',
      label: { en: 'Warning at', he: 'אזהרה ב' },
    },
  ],
};

function routes(lang: 'en' | 'he') {
  const base = dashRoutes({ lang });
  return (m: string, url: string, body: unknown) =>
    url === '/api/infra/vsphere/7/conditions'
      ? { status: 200, body: { items: [cond, pct] } }
      : base(m, url, body);
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S1] unit texts', () => {
  it('known word units translated in both languages; symbols and unknown codes as they come', async () => {
    for (const lang of ['en', 'he']) {
      await i18n.changeLanguage(lang);
      for (const u of KNOWN_UNITS) expect(unitText(ti, u)).not.toContain('s1.unit');
    }
    await i18n.changeLanguage('he');
    expect(unitText(ti, 'days')).toBe('ימים');
    expect(unitText(ti, 's')).toBe('שניות');
    expect(unitText(ti, '%')).toBe('%');
    expect(unitText(ti, 'KB/s')).toBe('KB/s');
    expect(unitText(ti, 'furlongs')).toBe('furlongs');
  });

  it('condition settings: "(days)" in Hebrew is "(ימים)", % stays %', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes('he'));
    render(
      <DashWrap>
        <ConditionsSettings bindingId={7} admin />
      </DashWrap>,
    );
    const rows = await screen.findAllByTestId('vc-cond');
    expect(rows[0]).toHaveTextContent('אזהרה אחרי (ימים)');
    expect(rows[0]).toHaveTextContent('תקלה אחרי (ימים)');
    expect(rows[0].textContent).not.toContain('(days)');
    expect(rows[1]).toHaveTextContent('אזהרה ב (%)');
  });

  it('English: "(days)"', async () => {
    mockFetch(routes('en'));
    render(
      <DashWrap>
        <ConditionsSettings bindingId={7} admin />
      </DashWrap>,
    );
    expect((await screen.findAllByTestId('vc-cond'))[0]).toHaveTextContent('Warning after (days)');
  });

  it('bind dialog parameters: a word unit translated, a symbol unit kept', async () => {
    await i18n.changeLanguage('he');
    mockFetch(dashRoutes({ lang: 'he' }));
    const params: TemplateParam[] = [
      {
        key: 'interval',
        type: 'integer',
        label: { en: 'Interval', he: 'מרווח' },
        default: 60,
        unit: 's',
      },
      {
        key: 'limit',
        type: 'integer',
        label: { en: 'Limit', he: 'מגבלה' },
        default: 80,
        unit: '%',
      },
    ];
    function H() {
      const [v, setV] = useState<ParamValues>(initialParamValues(params));
      return <ParamsForm params={params} values={v} onChange={setV} serverErrors={{}} />;
    }
    const { container } = render(
      <DashWrap>
        <H />
      </DashWrap>,
    );
    expect(within(container).getByText('שניות')).toBeInTheDocument();
    expect(within(container).getByText('%')).toBeInTheDocument();
    expect(container.textContent).not.toContain(' s');
  });
});
