// [infra-S5] owner item 40: the SQL rights check's skip rule `infra_sql_privilege_skip_dbs` in the
// SQL Server settings (data-model § [infra-S5] Settings keys): a text field with its reason and an
// example, the length said (≤ 200), sent through PUT /api/settings, the server's 422 at the field;
// shown only while `infra_applications` is ON and the server has the key; he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes, stubViewport } from '../../../test/dash';
import { InfraFeatureSection } from './InfraFeatureSection';
import { settingError } from './SqlSettings';

const KEY = 'infra_sql_privilege_skip_dbs';
type Put = { status: number; body?: unknown };
function setup(lang: 'en' | 'he' = 'en', put?: Put) {
  return mockFetch(
    dashRoutes({ lang }, (m, url, body) =>
      m === 'PUT' && url === '/api/settings' ? (put ?? { status: 200, body: body as object }) : undefined,
    ),
  );
}
const show = (s: object) =>
  render(
    <DashWrap>
      <InfraFeatureSection settings={s as Settings} />
    </DashWrap>,
  );
const row = () => document.querySelector(`[data-limit="${KEY}"]`) as HTMLElement | null;
const ON = { feature_infra_applications_enabled: true, [KEY]: '', infra_collect_concurrency: 16, infra_write_batch_max: 100 };
const puts = <C extends { method: string }>(calls: C[]) => calls.filter((c) => c.method === 'PUT');

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S5] owner item 40: the skip rule setting', () => {
  it('OFF, or an older server without the key: no row', () => {
    setup();
    const { unmount } = show({ feature_infra_servers_enabled: true, [KEY]: '' });
    expect(row()).toBeNull();
    unmount();
    show({ feature_infra_applications_enabled: true });
    expect(row()).toBeNull();
  });

  it('ON: the field with its reason, the example, "empty = every database"; the rule is sent', async () => {
    const calls = setup();
    show(ON);
    const r = row()!;
    expect(r).toHaveTextContent('Databases the SQL rights check skips');
    expect(r).toHaveTextContent('Owner item 40');
    expect(r).toHaveTextContent("e.g. SharePoint's. Excess rights inside them are then not found. Empty = check every database.");
    const f = within(r).getByTestId('sql-priv-skip') as HTMLInputElement;
    expect(f.placeholder).toBe('^(SharePoint_|WSS_Content|SP_Content)');
    expect(f).toHaveAttribute('dir', 'ltr');
    expect(within(r).getByTestId('sql-priv-skip-len')).toHaveTextContent('0 of at most 200 characters · empty: every database is checked');
    expect(screen.getByTestId('sql-settings-save')).toBeDisabled();
    fireEvent.change(f, { target: { value: ' ^(SharePoint_|WSS_Content) ' } });
    expect(within(r).getByTestId('sql-priv-skip-len')).toHaveTextContent('matched anywhere in the database name');
    fireEvent.click(screen.getByTestId('sql-settings-save'));
    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ [KEY]: '^(SharePoint_|WSS_Content)' });
  });

  it("more than 200 characters blocks saving", () => {
    setup();
    show(ON);
    fireEvent.change(screen.getByTestId('sql-priv-skip'), { target: { value: 'a'.repeat(201) } });
    expect(screen.getByTestId('sql-priv-skip-len')).toHaveClass('text-status-down');
    expect(screen.getByTestId('sql-settings-save')).toBeDisabled();
  });

  it("the server's 422 (lookaround) is shown at the field, not as a separate box", async () => {
    const msg = 'lookaround is not supported (RE2)';
    setup('en', {
      status: 422,
      body: { error: { code: 'validation_error', message: 'invalid', details: [{ loc: ['body', KEY], msg }] } },
    });
    show(ON);
    fireEvent.change(screen.getByTestId('sql-priv-skip'), { target: { value: '^(?!master)' } });
    fireEvent.click(screen.getByTestId('sql-settings-save'));
    expect(await within(row()!).findByTestId('sql-priv-skip-error')).toHaveTextContent(msg);
    expect(screen.getByTestId('sql-priv-skip')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.queryAllByText(msg)).toHaveLength(1);
  });

  it('settingError: only the key\'s own detail', () => {
    expect(settingError(null, KEY)).toBeNull();
  });

  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    setup('he');
    show(ON);
    expect(row()).toHaveTextContent('פריט בעלים 40');
    expect(row()).toHaveTextContent('ריק: כל מסדי הנתונים נבדקים');
  });
});
