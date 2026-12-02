// [dash-D1] D1-F9: earlier versions and restore.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import { DashWrap, dashRoutes, mockFetchHeaders } from '../../test/dash';
import { mkDashboard, mkDefinition } from '../../test/dashFixtures';
import { Revisions } from './Revisions';

const D = mkDashboard(5, mkDefinition([]), { revision: 3 });
const REVS = {
  items: [
    {
      revision: 3,
      name: 'Core',
      saved_by_name: 'dana',
      saved_at: '2026-11-30T10:00:00Z',
      widget_count: 4,
    },
    {
      revision: 2,
      name: 'Core v2',
      saved_by_name: 'admin',
      saved_at: '2026-11-29T10:00:00Z',
      widget_count: 3,
    },
  ],
};

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[dash-D1] revisions', () => {
  it('lists newest first; restore asks, then POSTs with If-Match of the current revision', async () => {
    const calls = mockFetchHeaders(
      dashRoutes({}, (m, url) => {
        if (url === '/api/dashboards/5/revisions') return { status: 200, body: REVS };
        if (m === 'POST' && url === '/api/dashboards/5/revisions/2/restore')
          return { status: 200, body: { ...D, revision: 4, name: 'Core v2' } };
        return undefined;
      }),
    );
    const onClose = vi.fn();
    render(
      <DashWrap>
        <Revisions d={D} onClose={onClose} />
      </DashWrap>,
    );
    const rows = await screen.findAllByTestId('revision');
    expect(rows[0]).toHaveTextContent('Current');
    expect(rows[1]).toHaveTextContent('admin');
    expect(rows[1]).toHaveTextContent('widgets: 3');
    fireEvent.click(within(rows[1]).getByTestId('revision-restore'));
    const dlg = await screen.findByRole('dialog', { name: 'Restore this version?' });
    fireEvent.click(within(dlg).getByRole('button', { name: 'Restore' }));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    const post = calls.find((c) => c.url.endsWith('/restore'))!;
    expect(post.headers['If-Match']).toBe('"3"');
    expect(screen.getByText('The version was restored.')).toBeInTheDocument();
  });

  it('a stale restore (409) says someone else changed it', async () => {
    mockFetchHeaders(
      dashRoutes({}, (m, url) => {
        if (url === '/api/dashboards/5/revisions') return { status: 200, body: REVS };
        if (m === 'POST')
          return {
            status: 409,
            body: { error: { code: 'dashboard_changed', message: 'x', details: [] } },
          };
        return undefined;
      }),
    );
    render(
      <DashWrap>
        <Revisions d={D} onClose={vi.fn()} />
      </DashWrap>,
    );
    fireEvent.click(
      within((await screen.findAllByTestId('revision'))[1]).getByTestId('revision-restore'),
    );
    fireEvent.click(
      within(await screen.findByRole('dialog', { name: 'Restore this version?' })).getByRole(
        'button',
        { name: 'Restore' },
      ),
    );
    expect(
      await screen.findByText('Someone else changed this dashboard. Reload it and try again.'),
    ).toBeInTheDocument();
  });

  it('only one revision: nothing to restore', async () => {
    mockFetchHeaders(
      dashRoutes({}, (_m, url) =>
        url.endsWith('/revisions') ? { status: 200, body: { items: [REVS.items[0]] } } : undefined,
      ),
    );
    render(
      <DashWrap>
        <Revisions d={D} onClose={vi.fn()} />
      </DashWrap>,
    );
    expect(await screen.findByText('No earlier versions yet.')).toBeInTheDocument();
  });
});
