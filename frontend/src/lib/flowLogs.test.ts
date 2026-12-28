import { describe, expect, it } from 'vitest';
import { ALL_OFF, flowsPageOn, featureHints } from './features';
import {
  effectiveScope,
  entityLabel,
  fieldsMissing,
  flowLogErrors,
  flowLogFormFrom,
  flowLogInput,
  flowLogKey,
  formatLag,
  normalizeFlowsCloud,
  parseFields,
  setCloudFilter,
  splitList,
  testRequiredReason,
} from './flowLogs';
import { cwlSource, EXT_ID, mkSource } from '../test/flowLogs';
import { menuSections } from './menu';

describe('[1.10.0] flow-log source form', () => {
  it('round-trips the api.md S3 example', () => {
    const f = flowLogFormFrom(mkSource(1));
    expect(flowLogErrors(f)).toEqual({});
    const i = flowLogInput(f);
    expect(i).toMatchObject({
      name: 'central-logs',
      enabled: true,
      destination: 's3',
      connection_id: null,
      access: { mode: 'assume_role', external_id: EXT_ID },
      region: 'eu-west-1',
      bucket: 'example-flow-logs',
      bucket_owner: '123456789010',
      prefix: 'central/',
      layout: 'auto',
      hourly: null,
      log_regions: ['eu-west-1'],
      log_group: null,
      fields: null,
      lookback_h: 6,
    });
  });

  it('CloudWatch Logs: the typed format string is sent as is; S3 fields are cleared', () => {
    const f = {
      ...flowLogFormFrom(cwlSource),
      fields: '${version} ${vpc-id} ${srcaddr} ${dstaddr} ${bytes} ${packets} ${start} ${end}',
    };
    expect(flowLogErrors(f)).toEqual({});
    const i = flowLogInput(f);
    expect(i.fields).toBe(f.fields);
    expect(i.bucket).toBeNull();
    expect(i.log_group).toBe('/aws/vpc/flowlogs');
  });

  it('validates with the server patterns', () => {
    const base = flowLogFormFrom(mkSource(1));
    expect(flowLogErrors({ ...base, prefix: 'central/AWSLogs/' }).prefix).toBe('prefixAwsLogs');
    expect(flowLogErrors({ ...base, prefix: '/x' }).prefix).toBe('prefix');
    expect(flowLogErrors({ ...base, bucket_owner: '123' }).bucket_owner).toBe('account');
    expect(flowLogErrors({ ...base, bucket: '192.168.1.1' }).bucket).toBe('bucket');
    expect(flowLogErrors({ ...base, flow_log_ids: 'fl-xyz' }).flow_log_ids).toBe('flowLogIds');
    expect(flowLogErrors({ ...base, lookback_h: '200' }).lookback_h).toBe('range');
    expect(flowLogErrors({ ...base, region: 'mars' }).region).toBe('region');
    expect(flowLogErrors({ ...base, role_arn: '' }).access?.role_arn).toBe('required');
    const cwl = flowLogFormFrom(cwlSource);
    expect(flowLogErrors({ ...cwl, cwl_tail_s: '30', cwl_safety_s: '60' }).cwl_tail_s).toBe(
      'tailSafety',
    );
    expect(flowLogErrors({ ...cwl, stream_prefix: 'a*' }).stream_prefix).toBe('streamPrefix');
    expect(
      flowLogErrors({ ...cwl, log_group: 'arn:aws:logs:eu-west-1:123456789010:log-group:/x:*' })
        .log_group,
    ).toBeUndefined();
  });

  it('parses field lists and names the missing required fields', () => {
    expect(parseFields('${version} ${vpc_id} ${interface-id}')).toEqual([
      'version',
      'vpc-id',
      'interface-id',
    ]);
    expect(parseFields('version, srcaddr dstaddr')).toEqual(['version', 'srcaddr', 'dstaddr']);
    expect(fieldsMissing(['srcaddr', 'dstaddr', 'packets', 'end'])).toEqual(['bytes']);
    expect(fieldsMissing(['srcaddr', 'dstaddr', 'packets', 'bytes'])).toEqual(['start / end']);
    expect(splitList('a, b  a\nc')).toEqual(['a', 'b', 'c']);
  });

  it('binds a Test to the source_hash values only', () => {
    const f = flowLogFormFrom(mkSource(1));
    const k = flowLogKey(1, f);
    expect(flowLogKey(1, { ...f, name: 'renamed', lookback_h: '12' })).toBe(k);
    expect(flowLogKey(1, { ...f, prefix: 'other/' })).not.toBe(k);
    expect(flowLogKey(1, { ...f, external_id: 'another-id' })).not.toBe(k);
    expect(testRequiredReason([{ source_id: 3, reason: 'enable' }])).toBe('enable');
    expect(testRequiredReason(null)).toBeNull();
  });

  it('formats lag', () => {
    expect(formatLag(null)).toBe('—');
    expect(formatLag(42)).toBe('42 s');
    expect(formatLag(420)).toBe('7 min');
    expect(formatLag(3900)).toBe('1 h 5 min');
  });
});

describe('[1.10.0] Flows page: cloud scope helpers', () => {
  it('the page shows when flows OR aws_flow_logs is ON (menu too)', () => {
    expect(flowsPageOn(ALL_OFF)).toBe(false);
    expect(flowsPageOn({ ...ALL_OFF, flows: true })).toBe(true);
    expect(flowsPageOn({ ...ALL_OFF, aws_flow_logs: true })).toBe(true);
    const keys = (f: typeof ALL_OFF) =>
      menuSections({ isAdmin: true, features: f }).flatMap((s) => s.items.map((i) => i.key));
    expect(keys(ALL_OFF)).not.toContain('flows');
    expect(keys({ ...ALL_OFF, aws_flow_logs: true })).toContain('flows');
  });

  it('scope: the preference only when both are ON, else the one that is', () => {
    expect(effectiveScope('cloud', true, false)).toBe('device');
    expect(effectiveScope('device', false, true)).toBe('cloud');
    expect(effectiveScope('cloud', true, true)).toBe('cloud');
    expect(effectiveScope('device', true, true)).toBe('device');
  });

  it('normalizes the flows_cloud preference field by field', () => {
    expect(normalizeFlowsCloud(null)).toBeUndefined();
    expect(
      normalizeFlowsCloud({
        scope: 'cloud',
        action: 'reject',
        group: 'bogus',
        breakdown_by: 'eni',
      }),
    ).toEqual({ scope: 'cloud', action: 'reject', group: 'ip', breakdown_by: 'eni' });
  });

  it('cascading filters clear the levels below', () => {
    const f = { account_id: 'a', vpc_id: 'v', subnet_id: 's', eni_id: 'e', source_id: 3 };
    expect(setCloudFilter(f, 'vpc_id', 'v2')).toEqual({
      account_id: 'a',
      vpc_id: 'v2',
      source_id: 3,
    });
    expect(setCloudFilter(f, 'eni_id', '')).toMatchObject({ eni_id: undefined, subnet_id: 's' });
  });

  it('labels: name (id) when known, the id otherwise', () => {
    expect(entityLabel({ id: 'vpc-1', name: 'prod' })).toBe('prod (vpc-1)');
    expect(entityLabel({ id: 'vpc-1', name: null })).toBe('vpc-1');
  });

  it('the Features row says where it is configured', () => {
    expect(featureHints('aws_flow_logs', ALL_OFF).map((h) => h.key)).toEqual([
      'features.hint.awsFlowLogsConfigured',
    ]);
  });
});
