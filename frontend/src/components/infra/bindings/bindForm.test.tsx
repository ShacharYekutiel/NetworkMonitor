// [infra-F0] F0-F2b: the bind dialog's typed parameter form (data-model § `params[]`, 9d279d5) and the
// preview lines with the reason for every difference (api.md BindingPreview set counts).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../../../i18n';
import { ApiError } from '../../../api/client';
import type { BindingPreview, PreviewSet, TemplateParam } from '../../../api/infra';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { BindPreview } from './BindPreview';
import {
  initialParamValues,
  ParamsForm,
  paramsBody,
  serverParamErrors,
  type ParamValues,
} from './ParamsForm';

const PARAMS: TemplateParam[] = [
  {
    key: 'port',
    type: 'integer',
    label: { en: 'API port', he: 'פורט API' },
    default: 8080,
    min: 1,
    max: 65535,
  },
  {
    key: 'threshold',
    type: 'number',
    label: { en: 'Alert above', he: 'התראה מעל' },
    default: 80,
    unit: '%',
    help: { en: 'Percent used', he: 'אחוז בשימוש' },
  },
  { key: 'site', type: 'string', label: { en: 'Site name', he: 'שם האתר' }, required: true },
  {
    key: 'names',
    type: 'string_list',
    label: { en: 'Databases', he: 'מסדי נתונים' },
    default: ['master'],
  },
  { key: 'tls', type: 'boolean', label: { en: 'Use TLS', he: 'שימוש ב-TLS' }, default: true },
  {
    key: 'edition',
    type: 'enum',
    label: { en: 'Edition', he: 'מהדורה' },
    default: 'std',
    values: [{ value: 'std', label: { en: 'Standard', he: 'רגילה' } }, 'enterprise'],
  },
];

function Harness({ errors = {} }: { errors?: Record<string, string> }) {
  const [v, setV] = useState<ParamValues>(initialParamValues(PARAMS));
  return (
    <>
      <ParamsForm params={PARAMS} values={v} onChange={setV} serverErrors={errors} />
      <output data-testid="body">{JSON.stringify(paramsBody(PARAMS, v))}</output>
    </>
  );
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
  mockFetch(dashRoutes({}));
});
afterEach(() => vi.unstubAllGlobals());

