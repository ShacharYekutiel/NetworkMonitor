// [1.8.0] Assistant tables as files: the download control (Excel / CSV choice), the slots the
// Markdown renderer adds (data link vs. "as shown"), and the export_table download card.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { AssistantMessage } from '../../api/types';
import { renderAnswer } from '../../lib/markdown';
import {
  copyableMarkdown,
  dispositionFilename,
  shownTableHref,
  tableExportHref,
} from '../../lib/assistant';
import { authRoutes, Wrap } from '../../test/v13';
import { AnswerBlock } from './AnswerView';
import { TableDownload } from './TableDownload';

type Call = { url: string };
let calls: Call[] = [];
let opsCalls: { url: string; body: unknown }[] = [];
let saved: string[] = [];

function stubFetch(status = 200, headers: Record<string, string> = {}) {
  calls = [];
  opsCalls = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const auth = authRoutes('GET', url);
      if (auth) return new Response(JSON.stringify(auth.body), { status: auth.status });
      // [ops] the estimate and the background start (My operations)
      if (url.startsWith('/api/operations')) {
        const body = init?.body ? JSON.parse(String(init.body)) : undefined;
        opsCalls.push({ url, body });
        const json =
          url === '/api/operations/estimate'
            ? { rows: 12, direct_max: 5000, direct: true }
            : {
                operation: { id: 31, file: { name: 'table.xlsx' }, target: null },
                replayed: false,
              };
        return new Response(JSON.stringify(json), {
          status: url === '/api/operations' ? 202 : 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      calls.push({ url });
      if (url.startsWith('/api/assistant/') && status === 200)
        // a string body, not `new Blob([...])`: under jsdom `Blob` is jsdom's class while `Response`
        // is Node's (undici). Node 22's undici takes the foreign Blob for a real one and calls its
        // missing .stream() (TypeError -> the component's error toast, nothing saved); newer Node
        // versions stringify it. A string reads the same on every Node version.
        return new Response('x', {
          status: 200,
          headers: {
            'Content-Disposition': `attachment; filename="netmon-list_problems-20261130-1400.${url.includes('csv') ? 'csv' : 'xlsx'}"`,
            ...headers,
          },
        });
      return new Response(
        JSON.stringify({
          error: { code: 'feature_disabled', message: 'off', details: null },
        }),
        { status: status === 200 ? 404 : status, headers: { 'Content-Type': 'application/json' } },
      );
    }),
  );
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
  saved = [];
  try {
    window.localStorage.clear();
  } catch {
    /* ignore */
  }
  vi.stubGlobal(
    'URL',
    Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => undefined }),
  );
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    saved.push(this.download);
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('[1.8.0] export URLs and Markdown slots', () => {
  it('builds the file URLs and reads the file name', () => {
    expect(tableExportHref('table/12/3', 'xlsx')).toBe('/api/assistant/tables/12/3?format=xlsx');
    expect(tableExportHref('device/1', 'csv')).toBeNull();
    expect(shownTableHref(40, 1, 'csv')).toBe('/api/assistant/messages/40/tables/1?format=csv');
    expect(dispositionFilename('attachment; filename="a b.xlsx"', 'x')).toBe('a b.xlsx');
    expect(dispositionFilename(null, 'x.csv')).toBe('x.csv');
    // Copy: a table link is not an app URL, only its label stays
    expect(copyableMarkdown('[Download](nm:table/1/2)', 'https://nm')).toBe('Download');
  });

  it('a data link becomes a slot; a table without one gets an "as shown" slot', () => {
    const md =
      '| A | B |\n|---|---|\n| 1 | 2 |\n\n[Download](nm:table/12/3)\n\nText\n\n| K | N |\n|---|---|\n| x | 3 |\n';
    const html = renderAnswer(md, { exportMessageId: 12 });
    const box = document.createElement('div');
    box.innerHTML = html;
    const slots = Array.from(box.querySelectorAll<HTMLElement>('[data-nm-export]'));
    expect(slots.map((s) => s.dataset.nmExport)).toEqual(['data', 'shown']);
    expect(slots[0].dataset.ref).toBe('table/12/3');
    expect(slots[1].dataset.index).toBe('1'); // the second table of the answer
    expect(box.textContent).not.toContain('Download'); // the label is replaced by the control
    // a link between two tables belongs to the table above it only
    const adj = document.createElement('div');
    adj.innerHTML = renderAnswer(
      '| A |\n|---|\n| 1 |\n\n[Download](nm:table/12/3)\n\n| K |\n|---|\n| x |\n',
      { exportMessageId: 12 },
    );
    expect(
      Array.from(adj.querySelectorAll<HTMLElement>('[data-nm-export]')).map(
        (x) => x.dataset.nmExport,
      ),
    ).toEqual(['data', 'shown']);
    // streaming: no "as shown" slots yet, and a table ref no tool issued is plain text
    const live = renderAnswer(md, { allowedRefs: new Set(['device/1']) });
    expect(live).not.toContain('data-nm-export');
    expect(live).toContain('Download');
  });
});

