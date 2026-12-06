// The "enable the built-in rules?" dialog is mounted before the rules are known (rules = []), and
// receives them later. All of them must then be preselected; the operator's own changes stay.
// [1.9.0 integration] the dialog enables them with one [ops] event_rules.enable_many operation.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import type { EventRule } from '../../api/types';
import { stubFetch, swappable } from '../../test/mutationRace';
import { Wrap } from '../../test/v13';
import { mkOp, opsRoutes } from '../../test/opsFixtures';
import { BuiltinRulesDialog } from './FeatureToggle';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const rule = (id: number, name: string) =>
  ({ id, name, builtin: name, enabled: false, action: 'warning' }) as unknown as EventRule;
const RULES = [rule(1, 'Link down'), rule(2, 'Auth failure'), rule(3, 'Fan failure')];

function setup() {
  const routes = opsRoutes(mkOp(51, 'event_rules.enable_many', { counters: { enabled: 3 } }));
  const calls = stubFetch((method, url) => routes(method, url));
  const { Host, swap } = swappable<EventRule[]>([]);
  render(
    <Wrap>
      <Host render={(rules) => <BuiltinRulesDialog rules={rules} onClose={() => swap([])} />} />
    </Wrap>,
  );
  return { calls, swap };
}
const started = (calls: { method: string; url: string; body: unknown }[]) =>
  calls.filter((c) => c.method === 'POST' && c.url === '/api/operations');
const box = (name: string) => screen.getByRole('checkbox', { name }) as HTMLInputElement;
const enable = () => screen.getByRole('button', { name: i18n.t('features.builtinEnable') });

describe('built-in rules dialog', () => {
  it('preselects every rule once the rules arrive', async () => {
    const { calls, swap } = setup();
    act(() => swap(RULES));
    expect(RULES.map((r) => box(r.name).checked)).toEqual([true, true, true]);
    fireEvent.click(enable());
    await waitFor(() => expect(started(calls).length).toBe(1));
    expect(started(calls)[0].body).toMatchObject({
      kind: 'event_rules.enable_many',
      params: { rule_ids: [1, 2, 3], enabled: true },
    });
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
    await waitFor(() => expect(started(calls).length).toBe(1));
    expect(started(calls)[0].body).toMatchObject({
      kind: 'event_rules.enable_many',
      params: { rule_ids: [1, 3], enabled: true },
    });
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
