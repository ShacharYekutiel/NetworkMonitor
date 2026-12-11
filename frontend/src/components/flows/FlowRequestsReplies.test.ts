// [1.10.0 search] C: consecutive buckets merge into windows (missing data, SYN runs).
import { describe, expect, it } from 'vitest';
import { rrSeries } from '../../test/flowLogs';
import { runsOf } from './FlowRequestsReplies';

describe('[1.10.0 search] runsOf', () => {
  it('merges consecutive buckets into [start, end) windows', () => {
    const s = rrSeries();
    const red = runsOf(s.points, s.bucket_s, (p) => p.state === 'red');
    expect(red.map((w) => [w.start, w.end, w.points.length])).toEqual([
      ['2026-12-10T14:10:00.000Z', '2026-12-10T14:25:00.000Z', 15],
    ]);
    const missing = runsOf(s.points, s.bucket_s, (p) => p.state === 'missing');
    expect(missing.map((w) => [w.start, w.end])).toEqual([
      ['2026-12-10T14:30:00.000Z', '2026-12-10T14:31:00.000Z'],
    ]);
    expect(runsOf(s.points, s.bucket_s, () => false)).toEqual([]);
  });
});
