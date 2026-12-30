// [1.11] "Remembered for a port not seen since …": settings kept for ports absent from the latest
// inventory run, shown above the port list (he + en, port names isolated for RTL).
import { afterEach, describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import type { DevicePorts } from '../../api/types';
import { Wrap } from '../../test/v13';
import { Remembered } from './PortsTab';

afterEach(async () => {
  await i18n.changeLanguage('en');
});

const base = {
  ports: [{ if_index: 3, name: '1/2/1' }],
} as unknown as DevicePorts;

const data = {
  ...base,
  remembered: [
    {
      name: '2/1/1',
      if_index: null,
      last_seen: '2026-12-30T10:00:00Z',
      connected_kind: 'camera',
      important: null,
      links: 0,
      conditions: 0,
    },
    {
      name: '2/2/1',
      if_index: 6,
      last_seen: '2026-12-30T10:00:00Z',
      connected_kind: 'ap',
      important: true,
      links: 1,
      conditions: 2,
    },
    {
      name: '2/1/2',
      if_index: 3,
      last_seen: null,
      connected_kind: null,
      important: false,
      links: 0,
      conditions: 0,
    },
  ],
} as unknown as DevicePorts;

const iso = (s: string) => s.replace(/[\u2068\u2069]/g, '');

describe('ports: settings remembered for absent ports', () => {
  it('nothing remembered: no notice (today)', () => {
    render(
      <Wrap>
        <Remembered data={base} />
      </Wrap>,
    );
    expect(screen.queryByTestId('ports-remembered')).toBeNull();
  });

  it('lists each port, since when, what is kept and where', () => {
    render(
      <Wrap>
        <Remembered data={data} />
      </Wrap>,
    );
    const items = screen
      .getAllByTestId('ports-remembered-item')
      .map((li) => iso(li.textContent ?? ''));
    expect(items[0]).toMatch(
      /^2\/1\/1: not seen since .+ · connected equipment: camera · applied to no port until it is back$/,
    );
    expect(items[1]).toContain('2/2/1: not seen since');
    expect(items[1]).toContain(
      'connected equipment: Wi-Fi access point · important · 1 topology link · 2 active port conditions · kept at ifIndex 6',
    );
    expect(items[2]).toBe(
      '2/1/2: not seen in the latest inventory run · never important · kept at ifIndex 3, which 1/2/1 has now (it applies there until 2/1/2 is back)',
    );
    expect(screen.getByTestId('ports-remembered').textContent).toContain(
      'they follow it by its name',
    );
  });

  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    render(
      <Wrap>
        <Remembered data={data} />
      </Wrap>,
    );
    const items = screen.getAllByTestId('ports-remembered-item').map((li) => li.textContent ?? '');
    expect(items[0]).toContain('\u20682/1/1\u2069: לא נראה מאז');
    expect(items[0]).toContain('לא חל על אף פורט עד שהוא חוזר');
    expect(screen.getByTestId('ports-remembered').textContent).toContain('נשמר עבור פורטים');
  });
});