describe('[1.8.0] TableDownload', () => {
  it('offers Excel and CSV; the choice changes the file and is remembered', async () => {
    stubFetch();
    render(
      <Wrap>
        <TableDownload source={{ kind: 'data', ref: 'table/12/3' }} />
      </Wrap>,
    );
    const group = screen.getByRole('group', { name: 'Download table' });
    expect(within(group).getByText('Full data from the system')).toBeTruthy();
    const xlsx = within(group).getByRole('radio', { name: 'Excel (.xlsx)' });
    const csv = within(group).getByRole('radio', { name: 'CSV' });
    expect(xlsx.getAttribute('aria-checked')).toBe('true');
    const link = screen.getByTestId('table-download-link');
    expect(link.getAttribute('href')).toBe('/api/assistant/tables/12/3?format=xlsx');
    fireEvent.click(link);
    await waitFor(() => expect(saved).toEqual(['netmon-list_problems-20261130-1400.xlsx']));
    expect(calls.map((c) => c.url)).toEqual(['/api/assistant/tables/12/3?format=xlsx']);
    fireEvent.click(csv);
    expect(csv.getAttribute('aria-checked')).toBe('true');
    expect(link.getAttribute('href')).toBe('/api/assistant/tables/12/3?format=csv');
    fireEvent.click(link);
    await waitFor(() => expect(saved).toHaveLength(2));
    expect(saved[1]).toMatch(/\.csv$/);
    expect(window.localStorage.getItem('nm.assistant.exportFormat')).toBe('csv');
  });

  it('shows the server error instead of saving a file', async () => {
    stubFetch(409);
    render(
      <Wrap>
        <TableDownload source={{ kind: 'shown', messageId: 5, index: 0 }} />
      </Wrap>,
    );
    expect(screen.getByText('As shown in the chat')).toBeTruthy();
    fireEvent.click(screen.getByTestId('table-download-link'));
    expect(await screen.findByText('The data behind this table is turned off.')).toBeTruthy();
    expect(saved).toEqual([]);
    expect(calls[0].url).toBe('/api/assistant/messages/5/tables/0?format=xlsx');
  });

  it('[ops] "Prepare in the background" starts export.assistant_table and is remembered', async () => {
    stubFetch();
    render(
      <Wrap>
        <TableDownload source={{ kind: 'data', ref: 'table/12/3' }} />
      </Wrap>,
    );
    fireEvent.click(screen.getByRole('radio', { name: 'CSV' }));
    fireEvent.click(screen.getByTestId('table-export-menu'));
    fireEvent.click(screen.getByRole('menuitemradio', { name: /Prepare in the background/ }));
    await waitFor(() => expect(opsCalls.some((c) => c.url === '/api/operations')).toBe(true));
    const start = opsCalls.find((c) => c.url === '/api/operations')!;
    expect(start.body).toMatchObject({
      kind: 'export.assistant_table',
      params: { source: 'data', message_id: 12, seq: 3, format: 'csv' },
    });
    expect(typeof (start.body as { request_id: string }).request_id).toBe('string');
    // a data table's size is unknown before it runs: no estimate asked
    expect(opsCalls.some((c) => c.url === '/api/operations/estimate')).toBe(false);
    expect(await screen.findByText(/Preparing table.xlsx/)).toBeTruthy();
    // the main part now prepares in the background (the choice is kept)
    expect(screen.getByTestId('table-export').getAttribute('data-mode')).toBe('background');
    expect(calls).toEqual([]);
  });

  it('is labelled in Hebrew', async () => {
    await i18n.changeLanguage('he');
    render(
      <Wrap>
        <TableDownload source={{ kind: 'data', ref: 'table/1/1' }} />
      </Wrap>,
    );
    expect(screen.getByRole('group', { name: 'הורדת הטבלה' })).toBeTruthy();
    expect(screen.getByText('הנתונים המלאים מהמערכת')).toBeTruthy();
    expect(screen.getByTestId('table-download-link').textContent).toBe('הורדה');
  });
});

