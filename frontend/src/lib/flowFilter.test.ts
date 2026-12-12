// [1.10.0 search] The search bar's pure model: chips ↔ expression, quoting, click / Alt-click,
// code points ↔ UTF-16, the page URL, and the saved filters (never dropped or cut to fit).
import { describe, expect, it } from 'vitest';
import { fakeFilterInfo } from '../test/flowLogs';
import {
  addTerms,
  compose,
  normalizeSavedFilters,
  cpSlice,
  cpToUtf16,
  hasActionTerm,
  partsOf,
  PREFS_MAX_BYTES,
  quote,
  rangeOf,
  readFlowUrl,
  removeChip,
  replaceSpan,
  saveFilter,
  serverJsonSize,
  termExpr,
  typedWord,
  utf16ToCp,
  withText,
  writeFlowUrl,
} from './flowFilter';

describe('[1.10.0 search] flowFilter', () => {
  it('quote: bare words stay, keywords / spaces / special characters are quoted and escaped', () => {
    expect(quote('web-1')).toBe('web-1');
    expect(quote('10.0.0.0/8')).toBe('10.0.0.0/8');
    expect(quote('1024-65535')).toBe('1024-65535');
    expect(quote('i-0abc')).toBe('i-0abc');
    expect(quote('and')).toBe('"and"');
    expect(quote('Not')).toBe('"Not"');
    expect(quote('my server')).toBe('"my server"');
    expect(quote('a"b\\c')).toBe('"a\\"b\\\\c"');
    expect(quote('x=1')).toBe('"x=1"');
    expect(quote('')).toBe('""');
    expect(quote('שרת-1')).toBe('שרת-1');
  });

  it('termExpr: click adds field = value, Alt-click NOT; several terms excluded together', () => {
    expect(termExpr([['src_ip', '10.0.1.10']])).toEqual(['src_ip = 10.0.1.10']);
    expect(termExpr([['port', '53']], true)).toEqual(['NOT port = 53']);
    expect(
      termExpr(
        [
          ['port', '443'],
          ['protocol', '6'],
        ],
        true,
      ),
    ).toEqual(['NOT (port = 443 AND protocol = 6)']);
  });

  it('partsOf / compose: simple conjuncts are chips, the rest stays text as written', () => {
    const q = 'instance = web-1 AND NOT port = 53';
    const p = partsOf(q, fakeFilterInfo(q, { 'web-1': 'web-1' }));
    expect(p.chips.map((c) => c.src)).toEqual(['instance = web-1', 'NOT port = 53']);
    expect(p.chips[1].negated).toBe(true);
    expect(p.text).toBe('');
    // without the server's analysis of exactly q: everything is text
    expect(partsOf(q, null)).toEqual({ chips: [], text: q });
    expect(partsOf(q, fakeFilterInfo('other'))).toEqual({ chips: [], text: q });
    const or = 'dst_port = 22 OR dst_port = 3389';
    expect(partsOf(or, fakeFilterInfo(or))).toEqual({ chips: [], text: or });
    // a text part with OR is wrapped when chips come before it; spans point inside the parens
    const c = compose(['instance = web-1'], or);
    expect(c.expr).toBe('instance = web-1 AND (dst_port = 22 OR dst_port = 3389)');
    expect(cpSlice(c.expr, c.spans[1].start, c.spans[1].end)).toBe(or);
    expect(compose([], or).expr).toBe(or);
  });

  it('addTerms: the scope-doc examples; click then Alt-click excludes; the same click twice is one chip', () => {
    expect(addTerms('', null, [['instance', 'web-1']])).toBe('instance = web-1');
    const q1 = 'dst_ip = 10.0.3.15';
    const q2 = addTerms(q1, fakeFilterInfo(q1), [['dst_port', '5432']]);
    expect(q2).toBe('dst_ip = 10.0.3.15 AND dst_port = 5432');
    expect(addTerms(q2, fakeFilterInfo(q2), [['dst_port', '5432']])).toBe(q2);
    expect(addTerms(q2, fakeFilterInfo(q2), [['dst_port', '5432']], true)).toBe(
      'dst_ip = 10.0.3.15 AND NOT dst_port = 5432',
    );
    // an expression with OR, not yet analysed: wrapped before the AND
    expect(addTerms('port = 22 OR port = 3389', null, [['action', 'REJECT']])).toBe(
      '(port = 22 OR port = 3389) AND action = REJECT',
    );
  });

  it('removeChip / withText keep the other parts', () => {
    const q = 'subnet = web-a AND action = REJECT';
    const info = fakeFilterInfo(q);
    expect(removeChip(q, info, 0)).toBe('action = REJECT');
    expect(removeChip('action = REJECT', fakeFilterInfo('action = REJECT'), 0)).toBe('');
    expect(withText(q, info, 'port = 22 OR port = 3389')).toBe(
      'subnet = web-a AND action = REJECT AND (port = 22 OR port = 3389)',
    );
  });

  it('code points ↔ UTF-16 (Hebrew and a non-BMP character), replaceSpan', () => {
    const s = 'instance = "שרת 😀 א" AND prt = 1';
    const cpStart = Array.from(s).indexOf('p');
    expect(cpToUtf16(s, cpStart)).toBe(s.indexOf('prt'));
    expect(utf16ToCp(s, s.indexOf('prt'))).toBe(cpStart);
    expect(cpSlice(s, cpStart, cpStart + 3)).toBe('prt');
    expect(replaceSpan(s, cpStart, cpStart + 3, 'port')).toBe('instance = "שרת 😀 א" AND port = 1');
  });

  it('hasActionTerm / typedWord', () => {
    expect(hasActionTerm('subnet = web-a AND action = REJECT')).toBe(true);
    expect(hasActionTerm('(action != ACCEPT)')).toBe(true);
    expect(hasActionTerm('instance = action-runner')).toBe(false);
    expect(typedWord(' web ')).toBe('web');
    expect(typedWord('port = 1')).toBeNull();
    expect(typedWord('and')).toBeNull();
  });

  it('the URL: read, write (defaults dropped), custom range only with both ends', () => {
    const p = new URLSearchParams(
      'scope=cloud&q=port%20%3D%203343&range=custom&since=2026-12-10T14:10:00Z&until=2026-12-10T14:25:00Z&action=all&sym=1&rr=in&tab=top',
    );
    const u = readFlowUrl(p);
    expect(u).toEqual({
      scope: 'cloud',
      q: 'port = 3343',
      range: 'custom',
      since: '2026-12-10T14:10:00Z',
      until: '2026-12-10T14:25:00Z',
      action: 'all',
      sym: true,
      rr: 'in',
      tab: 'top',
    });
    expect(readFlowUrl(writeFlowUrl(new URLSearchParams(), u))).toEqual(u);
    expect(readFlowUrl(new URLSearchParams('range=custom&since=x')).range).toBeNull();
    expect(readFlowUrl(new URLSearchParams('range=2y&action=nope')).range).toBeNull();
    expect(writeFlowUrl(p, { q: '', sym: false, range: null }).toString()).toBe(
      'scope=cloud&tab=top&action=all&rr=in',
    );
    expect(rangeOf(u, 0)).toEqual({
      since: '2026-12-10T14:10:00.000Z',
      until: '2026-12-10T14:25:00.000Z',
      ms: 900_000,
    });
    const r = rangeOf(
      { range: '24h', since: null, until: null },
      Date.parse('2026-12-10T10:00:30Z'),
    );
    expect(r).toEqual({
      since: '2026-12-09T10:00:00.000Z',
      until: '2026-12-10T10:00:00.000Z',
      ms: 86_400_000,
    });
  });

  it('saved filters: name rules, duplicates without case, at most 25, rename in place', () => {
    const list = [{ name: 'Heartbeat of cluster-sql', expr: 'port = 3343' }];
    expect(saveFilter(list, { name: ' ', expr: 'x = 1' }, {})).toEqual({ error: { code: 'name' } });
    expect(saveFilter(list, { name: 'heartbeat OF cluster-sql', expr: 'port = 1' }, {})).toEqual({
      error: { code: 'duplicate' },
    });
    expect(saveFilter(list, { name: 'x', expr: 'a'.repeat(1001) }, {})).toEqual({
      error: { code: 'expr' },
    });
    const full = Array.from({ length: 25 }, (_, i) => ({ name: `f${i}`, expr: 'port = 1' }));
    expect(saveFilter(full, { name: 'one more', expr: 'port = 2' }, {})).toEqual({
      error: { code: 'count', max: 25 },
    });
    const two = [...list, { name: 'rdp', expr: 'dst_port = 3389' }];
    const r = saveFilter(
      two,
      { name: 'heartbeat', expr: 'port = 3343' },
      {},
      'Heartbeat of cluster-sql',
    );
    expect(r).toEqual({
      list: [
        { name: 'heartbeat', expr: 'port = 3343' },
        { name: 'rdp', expr: 'dst_port = 3389' },
      ],
    });
  });

  it('coordinator: a save that would pass the 32 KiB preferences is refused, never dropped or cut', () => {
    // counted as the server does: compact JSON, every non-ASCII unit as \uXXXX (6 characters)
    expect(serverJsonSize({ a: 'א' })).toBe('{"a":"\\u05d0"}'.length);
    const big = { 'table.devices': { hidden: ['x'.repeat(PREFS_MAX_BYTES - 1200)] } };
    const list = [{ name: 'existing', expr: 'port = 1' }];
    const ok = saveFilter(list, { name: 'small', expr: 'port = 2' }, big);
    expect('list' in ok && ok.list).toHaveLength(2);
    const expr = `instance = "${'ש'.repeat(200)}"`; // 200 Hebrew letters ≈ 1200 bytes on the server
    const r = saveFilter(list, { name: 'too big', expr }, big);
    expect('error' in r && r.error.code).toBe('size');
    if ('error' in r && r.error.code === 'size') {
      expect(r.error.max).toBe(32 * 1024);
      expect(r.error.size).toBeGreaterThan(32 * 1024);
    }
    // the list itself is untouched (nothing dropped to make room)
    expect(list).toEqual([{ name: 'existing', expr: 'port = 1' }]);
  });
});

