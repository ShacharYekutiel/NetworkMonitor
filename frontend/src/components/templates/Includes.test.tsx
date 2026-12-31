// [1.11 H7] Nested templates: the included templates with each item's provenance (en / he, RTL), the
// device's Templates tab order (a child link right under its parent), the apply result's included
// templates (direct and rebuilt from a template.apply operation's items), and nothing new for a
// template without `include:`.
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { ApplyTemplateResult, DeviceTemplate } from '../../api/types';
import type { TemplateLink } from '../../api/links';
import { applyResultFromItems } from '../operations/OperationResults';
import { mkItem, mkOp } from '../../test/opsFixtures';
import { Wrap } from '../../test/v13';
import { ApplyResultView } from '../Templates';
import { nestLinks } from '../links/TemplatesTab';
import { IncludedList, treeEntries } from './Includes';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  await i18n.changeLanguage('en');
});

const ping = { kind: 'sensor', type: 'ping', name: { en: 'Ping', he: 'פינג' } } as const;
const tpl = (id: string, extra: Partial<DeviceTemplate> = {}): DeviceTemplate => ({
  id,
  name: { en: `${id} name`, he: `${id} שם` },
  description: { en: '', he: '' },
  requires_snmp: true,
  priority: 1,
  match: [],
  entries: [],
  ...extra,
});
const kidA = tpl('kid_a', { entries: [ping] as DeviceTemplate['entries'] });
const kidB = tpl('kid_b', {
  entries: [
    { kind: 'snmp_interfaces', oper_up_only: true, exclude_if_types: [], max: 64, channels: [] },
  ] as unknown as DeviceTemplate['entries'],
});
const parent = tpl('par', {
  include: ['kid_a', 'kid_b'],
  includes: [
    { id: 'kid_a', name: kidA.name, parent: 'par', depth: 1, schema: 1 },
    { id: 'kid_b', name: kidB.name, parent: 'kid_a', depth: 2, schema: 1 },
  ],
});

describe('IncludedList', () => {
  it('lists each included template with its entries and their provenance', () => {
    render(<IncludedList tpl={parent} all={[kidA, kidB]} />);
    const rows = screen.getAllByTestId('template-include');
    expect(rows.map((r) => r.getAttribute('data-include'))).toEqual(['kid_a', 'kid_b']);
    expect(within(rows[0]).getByText(/from kid_a name/)).toBeTruthy();
    expect(within(rows[1]).getByText('included by kid_a name')).toBeTruthy();
    expect(screen.getAllByTestId('template-include-entry')).toHaveLength(2);
  });

  it('renders in Hebrew', async () => {
    await i18n.changeLanguage('he');
    render(<IncludedList tpl={parent} all={[kidA, kidB]} />);
    expect(screen.getByText('כוללת')).toBeTruthy();
    expect(screen.getByText('נכללת על ידי kid_a שם')).toBeTruthy();
  });

  it('renders nothing for a template without include', () => {
    const { container } = render(<IncludedList tpl={kidA} all={[kidA]} />);
    expect(container.innerHTML).toBe('');
  });

  it('a template it cannot show (a service template) says how it is bound', () => {
    const svc = tpl('svc_par', {
      includes: [
        { id: 'svc_kid', name: { en: 'Kid', he: 'צאצא' }, parent: 'svc_par', depth: 1, schema: 2 },
      ],
    });
    render(<IncludedList tpl={svc} all={[]} />);
    expect(screen.getByText(/linked as a child, with this template/)).toBeTruthy();
  });

  it('treeEntries: the parent and every included template (the ports section reads it)', () => {
    expect(treeEntries(parent, [kidA, kidB]).map((e) => e.kind)).toEqual([
      'sensor',
      'snmp_interfaces',
    ]);
    expect(treeEntries(kidA, undefined)).toEqual(kidA.entries);
  });
});

const link = (link_id: number, template_id: string, parent_link_id: number | null) =>
  ({ link_id, template_id, parent_link_id }) as unknown as TemplateLink;

describe('nestLinks', () => {
  it('puts each child link right under its parent, depth-first', () => {
    const out = nestLinks([
      link(1, 'other', null),
      link(5, 'kid_b', 3),
      link(2, 'par', null),
      link(3, 'kid_a', 2),
      link(4, 'kid_c', 2),
    ]);
    expect(out.map((x) => [x.link.link_id, x.depth, x.parent?.link_id ?? null])).toEqual([
      [1, 0, null],
      [2, 0, null],
      [3, 1, 2],
      [5, 2, 3],
      [4, 1, 2],
    ]);
  });

  it('keeps the order of a list without child links and lists an orphan at the top', () => {
    const items = [link(9, 'a', null), link(8, 'b', 77), link(7, 'c', null)];
    expect(nestLinks(items).map((x) => [x.link.link_id, x.depth])).toEqual([
      [9, 0],
      [8, 0],
      [7, 0],
    ]);
  });
});

describe('apply result of a parent', () => {
  const result: ApplyTemplateResult = {
    device_id: 7,
    template_id: 'par',
    created: [
      { sensor_id: 1, name: 'Ping', type: 'ping', template_id: 'kid_a' },
      { sensor_id: 2, name: 'System', type: 'snmp_system', template_id: 'par' },
    ],
    skipped: [],
    includes: [
      {
        template_id: 'kid_a',
        parent_template_id: 'par',
        link_id: 11,
        linked: 'child',
        created: 1,
        skipped: 0,
      },
      {
        template_id: 'kid_b',
        parent_template_id: 'par',
        link_id: 12,
        linked: 'own',
        created: 0,
        skipped: 0,
      },
    ],
  };

  it('shows the included templates and each sensor’s template', () => {
    render(
      <Wrap>
        <ApplyResultView result={result} />
      </Wrap>,
    );
    const inc = screen.getByTestId('apply-includes');
    expect(within(inc).getByText('linked under par: 1 created')).toBeTruthy();
    expect(within(inc).getByText(/already linked on its own/)).toBeTruthy();
    expect(screen.getAllByTestId('apply-from').map((x) => x.textContent)).toEqual(['kid_a', 'par']);
  });

  it('a plain apply shows no provenance', () => {
    render(
      <Wrap>
        <ApplyResultView result={{ ...result, includes: undefined }} />
      </Wrap>,
    );
    expect(screen.queryByTestId('apply-includes')).toBeNull();
    expect(screen.queryByTestId('apply-from')).toBeNull();
  });

  it('is rebuilt from a template.apply operation’s items', () => {
    const op = mkOp(3, 'template.apply', { params: { template_id: 'par' } });
    const got = applyResultFromItems(op, [
      mkItem(
        1,
        'created',
        { type: 'sensor', id: 1, name: 'Ping' },
        { detail: { type: 'ping', template_id: 'kid_a' } },
      ),
      mkItem(
        2,
        'included',
        { type: 'template_link', id: 11, name: 'kid_a' },
        {
          detail: { parent_template_id: 'par', linked: 'child', created: 1 },
        },
      ),
    ]);
    expect(got.created[0].template_id).toBe('kid_a');
    expect(got.includes).toEqual([
      {
        template_id: 'kid_a',
        parent_template_id: 'par',
        link_id: 11,
        linked: 'child',
        created: 1,
        skipped: 0,
      },
    ]);
    const plain = applyResultFromItems(op, [
      mkItem(1, 'created', { type: 'sensor', id: 1, name: 'Ping' }, { detail: { type: 'ping' } }),
    ]);
    expect(plain.includes).toBeUndefined();
    expect('template_id' in plain.created[0]).toBe(false);
  });
});