const msg: AssistantMessage = {
  id: 77,
  conversation_id: 9,
  seq: 2,
  role: 'assistant',
  purpose: 'ask',
  content:
    '| Device | Status |\n|---|---|\n| [core-sw](nm:device/1) | down |\n\n[Download](nm:table/77/1)\n\nSummary:\n\n| Kind | Count |\n|---|---|\n| down | 1 |',
  notes: [],
  steps: [
    {
      call_id: 't1',
      round: 1,
      tool: 'list_problems',
      label_key: 'assistant.tool.list_problems',
      args: { limit: 1 },
      state: 'done',
      ok: true,
      rows: 1,
      truncated: true,
      ms: 20,
      error: null,
    },
    {
      call_id: 't2',
      round: 2,
      tool: 'export_table',
      label_key: 'assistant.tool.export_table',
      args: { table_ref: 'table/77/1', format: 'csv' },
      state: 'done',
      ok: true,
      rows: 1,
      truncated: false,
      ms: 3,
      error: null,
    },
  ],
  sources: [{ ref: 'device/1', label: 'core-sw', url: null }],
  status: 'complete',
  error: null,
  notices: [],
  model_id: 'us.anthropic.claude-x',
  model_calls: 3,
  tool_calls: 2,
  usage: { input_tokens: 1, output_tokens: 1, cache_read_tokens: 0, cache_write_tokens: 0 },
  cost_estimate: null,
  currency: null,
  duration_ms: 100,
  feedback: null,
  feedback_comment: null,
  created_at: '2026-11-30T10:00:00Z',
  finished_at: '2026-11-30T10:00:01Z',
};

describe('[1.8.0] answer with tables', () => {
  it('every table has a download: data link, as shown, and the export_table card', async () => {
    stubFetch();
    render(
      <Wrap auth>
        <AnswerBlock message={msg} />
      </Wrap>,
    );
    const answer = screen.getByTestId('answer');
    await waitFor(() => expect(within(answer).getAllByTestId('table-download')).toHaveLength(3));
    const kinds = within(answer)
      .getAllByTestId('table-download')
      .map((el) => el.getAttribute('data-kind'));
    expect(kinds.sort()).toEqual(['data', 'data', 'shown']);
    const card = within(screen.getByTestId('export-cards')).getByTestId('table-download');
    expect(within(card).getByText('Your file is ready')).toBeTruthy();
    // the format the user asked the assistant for is preselected, and can be changed
    expect(within(card).getByRole('radio', { name: 'CSV' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    expect(within(card).getByTestId('table-download-link').getAttribute('href')).toBe(
      '/api/assistant/tables/77/1?format=csv',
    );
    const shown = within(answer)
      .getAllByTestId('table-download')
      .find((el) => el.getAttribute('data-kind') === 'shown')!;
    expect(within(shown).getByTestId('table-download-link').getAttribute('href')).toBe(
      '/api/assistant/messages/77/tables/1?format=xlsx',
    );
    // no source chip for the table ref
    expect(within(screen.getByTestId('answer-sources')).queryByText(/table/)).toBeNull();
    expect(screen.getByText('Preparing the file…')).toBeTruthy();
  });
});
