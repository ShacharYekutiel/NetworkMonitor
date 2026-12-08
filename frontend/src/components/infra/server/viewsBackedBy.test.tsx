// [infra] Owner test round: a view row whose `backed_by` backing matched more than one object
// (`backed_by_ambiguous`, api.md S2-15; e.g. a datastore whose NFS export matches several ONTAP
// volumes) says so next to its first `backed_by.*` cell, in en and he, in the table and on phone
// cards; a row without the flag, or a view without `backed_by`, shows nothing.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { ViewPage } from '../../../api/infra';
import { mockFetch } from '../../../test/v13';
import { DashWrap } from '../../../test/dash';
import { backedByColumn, ViewPageRows } from './ViewsTab';

function page(ambiguous: boolean | undefined): ViewPage {
  return {
    binding_id: 1,
    template: 'vmware_vcenter',
    view: 'datastores_nfs',
    title: { en: 'Datastores on ONTAP volumes', he: 'אחסונים על כרכי ONTAP' },
    columns: [
      { field: 'label', title: { en: 'Datastore', he: 'אחסון' }, address: false },
      { field: 'backed_by.label', title: { en: 'Volume', he: 'כרך' }, address: false },
      { field: 'backed_by.device', title: { en: 'Cluster', he: 'אשכול' }, address: false },
    ],
    rows: [
      {
        instance_id: 1,
        device_id: 7,
        cells: { label: 'ds-nfs1', 'backed_by.label': 'vol_a', 'backed_by.device': 'ontap1' },
        status: null,
        since: null,
        ...(ambiguous === undefined ? {} : { backed_by_ambiguous: ambiguous }),
      },
    ],
    total: 1,
    capped: false,
    next_cursor: null,
    prev_cursor: null,
  };
}

beforeEach(async () => {
  mockFetch(() => ({
    status: 404,
    body: { error: { code: 'not_found', message: 'nf', details: null } },
  }));
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('backed_by_ambiguous', () => {
  it('the first backed_by column carries the note (en, table)', () => {
    expect(backedByColumn(page(true))).toBe('backed_by.label');
    render(
      <DashWrap>
        <ViewPageRows p={page(true)} phone={false} />
      </DashWrap>,
    );
    const cells = within(screen.getByTestId('view-row')).getAllByRole('cell');
    expect(within(cells[2]).getByTestId('view-backed-ambiguous')).toHaveTextContent(
      'matches more than one object; the first one is shown',
    );
    expect(cells[2]).toHaveTextContent('vol_a');
    expect(screen.getAllByTestId('view-backed-ambiguous')).toHaveLength(1);
  });

  it('he, phone card: the note in Hebrew', async () => {
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <ViewPageRows p={page(true)} phone />
      </DashWrap>,
    );
    const note = screen.getByTestId('view-backed-ambiguous');
    expect(note).toHaveTextContent('תואם ליותר מאובייקט אחד; מוצג הראשון');
    expect(note.textContent ?? '').not.toMatch(/[A-Za-z]/);
  });

  it('no note when the flag is false or absent (older server), or the view has no backed_by', () => {
    for (const p of [page(false), page(undefined)]) {
      const { unmount } = render(
        <DashWrap>
          <ViewPageRows p={p} phone={false} />
        </DashWrap>,
      );
      expect(screen.queryByTestId('view-backed-ambiguous')).toBeNull();
      unmount();
    }
    const plain = { ...page(true), columns: page(true).columns.slice(0, 1) };
    expect(backedByColumn(plain)).toBeNull();
    render(
      <DashWrap>
        <ViewPageRows p={plain} phone={false} />
      </DashWrap>,
    );
    expect(screen.queryByTestId('view-backed-ambiguous')).toBeNull();
  });
});
