// The "enable the built-in rules?" dialog is mounted before the rules are known (rules = []), and
// receives them later. All of them must then be preselected; the operator's own changes stay.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import type { EventRule } from '../../api/types';
import { stubFetch, swappable } from '../../test/mutationRace';
import { Wrap } from '../../test/v13';
import { BuiltinRulesDialog } from './FeatureToggle';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const rule = (id: number, name: string) =>
  ({ id, name, builtin: name, enabled: false, action: 'warning' }) as unknown as EventRule;
const RULES = [rule(1, 'Link down'), rule(2, 'Auth failure'), rule(3, 'Fan failure')];

function setup() {
  const calls = stubFetch((method, url, body) =>
    method === 'PATCH' && url.startsWith('/api/event-rules/')
      ? { status: 200, body: { ...(body as object) } }
      : undefined,
  );
  const { Host, swap } = swappable<EventRule[]>([]);
  render(
    <Wrap>
      <Host render={(rules) => <BuiltinRulesDialog rules={rules} onClose={() => swap([])} />} />
    </Wrap>,
  );
  return { calls, swap };
}
const box = (name: string) => screen.getByRole('checkbox', { name }) as HTMLInputElement;
const enable = () => screen.getByRole('button', { name: i18n.t('features.builtinEnable') });

describe('built-in rules dialog', () => {
  it('preselects every rule once the rules arrive', async () => {
    const { calls, swap } = setup();
    act(() => swap(RULES));
    expect(RULES.map((r) => box(r.name).checked)).toEqual([true, true, true]);
    fireEvent.click(enable());
    await waitFor(() => expect(calls.filter((c) => c.method === 'PATCH').length).toBe(3));
    expect(calls.map((c) => c.url)).toEqual([
      '/api/event-rules/1',
      '/api/event-rules/2',
      '/api/event-rules/3',
    ]);
  });

  it("keeps the operator's choice afterwards", async () => {
    const { calls, swap } = setup();
    act(() => swap(RULES));
    fireEvent.click(box('Auth failure'));
    expect(box('Auth failure').checked).toBe(false);
    // the same rules again (a new array, e.g. the parent re-renders) do not tick it again
    act(() => swap([...RULES]));
    expect(box('Auth failure').checked).toBe(false);
    fireEvent.click(enable());
    await waitFor(() => expect(calls.filter((c) => c.method === 'PATCH').length).toBe(2));
    expect(calls.map((c) => c.url)).toEqual(['/api/event-rules/1', '/api/event-rules/3']);
  });

  it('a new set of rules (the dialog shown again) starts preselected again', () => {
    const { swap } = setup();
    act(() => swap(RULES));
    fireEvent.click(box('Link down'));
    act(() => swap([]));
    act(() => swap([rule(1, 'Link down'), rule(2, 'Auth failure')]));
    expect([box('Link down').checked, box('Auth failure').checked]).toEqual([true, true]);
  });
});
