import { describe, expect, it } from 'vitest';
import en from '../i18n/locales/en.json';
import he from '../i18n/locales/he.json';
import {
  AWS_CHANGE_KINDS,
  AWS_RESOURCE_TYPES,
  CLOUD_NODE_TYPES,
  type CloudAccount,
  type CloudGraphEdge,
  type CloudGraphNode,
} from '../api/typesAwsInventory';
import {
  changeKeys,
  dataEntries,
  layoutGraph,
  LEVEL_H,
  regionOptions,
  shortLabel,
  stateStatus,
  toggleExpand,
  vpcIdOfNode,
} from './cloudMap';

const node = (id: string, type: string, label = id): CloudGraphNode => ({
  id,
  type,
  label,
  state: null,
  resource_id: null,
  device_ids: [],
  group: null,
});
const edge = (source: string, target: string): CloudGraphEdge => ({
  id: `${source}|${target}`,
  source,
  target,
  kind: 'structure',
  state: null,
});

describe('[1.10] cloud map helpers', () => {
  it('colours AWS states', () => {
    expect(stateStatus('available')).toBe('up');
    expect(stateStatus('running')).toBe('up');
    expect(stateStatus('pending')).toBe('warning');
    expect(stateStatus('stopped')).toBe('paused');
    expect(stateStatus('failed')).toBe('down');
    expect(stateStatus(null)).toBe('unknown');
    expect(stateStatus('something-new')).toBe('unknown');
  });

  it('toggles a VPC in the sorted expand list', () => {
    expect(toggleExpand([], 'vpc-b')).toEqual(['vpc-b']);
    expect(toggleExpand(['vpc-b'], 'vpc-a')).toEqual(['vpc-a', 'vpc-b']);
    expect(toggleExpand(['vpc-a', 'vpc-b'], 'vpc-a')).toEqual(['vpc-b']);
    expect(vpcIdOfNode(node('vpc:vpc-1', 'vpc'))).toBe('vpc-1');
    expect(vpcIdOfNode(node('subnet:s-1', 'subnet'))).toBeNull();
  });

  it('lays the tree out in levels, a parent centred over its children', () => {
    const nodes = [
      node('acct:1', 'account'),
      node('vpc:a', 'vpc'),
      node('subnet:1', 'subnet'),
      node('subnet:2', 'subnet'),
      node('igw:1', 'igw'),
      node('internet', 'internet'),
      node('lonely', 'external'),
    ];
    const edges = [
      edge('acct:1', 'vpc:a'),
      edge('vpc:a', 'subnet:1'),
      edge('vpc:a', 'subnet:2'),
      edge('vpc:a', 'igw:1'),
      edge('igw:1', 'internet'),
    ];
    const p = new Map(layoutGraph(nodes, edges).map((x) => [x.id, x]));
    expect(p.size).toBe(nodes.length);
    expect(p.get('acct:1')!.y).toBe(0);
    expect(p.get('vpc:a')!.y).toBe(LEVEL_H);
    expect(p.get('subnet:1')!.y).toBe(2 * LEVEL_H);
    expect(p.get('internet')!.y).toBe(3 * LEVEL_H);
    expect(p.get('vpc:a')!.x).toBe(p.get('acct:1')!.x);
    // the gateway comes before the subnets; the lonely node is a root of its own, after the tree
    expect(p.get('igw:1')!.x).toBeLessThan(p.get('subnet:1')!.x);
    expect(p.get('lonely')!.y).toBe(0);
    expect(p.get('lonely')!.x).toBeGreaterThan(p.get('subnet:2')!.x);
    // deterministic
    expect(layoutGraph(nodes, edges)).toEqual(layoutGraph([...nodes].reverse(), edges));
  });

  it('renders data and changes generically', () => {
    expect(dataEntries({ az: 'eu-west-1a', tags: { Name: 'x' }, n: 3, z: null })).toEqual([
      { key: 'az', value: 'eu-west-1a', nested: false },
      { key: 'tags', value: '{"Name":"x"}', nested: true },
      { key: 'n', value: '3', nested: false },
      { key: 'z', value: '—', nested: false },
    ]);
    expect(changeKeys({ a: 1, b: 2 })).toEqual({ keys: ['a', 'b'], more: 0 });
    expect(changeKeys({ a: 1, b: 2, c: 3 }, 2)).toEqual({ keys: ['a', 'b'], more: 1 });
    expect(changeKeys(null)).toEqual({ keys: [], more: 0 });
    expect(shortLabel('web (vpc-1)')).toBe('web');
    expect(shortLabel('vpc-1')).toBe('vpc-1');
  });

  it('offers the regions of the selected account', () => {
    const acc = (account_id: string, regions: string[], all = false, seen: string[] = []) =>
      ({
        account_id,
        regions,
        all_regions: all,
        status: { regions: Object.fromEntries(seen.map((r) => [r, {}])) },
      }) as unknown as CloudAccount;
    const list = [acc('1', ['eu-west-1']), acc('2', [], true, ['us-east-1', 'eu-west-1'])];
    expect(regionOptions(list, '')).toEqual(['eu-west-1', 'us-east-1']);
    expect(regionOptions(list, '1')).toEqual(['eu-west-1']);
  });

  it('names every node type, resource type and change kind in he and en', () => {
    for (const lang of [en, he] as unknown as { cloud: Record<string, Record<string, string>> }[]) {
      for (const k of [...CLOUD_NODE_TYPES, ...AWS_RESOURCE_TYPES])
        expect(lang.cloud.nodeType[k], k).toBeTruthy();
      for (const k of AWS_CHANGE_KINDS) expect(lang.cloud.kind[k], k).toBeTruthy();
    }
    expect(en.cloud.menu).toBe('Cloud');
    expect(he.cloud.menu).toBe('ענן');
  });
});
