// Owner's ONTAP 9.12.1P5 round, finding 4: the storage bind block's "what was found" list showed
// the raw ids `node_health` and `takeover`; every ONTAP set has an en / he name and keeps the
// contract order (backend/tests/test_infra_preview_labels.py checks every template's sets).
import { afterEach, describe, expect, it } from 'vitest';
import i18n from '../../../i18n';
import type { InfraT } from '../../../i18n/infra';
import { orderedSets, STORAGE_SETS } from '../../../api/infraStorage';
import { storageSetName } from './setName';

const ti: InfraT = (k) => i18n.t(`infra.${k}`);

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('storage set names', () => {
  it.each([
    ['en', 'takeover', 'Takeover check'],
    ['en', 'node_health', 'Node hardware'],
    ['he', 'takeover', 'בדיקת השתלטות'],
    ['he', 'node_health', 'חומרת הצמתים'],
  ])('%s %s', async (lang, set, name) => {
    await i18n.changeLanguage(lang);
    expect(storageSetName(ti, set)).toBe(name);
  });

  it('every known set has a name in both languages; an unknown one keeps its id', async () => {
    for (const lang of ['en', 'he']) {
      await i18n.changeLanguage(lang);
      for (const s of STORAGE_SETS) expect(storageSetName(ti, s)).not.toBe(s);
    }
    expect(storageSetName(ti, 'future_set')).toBe('future_set');
  });

  it('the node sets follow nodes', () => {
    expect(orderedSets(['volumes', 'node_health', 'takeover', 'nodes'])).toEqual([
      'nodes',
      'takeover',
      'node_health',
      'volumes',
    ]);
  });
});
