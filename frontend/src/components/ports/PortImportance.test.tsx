// [1.7.0] Port importance in the ports list: an "Important" column (shown by default, hideable),
// the reasons in the tooltip, and an "Important" filter chip.
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import i18n from '../../i18n';
import { mkPort } from '../../lib/portFixtures';
import { DEFAULT_COLUMNS, PORT_COLUMNS, resolveColumns } from '../../lib/ports';
import { Wrap } from '../../test/v13';
import { PortList } from './PortList';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
beforeEach(() => localStorage.clear());
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const ports = [
  mkPort(1, 'GE1/0/1', { important: true, important_reasons: ['uplink', 'trunk'] }),
  mkPort(2, 'GE1/0/2', { important: false, important_reasons: [] }),
  mkPort(3, 'GE1/0/3', { important: true, important_reasons: ['marked'] }),
];
const row = (name: string) => screen.getByText(name).closest('tr') as HTMLElement;

function mount() {
  render(
    <Wrap>
      <PortList ports={ports} selected={null} onSelect={() => undefined} />
    </Wrap>,
  );
}

describe('[1.7.0] ports list: importance', () => {
  it('the Important column is a default column, with the reasons in the tooltip', () => {
    expect(DEFAULT_COLUMNS).toContain('important');
    mount();
    expect(screen.getAllByRole('columnheader').map((h) => h.textContent)).toContain('Important');
    const badge = within(row('GE1/0/1')).getByTestId('port-important');
    expect(badge).toHaveTextContent('Important');
    expect(badge).toHaveAttribute('title', 'Important because: Uplink, Trunk');
    expect(within(row('GE1/0/2')).queryByTestId('port-important')).toBeNull();
    expect(within(row('GE1/0/3')).getByTestId('port-important')).toHaveAttribute(
      'title',
      'Important because: Marked',
    );
  });

  it('the Important chip filters the list', () => {
    mount();
    const chips = screen.getByTestId('port-state-filter');
    const chip = within(chips).getByRole('button', { name: /Important/ });
    expect(chip).toHaveTextContent('2');
    fireEvent.click(chip);
    expect(screen.getByText('GE1/0/1')).toBeInTheDocument();
    expect(screen.getByText('GE1/0/3')).toBeInTheDocument();
    expect(screen.queryByText('GE1/0/2')).toBeNull();
  });

  it('the column chooser hides it', () => {
    mount();
    fireEvent.click(screen.getByRole('button', { name: 'Columns' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Important' }));
    expect(screen.getAllByRole('columnheader').map((h) => h.textContent)).not.toContain(
      'Important',
    );
  });

  it('a choice saved before 1.7.0 gets the new column once', () => {
    // saved by 1.6.0: every column of that release was known, the new one was not
    const known = PORT_COLUMNS.filter((c) => c !== 'important');
    expect(resolveColumns({ shown: ['status', 'vlan'], known })).toEqual([
      'status',
      'important',
      'vlan',
    ]);
    // saved by 1.7.0 with the column hidden: it stays hidden
    expect(resolveColumns({ shown: ['status', 'vlan'], known: [...PORT_COLUMNS] })).toEqual([
      'status',
      'vlan',
    ]);
  });

  it('Hebrew labels', async () => {
    await i18n.changeLanguage('he');
    mount();
    expect(within(row('GE1/0/1')).getByTestId('port-important')).toHaveTextContent('חשוב');
  });
});
