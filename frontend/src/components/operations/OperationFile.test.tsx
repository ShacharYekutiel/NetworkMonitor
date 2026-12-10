// [ops] backlog-1.9.1 § 6: an export file's availability — "Available until <date time>" while it
// is ready, "File expired" / "File removed" (no download) once it is not — in the panel card, the
// history list and detail (OperationFileNote / OperationResultActions), in English and Hebrew.
import { afterAll, afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import type { OperationFile } from '../../api/operations';
import { formatDateTime } from '../../lib/format';
import { fileShownState, fileUntilText } from '../../lib/operations';
import { mkOp } from '../../test/opsFixtures';
import { mockFetch, Wrap } from '../../test/v13';
import { OperationCard } from './OperationCard';
import { OperationFileNote } from './OperationProgress';

const HOUR = 3_600_000;
const file = (extra: Partial<OperationFile>): OperationFile => ({
  name: 'audit.csv',
  media_type: 'text/csv',
  size: 2048,
  state: 'ready',
  expires_at: new Date(Date.now() + 23 * HOUR).toISOString(),
  ...extra,
});
const exportOp = (f: OperationFile) => mkOp(70, 'export.audit_csv', { file: f });

afterEach(() => vi.unstubAllGlobals());
afterAll(async () => {
  await i18n.changeLanguage('en');
});

const LANGS = [
  { lang: 'en', until: 'Available until', expired: 'File expired', removed: 'File removed' },
  { lang: 'he', until: 'זמין עד', expired: 'פג תוקף הקובץ', removed: 'הקובץ הוסר' },
] as const;

describe.each(LANGS)('[ops] export file availability ($lang)', (L) => {
  it('ready: the download and "Available until <date time>" in the panel card', async () => {
    await i18n.changeLanguage(L.lang);
    mockFetch(() => undefined);
    const f = file({});
    render(
      <Wrap>
        <OperationCard op={exportOp(f)} />
      </Wrap>,
    );
    expect(screen.getByTestId('op-download')).toHaveTextContent('audit.csv');
    const note = screen.getByTestId('op-file-until');
    expect(note).toHaveTextContent(L.until);
    expect(note).toHaveTextContent(formatDateTime(f.expires_at));
    expect(note.querySelector('time')?.getAttribute('dateTime')).toBe(f.expires_at);
  });

  it('expired: "File expired", no download', async () => {
    await i18n.changeLanguage(L.lang);
    mockFetch(() => undefined);
    render(
      <Wrap>
        <OperationCard op={exportOp(file({ state: 'expired', expires_at: null }))} />
      </Wrap>,
    );
    expect(screen.queryByTestId('op-download')).toBeNull();
    expect(screen.queryByTestId('op-file-until')).toBeNull();
    const s = screen.getByTestId('op-file-state');
    expect(s).toHaveTextContent(L.expired);
    expect(s.getAttribute('title')).toBeTruthy();
  });

  it('removed: "File removed", no download', async () => {
    await i18n.changeLanguage(L.lang);
    mockFetch(() => undefined);
    render(
      <Wrap>
        <OperationCard op={exportOp(file({ state: 'removed', expires_at: null }))} />
      </Wrap>,
    );
    expect(screen.queryByTestId('op-download')).toBeNull();
    expect(screen.getByTestId('op-file-state')).toHaveTextContent(L.removed);
  });

  it('a ready file whose time passed already shows as expired (its download answers 410)', async () => {
    await i18n.changeLanguage(L.lang);
    render(
      <Wrap>
        <OperationFileNote
          op={exportOp(file({ expires_at: new Date(Date.now() - 60_000).toISOString() }))}
        />
      </Wrap>,
    );
    expect(screen.getByTestId('op-file-state')).toHaveTextContent(L.expired);
  });

  it('the toast text: "Available until <date time>"', async () => {
    await i18n.changeLanguage(L.lang);
    const f = file({});
    const text = fileUntilText(i18n.t, f);
    expect(text).toContain(L.until);
    expect(text).toContain(formatDateTime(f.expires_at));
  });
});

describe('[ops] fileShownState', () => {
  it('ready / expired / removed / building', () => {
    const now = Date.parse('2026-12-08T10:00:00Z');
    expect(fileShownState(file({ expires_at: '2026-12-08T11:00:00Z' }), now)).toBe('ready');
    expect(fileShownState(file({ expires_at: '2026-12-08T09:00:00Z' }), now)).toBe('expired');
    expect(fileShownState(file({ expires_at: null }), now)).toBe('ready');
    expect(fileShownState(file({ state: 'removed' }), now)).toBe('removed');
    expect(fileShownState(file({ state: 'building', size: null }), now)).toBe('building');
  });
});
