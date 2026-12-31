// [1.11 F] system messages by their stable code (api.md § [1.11 F] "Message codes"): Hebrew from
// the code, English exactly the stored text; a code whose English is not the shown message
// (a live update changed it first) or an unknown code shows the message as it is; a row without
// a code (written before 1.11 and never read back, or a device's own text) is unchanged.
import { afterEach, describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../i18n';
import en from '../i18n/locales/en.json';
import he from '../i18n/locales/he.json';
import { useLocalizeMessage } from '../hooks/localize';
import { codeText, type MessageCode } from './statusMessages';

function Msg({ message, code }: { message: string; code?: MessageCode | null }) {
  const localize = useLocalizeMessage();
  return <span data-testid="msg">{localize(message, null, code)}</span>;
}

afterEach(async () => {
  await i18n.changeLanguage('en');
});

const tEn = i18n.getFixedT('en');
const tHe = i18n.getFixedT('he');

describe('[1.11 F] status message codes', () => {
  it('every code has en and he, and the same keys', () => {
    const e = en.statusMessages as Record<string, unknown>;
    const h = he.statusMessages as Record<string, unknown>;
    expect(Object.keys(h).sort()).toEqual(Object.keys(e).sort());
    for (const [k, v] of Object.entries(h)) {
      if (typeof v === 'string') expect(v, k).not.toBe('');
    }
  });

  it('a paused-as-gone sensor reads Hebrew in the Hebrew UI, English as stored', async () => {
    const m = 'No longer present on the device';
    const c = { code: 'sync_missing', params: {} };
    const { rerender } = render(<Msg message={m} code={c} />);
    expect(screen.getByTestId('msg')).toHaveTextContent(m);
    await i18n.changeLanguage('he');
    rerender(<Msg message={m} code={c} />);
    expect(screen.getByTestId('msg')).toHaveTextContent('כבר לא קיים בהתקן');
    // the nested-template pause and the 32-bit counter message too
    expect(
      codeText(tHe, tEn, 'No longer included by its parent template: paused', {
        code: 'include_gone',
      }),
    ).toBe('כבר לא כלול בתבנית האב שלו: מושהה');
    const wrap =
      '32-bit counters wrap faster than the poll interval at this speed, so no traffic rate is shown; use SNMP v2c/v3 (64-bit counters) or a shorter interval';
    expect(codeText(tHe, tEn, wrap, { code: 'if_wrap32' })).toMatch(/^מוני 32 סיביות/);
  });

  it('parameters, translated names and summaries with parts', () => {
    expect(
      codeText(tHe, tEn, 'Linux over SSH collector is off (Settings › Features)', {
        code: 'collector_off',
        params: { collector: 'Linux over SSH' },
      }),
    ).toBe('רכיב האיסוף Linux דרך SSH כבוי (הגדרות › תכונות)');
    const stale =
      'vpn-a (vpn-1): available (tunnels up: 1 of 2) (may be out of date: the last inventory refresh could not read VPN connections)';
    const sc = {
      code: 'cloud_state_tunnels_stale',
      params: {
        label: 'vpn-a (vpn-1)',
        state: 'available',
        up: 1,
        total: 2,
        resource_type: 'vpn_connection',
      },
    };
    expect(codeText(tEn, tEn, stale, sc)).toBe(stale);
    expect(codeText(tHe, tEn, stale, sc)).toBe(
      'vpn-a (vpn-1): available (מנהרות פעילות: 1 מתוך 2) (ייתכן שלא עדכני: הרענון האחרון של המלאי לא הצליח לקרוא חיבורי VPN)',
    );
    const sum = 'Template HPE switch on core-sw: 2 added, 1 no longer present (paused)';
    const code = {
      code: 'sync_summary',
      params: {
        template: 'HPE switch',
        device: 'core-sw',
        parts: [
          { code: 'part_added', params: { count: 2 } },
          { code: 'part_missing', params: { count: 1 } },
        ],
      },
    };
    expect(codeText(tEn, tEn, sum, code)).toBe(sum);
    expect(codeText(tHe, tEn, sum, code)).toBe(
      'תבנית HPE switch ב-core-sw: 2 נוספו, 1 כבר לא קיימים (מושהים)',
    );
    // right to left: the Latin names are isolated (FSI ... PDI) so the sentence keeps its order;
    // the English check still compares the stored text without them
    expect(codeText(tHe, tEn, sum, code, true)).toBe(
      'תבנית \u2068HPE switch\u2069 ב-\u2068core-sw\u2069: 2 נוספו, 1 כבר לא קיימים (מושהים)',
    );
    expect(codeText(tEn, tEn, sum, code, false)).toBe(sum);
  });

  it('a stale, unknown or missing code: the message as it is', async () => {
    await i18n.changeLanguage('he');
    render(<Msg message="Timed out" code={{ code: 'sync_missing', params: {} }} />);
    expect(screen.getByTestId('msg')).toHaveTextContent('Timed out');
    expect(codeText(tHe, tEn, 'x', { code: 'no_such_code' })).toBeNull();
    expect(codeText(tHe, tEn, 'No longer present on the device', null)).toBeNull();
    expect(
      codeText(tHe, tEn, 'Template a on b: 2 added', {
        code: 'sync_summary',
        params: { template: 'a', device: 'b', parts: [{ code: 'no_such_part' }] },
      }),
    ).toBeNull();
  });

  it('cloud events: the type named in Hebrew, the flow-log limit with its own part', () => {
    const gone = 'Cloud nat_gateway nat-0abc is no longer in the inventory; its device is paused';
    const c = { code: 'cloud_gone_paused', params: { cloud_type: 'nat_gateway', id: 'nat-0abc' } };
    expect(codeText(tEn, tEn, gone, c)).toBe(gone);
    expect(codeText(tHe, tEn, gone, c)).toBe('שער NAT nat-0abc בענן כבר לא במלאי; ההתקן שלו מושהה');
    expect(codeText(tHe, tEn, gone, c, true)).toContain('\u2068nat-0abc\u2069');
    const limit =
      "Flow-log source 'logs' listed only the newest 4 of 9 partitions. Raise " +
      'cloud_traffic_max_partitions (4).';
    const lc = {
      code: 'flow_limit',
      params: {
        name: 'logs',
        key: 'cloud_traffic_max_partitions',
        value: '4',
        parts: [{ code: 'flow_limit_partitions', params: { cap: '4', total: '9' } }],
      },
    };
    expect(codeText(tEn, tEn, limit, lc)).toBe(limit);
    expect(codeText(tHe, tEn, limit, lc)).toBe(
      "מקור יומני הזרימה 'logs' רשם רק את 4 המחיצות החדשות מתוך 9. כדאי להגדיל את " +
        'cloud_traffic_max_partitions (4).',
    );
  });
});