describe('[1.10.0 search, on-prem] saved filters of two scopes in one list', () => {
  const cloud = { name: 'web', expr: 'port = 443' };
  const device = { name: 'web', expr: 'exporter = core AND port = 443', scope: 'device' as const };

  it('names are unique within a scope; the other scope is kept untouched', () => {
    // the same name in the other scope is fine; the AWS entry keeps its shape (no marker)
    const r = saveFilter([cloud], { name: 'WEB', expr: 'port = 443' }, {}, null, 'device');
    expect(r).toEqual({ list: [cloud, { name: 'WEB', expr: 'port = 443', scope: 'device' }] });
    expect(saveFilter([cloud, device], { name: 'Web', expr: 'x = 1' }, {}, null, 'device')).toEqual(
      {
        error: { code: 'duplicate' },
      },
    );
    expect(saveFilter([cloud, device], { name: 'dns', expr: 'port = 53' }, {})).toEqual({
      list: [cloud, device, { name: 'dns', expr: 'port = 53' }],
    });
    // rename in the device scope: in place, the AWS entry of the same name untouched
    expect(
      saveFilter([cloud, device], { name: 'core web', expr: device.expr }, {}, 'web', 'device'),
    ).toEqual({ list: [cloud, { ...device, name: 'core web' }] });
  });

  it('the scope marker survives loading; anything else is dropped', () => {
    expect(
      normalizeSavedFilters([cloud, device, { name: 'x', expr: 'y', scope: 'onprem' }, 3]),
    ).toEqual([cloud, device, { name: 'x', expr: 'y' }]);
  });
});
