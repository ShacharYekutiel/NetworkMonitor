// [infra-F0] F0-F2: the Templates page additions against responses captured from the running
// backend (c01df54, fixture qa_appliance): the service card with the safety summary and version
// coverage, the filter, import (dry run → summary / refusal messages → replace → save) and export.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { TemplatesPage } from '../../../pages/TemplatesPage';
import type { SafetySummary, TemplateImportPreview } from '../../../api/infra';
import { SafetySummaryView } from './SafetySummaryView';
import real from './__fixtures__/real-templates.json';

type Over = (m: string, u: string, b: unknown) => { status: number; body?: unknown } | undefined;

function routes(o: { areas: boolean; service?: boolean; lang?: 'en' | 'he'; more?: Over }) {
  const base = dashRoutes({ lang: o.lang });
  return (m: string, url: string, body: unknown) => {
    const x = o.more?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: o.lang ?? 'en', features: { infra_applications: o.areas } },
      };
    if (m === 'GET' && url === '/api/device-templates/qa_appliance')
      return { status: 200, body: real.serviceDetail };
    if (m === 'GET' && url === '/api/device-templates')
      return {
        status: 200,
        body: {
          items: o.service ? [real.device, real.service] : [real.device],
          library: real.library,
        },
      };
    return base(m, url, body);
  };
}

