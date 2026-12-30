// [1.10.0 search, on-prem] Settings → Flows: the switch "Search for on-prem flows" (OFF by
// default) with its (i) help and reason; the flow search limits card appears while it is ON.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import type { Settings } from '../../api/types';
import { mockFetch, Wrap } from '../../test/v13';
import { HelpOn } from '../../test/help';
import { FlowSettingsTab } from './Phase3Settings';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const mount = (on: boolean) =>
  render(
    <Wrap>
      <HelpOn>
        <FlowSettingsTab
          settings={
            {
              feature_flows_enabled: true,
              flow_top_conversations: 500,
              flow_raw_retention_hours: 24,
              flows_device_search_enabled: on,
              cloud_traffic_search_timeout_ms: 15000,
            } as unknown as Settings
          }
        />
      </HelpOn>
    </Wrap>,
  );

describe('[1.10.0 search, on-prem] Settings → Flows', () => {
  it('OFF: the switch with its help and reason; no search limits card', () => {
    mockFetch(() => undefined);
    mount(false);
    const box = screen.getByRole('checkbox', { name: 'Search for on-prem flows' });
    expect((box as HTMLInputElement).checked).toBe(false);
    expect(screen.getByRole('button', { name: /^Help: Search for on-prem flows/ })).toBeTruthy();
    expect(screen.getByTestId('hint-flows_device_search_enabled').textContent).toContain(
      'Off by default',
    );
    expect(screen.queryByTestId('flow-search-limits')).toBeNull();
  });

  it('ON: the search limits card (search group only, no AWS-only parts)', () => {
    mockFetch(() => undefined);
    mount(true);
    const card = screen.getByTestId('flow-search-limits');
    expect(card.querySelector('[data-limit-group="search"]')).toBeTruthy();
    expect(card.querySelector('[data-limit-group="ingest"]')).toBeNull();
    expect(card.querySelector('[data-testid="cidr-blocks"]')).toBeNull();
    expect(
      (screen.getByTestId('limit-cloud_traffic_search_timeout_ms') as HTMLInputElement).value,
    ).toBe('15000');
  });
});

describe('[1.11 stage I, H11] Settings → Flows → raw flow records', () => {
  it('OFF by default; every field has its (i) help; the hint says what OFF keeps', () => {
    mockFetch(() => undefined);
    render(
      <Wrap>
        <HelpOn>
          <FlowSettingsTab
            settings={
              {
                feature_flows_enabled: true,
                flow_records_enabled: false,
                flow_records_retention_hours: 24,
                flow_records_max_per_day: 10_000_000,
              } as unknown as Settings
            }
          />
        </HelpOn>
      </Wrap>,
    );
    const box = screen.getByRole('checkbox', { name: 'Keep raw flow records for the search' });
    expect((box as HTMLInputElement).checked).toBe(false);
    for (const name of [
      'Keep raw flow records for the search',
      'Raw flow records kept \\(hours\\)',
      'Raw flow records stored per day at most',
    ])
      expect(screen.getAllByRole('button', { name: new RegExp(`^Help: ${name}`) }).length).toBe(1);
    expect(screen.getByTestId('hint-flow_records_enabled').textContent).toContain('Off by default');
    expect(screen.getByDisplayValue('10000000')).toBeTruthy();
  });
});
