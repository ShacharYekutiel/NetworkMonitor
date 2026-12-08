import { afterEach, describe, expect, it } from 'vitest';
import i18n from '../i18n';
import { formatRelative } from './format';

const now = Date.parse('2026-12-03T12:00:00Z');
const ago = (s: number) => new Date(now - s * 1000).toISOString();

describe('formatRelative', () => {
  afterEach(async () => {
    await i18n.changeLanguage('en');
  });

  it('Hebrew singular and dual units carry no literal count', async () => {
    await i18n.changeLanguage('he');
    for (const s of [60, 3600]) {
      const out = formatRelative(ago(s), now);
      expect(out).not.toContain('(1)');
      expect(out.startsWith('לפני')).toBe(true);
    }
    expect(formatRelative(ago(120), now)).toContain('2');
    // dual hours: CLDR's "לפני שעתיים (2)"
    const two = formatRelative(ago(7200), now);
    expect(two).not.toMatch(/\(\d+\)/);
    expect(two.startsWith('לפני')).toBe(true);
  });

  it('English is unchanged', async () => {
    await i18n.changeLanguage('en');
    expect(formatRelative(ago(120), now)).toBe('2 minutes ago');
  });
});