const show = () =>
  render(
    <DashWrap>
      <TemplatesPage />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const summary = (over: Partial<SafetySummary> = {}): SafetySummary => ({
  ...(real.service.safety as SafetySummary),
  ...over,
});

describe('[infra-F0] F0-F2 Templates page', () => {
  it('every area OFF: the page as today (no filter, no import, no service card)', async () => {
    mockFetch(routes({ areas: false }));
    show();
    await screen.findByText('OPNsense / pfSense firewall');
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('tpl-filter')).toBeNull();
    expect(screen.queryByTestId('tpl-import-open')).toBeNull();
    expect(screen.queryByTestId('service-template')).toBeNull();
  });

  it('ON: the service card (marks, counts, coverage, safety summary, variants) and the filter', async () => {
    mockFetch(routes({ areas: true, service: true }));
    show();
    const card = await screen.findByTestId('service-template');
    expect(card.textContent).toContain('Service template');
    expect(card.textContent).toContain('Your own');
    // [1.11 stage D] an area is no switch any more: nothing is "needed"
    expect(card.textContent).not.toContain('Needs:');
    expect(card.textContent).toContain('For: Service, Server');
    expect(within(card).getByTestId('tpl-bound').textContent).toBe('Not bound to a device yet');
    expect(card.textContent).toContain('>=2.0,<3.0');
    expect(
      within(card)
        .getAllByTestId('safety-class')
        .map((b) => b.getAttribute('data-class')),
    ).toEqual(['R1']);
    expect(within(card).getByTestId('safety-hosts').textContent).toBe(
      'Contacts only the device it is bound to',
    );
    expect(within(card).getAllByTestId('safety-read')).toHaveLength(8);
    // the version coverage comes from the detail endpoint when the details open
    fireEvent.click(within(card).getByTestId('tpl-details').querySelector('summary')!);
    fireEvent(within(card).getByTestId('tpl-details'), new Event('toggle'));
    const variants = await within(card).findAllByTestId('tpl-variant');
    expect(within(card).getAllByTestId('tpl-query')[1].textContent).toContain('Appliance health');
    expect(variants.map((v) => v.getAttribute('data-verified'))).toEqual([
      'true',
      'true',
      'false',
      'false',
      'false',
      'false',
    ]);
    expect(within(card).getByTestId('tpl-export').getAttribute('href')).toBe(
      '/api/device-templates/qa_appliance/export',
    );
    // the filter
    fireEvent.click(
      within(screen.getByTestId('tpl-filter')).getByRole('tab', { name: 'Service templates' }),
    );
    await waitFor(() => expect(screen.queryByText('OPNsense / pfSense firewall')).toBeNull());
    expect(screen.getByTestId('service-template')).toBeTruthy();
  });

  it('safety summary: R1 / R2 / X, references, user SQL, override, warnings', () => {
    render(
      <DashWrap>
        <SafetySummaryView
          s={summary({
            overrides_builtin: true,
            kinds: [
              { kind: 'http_get', safety_class: 'R1', queries: 2 },
              { kind: 'sql_query', safety_class: 'R2', queries: 1 },
              { kind: 'ssh_command', safety_class: 'X', queries: 1 },
            ],
            by_reference: ['linux.df'],
            user_sql: 1,
          })}
        />
      </DashWrap>,
    );
    const kinds = screen.getAllByTestId('safety-kind').map((k) => k.textContent);
    expect(kinds).toEqual([
      'http_getR1 · structured read2 queries',
      'sql_queryR2 · sensitive read1 query',
      'ssh_commandX · shipped command by reference1 query',
    ]);
    expect(screen.getByTestId('safety-byref').textContent).toContain('linux.df');
    expect(screen.getByTestId('safety-usersql')).toBeTruthy();
    expect(screen.getByTestId('safety-overrides')).toBeTruthy();
    expect(screen.getByTestId('safety-warnings').textContent).toContain(
      'not verified on real equipment',
    );
  });

  it('import: refusal messages with their paths; nothing saved', async () => {
    const refused: TemplateImportPreview = {
      ok: false,
      summary: null,
      errors: [
        {
          source: 'user',
          file: 'x.yaml',
          template_id: 'x',
          path: 'queries[0].statement',
          message: 'user SQL is turned off (setting infra_user_sql_allowed)',
        },
        {
          source: 'user',
          file: 'x.yaml',
          template_id: 'x',
          path: 'requires.feature',
          message: 'the requires.feature dashboards is not an infrastructure feature',
        },
      ],
      digest: 'a'.repeat(64),
      exists: 'none',
    };
    const calls = mockFetch(
      routes({
        areas: true,
        more: (m, u) =>
          m === 'POST' && u === '/api/device-templates/import'
            ? { status: 200, body: refused }
            : undefined,
      }),
    );
    show();
    fireEvent.click(await screen.findByTestId('tpl-import-open'));
    const dlg = await screen.findByTestId('tpl-import');
    fireEvent.change(within(dlg).getByTestId('tpl-import-file'), {
      target: { files: [new File(['schema: 2'], 'x.yaml')] },
    });
    const errs = await within(dlg).findAllByTestId('tpl-import-error');
    expect(errs.map((e) => e.textContent)).toEqual([
      'queries[0].statement: user SQL is turned off (setting infra_user_sql_allowed) — Allow user SQL in Settings › Features › Protections',
      'requires.feature: the requires.feature dashboards is not an infrastructure feature',
    ]);
    expect((within(dlg).getByTestId('tpl-import-save') as HTMLButtonElement).disabled).toBe(true);
    // IT-X4: the user-SQL refusal links to the switch
    expect(within(dlg).getByTestId('tpl-import-usersql-link').getAttribute('href')).toBe(
      '/settings?tab=features#infra-protections',
    );
    expect(
      calls.filter((c) => c.method === 'POST').map((c) => (c.body as { dry_run: boolean }).dry_run),
    ).toEqual([true]);
  });

  it('import: a 409 feature_disabled says "not in use yet" and how to start (en / he)', async () => {
    for (const lang of ['en', 'he'] as const) {
      await i18n.changeLanguage(lang);
      mockFetch(
        routes({
          areas: true,
          lang,
          more: (m, u) =>
            m === 'POST' && u === '/api/device-templates/import'
              ? {
                  status: 409,
                  body: { error: { code: 'feature_disabled', message: 'off', details: [] } },
                }
              : undefined,
        }),
      );
      const { unmount } = show();
      fireEvent.click(await screen.findByTestId('tpl-import-open'));
      const dlg = await screen.findByTestId('tpl-import');
      fireEvent.change(within(dlg).getByTestId('tpl-import-file'), {
        target: { files: [new File(['schema: 2'], 'x.yaml')] },
      });
      // [1.11 stage D] no area switch to point at: the meaning is "not in use yet"
      const want =
        lang === 'en'
          ? 'Infrastructure monitoring is not in use yet. To start, open a device and link a service template with “Apply template”'
          : 'ניטור התשתיות עדיין לא בשימוש. כדי להתחיל, פותחים התקן ומקשרים אליו תבנית שירות דרך „החלת תבנית”';
      expect(await within(dlg).findByText(new RegExp(`^${want}`))).toBeInTheDocument();
      expect(dlg).not.toHaveTextContent(lang === 'en' ? /Settings › Features/ : /הגדרות › תכונות/);
      unmount();
      vi.unstubAllGlobals();
    }
  });

  it('import: summary, an existing user template needs "Replace it", save sends digest + replace', async () => {
    const ok: TemplateImportPreview = {
      ok: true,
      summary: summary(),
      errors: [],
      digest: 'b'.repeat(64),
      exists: 'user',
    };
    const calls = mockFetch(
      routes({
        areas: true,
        more: (m, u, b) =>
          m === 'POST' && u === '/api/device-templates/import'
            ? (b as { dry_run: boolean }).dry_run
              ? { status: 200, body: ok }
              : { status: 201, body: { template: real.service, summary: ok.summary } }
            : undefined,
      }),
    );
    show();
    fireEvent.click(await screen.findByTestId('tpl-import-open'));
    const dlg = await screen.findByTestId('tpl-import');
    fireEvent.change(within(dlg).getByTestId('tpl-import-file'), {
      target: { files: [new File(['schema: 2\nid: qa'], 'qa.yaml')] },
    });
    await within(dlg).findByTestId('safety-summary');
    const save = within(dlg).getByTestId('tpl-import-save') as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.click(within(within(dlg).getByTestId('tpl-import-exists')).getByRole('checkbox'));
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await waitFor(() => expect(screen.queryByTestId('tpl-import')).toBeNull());
    const apply = calls.find(
      (c) => c.method === 'POST' && !(c.body as { dry_run: boolean }).dry_run,
    );
    expect(apply?.body).toEqual({
      file_name: 'qa.yaml',
      content: 'schema: 2\nid: qa',
      dry_run: false,
      digest: 'b'.repeat(64),
      replace: true,
    });
  });

  it('import: a changed file (409 import_digest_mismatch) asks to check again; Hebrew', async () => {
    await i18n.changeLanguage('he');
    const ok: TemplateImportPreview = {
      ok: true,
      summary: null,
      errors: [],
      digest: 'c'.repeat(64),
      exists: 'none',
    };
    mockFetch(
      routes({
        areas: true,
        lang: 'he',
        more: (m, u, b) =>
          m === 'POST' && u === '/api/device-templates/import'
            ? (b as { dry_run: boolean }).dry_run
              ? { status: 200, body: ok }
              : {
                  status: 409,
                  body: { error: { code: 'import_digest_mismatch', message: 'x', details: null } },
                }
            : undefined,
      }),
    );
    show();
    fireEvent.click(await screen.findByTestId('tpl-import-open'));
    const dlg = await screen.findByTestId('tpl-import');
    fireEvent.change(within(dlg).getByTestId('tpl-import-file'), {
      target: { files: [new File(['schema: 1'], 'a.yaml')] },
    });
    await within(dlg).findByText(
      'תבנית התקן (סכמה 1): אין לה סיכום בטיחות והיא נשמרת כתבנית משתמש.',
    );
    fireEvent.click(within(dlg).getByTestId('tpl-import-save'));
    await within(dlg).findByText('הקובץ השתנה אחרי הבדיקה — יש לבדוק שוב.');
    expect(within(dlg).getByRole('button', { name: 'בדיקה חוזרת' })).toBeTruthy();
  });
});
