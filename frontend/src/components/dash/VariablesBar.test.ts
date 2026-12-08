// [dash-D1] What a variable offers (data-model § Variables `filter`).
import { describe, expect, it } from 'vitest';
import type { TreeGroup } from '../../api/types';
import { variableOptions } from './VariablesBar';

const g = (
  id: number,
  name: string,
  children: TreeGroup[] = [],
  devices: string[] = [],
): TreeGroup =>
  ({
    id,
    name,
    parent_id: null,
    status: 'up',
    children,
    devices: devices.map((d, i) => ({ id: id * 100 + i, name: d })),
  }) as unknown as TreeGroup;

const TREE = [
  g(1, 'HQ', [g(2, 'Lab', [g(3, 'Rack')], ['lab-sw'])], ['core-sw', 'edge-fw']),
  g(4, 'Branch', [], ['br-fw']),
];

describe('[dash-D1] variable options', () => {
  it('device: every device, or the devices of a group and its subgroups, by name', () => {
    const all = variableOptions(TREE, {
      key: 'd',
      type: 'device',
      label: 'D',
      default: null,
      filter: {},
    });
    expect(all.map((o) => o.label)).toEqual(['br-fw', 'core-sw', 'edge-fw', 'lab-sw']);
    const hq = variableOptions(TREE, {
      key: 'd',
      type: 'device',
      label: 'D',
      default: null,
      filter: { group_id: 1 },
    });
    expect(hq.map((o) => o.label)).toEqual(['core-sw', 'edge-fw', 'lab-sw']);
    expect(
      variableOptions(TREE, {
        key: 'd',
        type: 'device',
        label: 'D',
        default: null,
        filter: { group_id: 99 },
      }),
    ).toEqual([]);
  });

  it('group: every group, or the groups under a parent (with depth)', () => {
    const all = variableOptions(TREE, {
      key: 'g',
      type: 'group',
      label: 'G',
      default: null,
      filter: {},
    });
    expect(all.map((o) => [o.label, o.depth])).toEqual([
      ['HQ', 0],
      ['Lab', 1],
      ['Rack', 2],
      ['Branch', 0],
    ]);
    const under = variableOptions(TREE, {
      key: 'g',
      type: 'group',
      label: 'G',
      default: null,
      filter: { parent_group_id: 1 },
    });
    expect(under.map((o) => o.label)).toEqual(['Lab', 'Rack']);
    expect(
      variableOptions(TREE, { key: 'b', type: 'binding', label: 'B', default: null, filter: {} }),
    ).toEqual([]);
  });
});