describe('[infra-F0] F0-F2b parameter form', () => {
  it('one labelled control per type, defaults pre-filled, unit, help, enum labels, required mark', () => {
    render(
      <DashWrap>
        <Harness />
      </DashWrap>,
    );
    const port = screen.getByLabelText(/^API port/) as HTMLInputElement;
    expect([port.type, port.value, port.min, port.max]).toEqual(['number', '8080', '1', '65535']);
    expect(screen.getByText('From 1 to 65535')).toBeTruthy();
    const pct = screen.getByLabelText(/^Alert above/) as HTMLInputElement;
    expect(pct.parentElement!.textContent).toContain('%');
    expect(screen.getByText('Percent used')).toBeTruthy();
    expect((screen.getByRole('checkbox', { name: 'Use TLS' }) as HTMLInputElement).checked).toBe(
      true,
    );
    const ed = screen.getByLabelText(/^Edition/) as HTMLSelectElement;
    expect([...ed.options].map((o) => o.textContent)).toEqual(['Standard', 'enterprise']);
    // required without a default: marked and checked
    expect(screen.getByText(/^Site name/).textContent).toContain('*');
    expect(screen.getAllByTestId('param-error').map((e) => e.textContent)).toEqual(['Required']);
    expect(JSON.parse(screen.getByTestId('body').textContent!)).toEqual({
      port: 8080,
      threshold: 80,
      names: ['master'],
      tls: true,
      edition: 'std',
    });
  });

  it('tags: Enter adds, × removes; numbers typed; out of range flagged', () => {
    render(
      <DashWrap>
        <Harness />
      </DashWrap>,
    );
    const tags = screen.getByTestId('param-tags');
    const input = within(tags).getByRole('textbox');
    fireEvent.change(input, { target: { value: 'sales' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    fireEvent.click(within(tags).getByRole('button', { name: 'Remove master' }));
    fireEvent.change(screen.getByLabelText(/^API port/), { target: { value: '70000' } });
    fireEvent.change(screen.getByLabelText(/^Site name/), { target: { value: 'HQ' } });
    expect(screen.getAllByTestId('param-error').map((e) => e.textContent)).toEqual([
      'Must be from 1 to 65535',
    ]);
    expect(JSON.parse(screen.getByTestId('body').textContent!)).toMatchObject({
      names: ['sales'],
      site: 'HQ',
      port: 70000,
    });
  });

  it('the backend’s 422 messages land on their field', () => {
    const e = new ApiError(422, 'validation_error', 'bad', [
      { loc: ['body', 'params', 'port'], msg: 'must be 1-65535' } as never,
      { loc: ['body', 'template_id'], msg: 'x' } as never,
    ]);
    expect(serverParamErrors(e)).toEqual({ port: 'must be 1-65535' });
    render(
      <DashWrap>
        <Harness errors={serverParamErrors(e)} />
      </DashWrap>,
    );
    expect(screen.getAllByTestId('param-error').map((x) => x.textContent)).toContain(
      'must be 1-65535',
    );
  });

  it('Hebrew labels', async () => {
    mockFetch(dashRoutes({ lang: 'he' }));
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <Harness />
      </DashWrap>,
    );
    expect(screen.getByLabelText(/^פורט API/)).toBeTruthy();
    expect(screen.getByText('מ-1 עד 65535')).toBeTruthy();
  });
});

const set = (o: Partial<PreviewSet>): PreviewSet => ({
  set: 'volumes',
  name: { en: 'Volumes', he: 'כרכים' },
  query: 'volumes',
  rows: 4,
  dropped: { duplicate_key: 0, missing_key: 0, excluded: 0 },
  instances: 4,
  with_sensor: 4,
  capped: 0,
  rows_only: 0,
  max: 50,
  max_clamped_from: null,
  sample: [],
  ...o,
});
const preview = (sets: PreviewSet[], queries: BindingPreview['queries'] = []): BindingPreview => ({
  template_id: 'qa',
  template_version: 1,
  params: {},
  detected_version: '2.4.1',
  version_status: 'supported',
  infra_kind_change: null,
  queries,
  sensors: [{ key: 'health', name: 'Appliance health', channels: ['state'] }],
  sets,
  views: ['volumes'],
  dashboards: [],
  collection_status_sensor: true,
  warnings: [],
});
const heads = () => screen.getAllByTestId('preview-set-head').map((e) => e.textContent);

describe('[infra-F0] F0-F2b preview lines', () => {
  it('every difference has its reason', () => {
    render(
      <DashWrap>
        <BindPreview
          tpl={{
            id: 'qa',
            name: 'QA',
            views: [{ id: 'volumes', title: { en: 'Volumes', he: 'כרכים' }, set: 'volumes' }],
          }}
          p={preview(
            [
              set({
                rows: 4,
                instances: 3,
                with_sensor: 3,
                dropped: { duplicate_key: 0, missing_key: 0, excluded: 1 },
              }),
              set({
                set: 'svc',
                name: { en: 'Services', he: 'שירותים' },
                rows: 9,
                dropped: { duplicate_key: 1, missing_key: 1, excluded: 0 },
                instances: 7,
                with_sensor: 2,
                capped: 2,
                rows_only: 3,
                max: 2,
                max_clamped_from: 100,
                sample: [
                  { key: 'a', label: 'web', will_monitor: true },
                  { key: 'b', label: 'ftp', will_monitor: false },
                ],
              }),
              set({
                set: 'none',
                name: { en: 'Disks', he: 'דיסקים' },
                rows: 0,
                instances: 0,
                with_sensor: 0,
              }),
            ],
            [
              {
                id: 'volumes',
                kind: 'http_get',
                variant: 0,
                status: 'ok',
                message: null,
                right_to_grant: null,
                rows: 1,
              },
              {
                id: 'jobs',
                kind: 'db_query',
                variant: null,
                status: 'denied',
                message: '403',
                right_to_grant: 'VIEW SERVER STATE',
                rows: 0,
              },
              {
                id: 'tasks',
                kind: 'http_get',
                variant: null,
                status: 'not_present',
                message: null,
                right_to_grant: null,
                rows: 0,
              },
            ],
          )}
        />
      </DashWrap>,
    );
    expect(heads()).toEqual([
      'Volumes: 4 rows → 3 items: 1 excluded by the template’s rules — each gets a sensor',
      'Services: 9 rows → 7 items: 1 has no name or key; 1 repeats an earlier row — 2 get a sensor each (web, and 1 more)',
      'Disks: nothing found',
    ]);
    expect(screen.getByTestId('preview-rows-only').textContent).toBe(
      '3 only appear in the table: they do not match the template’s rules for monitoring (ftp, and 2 more)',
    );
    expect(screen.getByTestId('preview-capped').textContent).toBe(
      '2 more are not monitored: over the limit of 2 The template allows 100; this installation’s limit is 2.',
    );
    // query results: one row (singular), denied with the right to grant, not present explained
    const qs = screen.getAllByTestId('preview-query');
    expect(qs[0].textContent).toContain('1 row');
    expect(within(qs[1]).getByTestId('preview-grant').textContent).toBe(
      'Right to grant on the device: VIEW SERVER STATE',
    );
    expect(within(qs[1]).getByTestId('preview-query-why').textContent).toContain('refused access');
    expect(within(qs[2]).getByTestId('preview-query-why').textContent).toContain(
      'does not offer this',
    );
    expect(screen.getByTestId('preview-sensors').textContent).toBe(
      '1 sensor for the device: Appliance health',
    );
  });

  it('Hebrew plural forms', async () => {
    mockFetch(dashRoutes({ lang: 'he' }));
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <BindPreview
          tpl={undefined}
          p={preview(
            [
              set({ rows: 1, instances: 1, with_sensor: 1 }),
              set({ set: 's2', rows: 2, instances: 2, with_sensor: 2 }),
            ],
            [
              {
                id: 'about',
                kind: 'http_get',
                variant: null,
                status: 'ok',
                message: null,
                right_to_grant: null,
                rows: 1,
              },
            ],
          )}
        />
      </DashWrap>,
    );
    expect(heads()).toEqual([
      'כרכים: פריט אחד — לכל אחד ייווצר חיישן',
      'כרכים: שני פריטים — לכל אחד ייווצר חיישן',
    ]);
    expect(screen.getAllByTestId('preview-query')[0].textContent).toContain('שורה אחת');
    expect(screen.getByTestId('preview-sensors').textContent).toContain('חיישן אחד להתקן');
  });

  // [win-preview] the owner's Hebrew UI showed "Set services: 37 matching instances above the limit
  // of 64 …" in English: notes and query messages read warnings_l10n / message_l10n
  const CAPPED =
    'Set services: 37 matching instances above the limit of 64 are kept as rows without sensors.';
  const CAPPED_HE = 'שירותים: 37 פריטים תואמים מעבר למגבלה של 64 נשמרים כשורות בטבלה, ללא חיישנים.';
  const withNotes = (): BindingPreview => ({
    ...preview(
      [],
      [
        {
          id: 'cpu',
          kind: 'perf_counter',
          variant: 0,
          status: 'timeout',
          message: 'timed out after 30 s',
          message_l10n: { en: 'timed out after 30 s', he: 'לא נענה תוך 30 שניות' },
          right_to_grant: null,
          rows: 0,
        },
      ],
    ),
    warnings: ['kerberos_short_hostname', CAPPED, 'a remote text'],
    warnings_l10n: [null, { en: CAPPED, he: CAPPED_HE }, null],
  });

  it('[win-preview] notes and query messages in Hebrew, item by item (a code dropped, its slot kept)', async () => {
    mockFetch(dashRoutes({ lang: 'he' }));
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <BindPreview tpl={undefined} p={withNotes()} />
      </DashWrap>,
    );
    expect(screen.getAllByTestId('preview-warning').map((e) => e.textContent)).toEqual([
      CAPPED_HE,
      'a remote text',
    ]);
    expect(screen.getByTestId('preview-query-why').textContent).toContain('(לא נענה תוך 30 שניות)');
  });

  it('[win-preview] English viewer, or an older server without warnings_l10n → the English lines', async () => {
    await i18n.changeLanguage('en');
    const { unmount } = render(
      <DashWrap>
        <BindPreview tpl={undefined} p={withNotes()} />
      </DashWrap>,
    );
    expect(screen.getAllByTestId('preview-warning').map((e) => e.textContent)).toEqual([
      CAPPED,
      'a remote text',
    ]);
    unmount();
    mockFetch(dashRoutes({ lang: 'he' }));
    await i18n.changeLanguage('he');
    const older: BindingPreview = withNotes();
    delete older.warnings_l10n;
    older.queries = older.queries.map((q) => {
      const o = { ...q };
      delete o.message_l10n;
      return o;
    });
    render(
      <DashWrap>
        <BindPreview tpl={undefined} p={older} />
      </DashWrap>,
    );
    expect(screen.getAllByTestId('preview-warning').map((e) => e.textContent)).toEqual([
      CAPPED,
      'a remote text',
    ]);
    expect(screen.getByTestId('preview-query-why').textContent).toContain('(timed out after 30 s)');
  });
});
