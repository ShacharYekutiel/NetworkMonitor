// owner (Server 2025): the windows_server preview's "what was found" list showed the raw id
// `adapters`. Every set id of the WinRM templates is named in en / he: by `infra.s3.set.<id>`, else
// by the template's own set name (`BindingPreview.sets[].name`), never by the id.
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { L10n } from '../../../api/dashboards';
import type { WinrmPreview } from '../../../api/infraServers';
import en from '../../../i18n/locales/infra.en.json';
import he from '../../../i18n/locales/infra.he.json';
import { DashWrap } from '../../../test/dash';
import { initialWinrmChoice, WinrmBindBlock } from './WinrmBindBlock';

// the set ids of every shipped template with `requires.source: winrm`, with the template's names
const TEMPLATE_SETS: Record<string, L10n> = {
  volumes: { en: 'Volumes', he: 'כרכים' },
  services: { en: 'Services', he: 'שירותים' },
  nics: { en: 'Network interfaces', he: 'ממשקי רשת' },
  adapters: { en: 'Network adapters', he: 'מתאמי רשת' },
  processes: { en: 'Processes', he: 'תהליכים' },
  nodes: { en: 'Nodes', he: 'צמתים' },
  cluster_services: { en: 'Cluster service per node', he: 'שירות האשכול בכל צומת' },
  copy_queues: { en: 'Passive database copies', he: 'עותקי מסדים פסיביים' },
  iis_sites: { en: 'IIS sites', he: 'אתרי IIS' },
};

const preview = (ids: string[]): WinrmPreview =>
  ({
    about: {
      caption: 'Microsoft Windows Server 2025 Standard',
      version: '10.0.26100',
      product_type: 3,
    },
    about_error: null,
    privileges: {
      state: 'read_only',
      method: 'check_access',
      excess: [],
      digest: null,
      checked_at: '2026-12-07T09:00:00Z',
      blocking: false,
      notes: [],
    },
    services: null,
    counts: Object.fromEntries(
      ids.map((id) => [id, { rows: 2, with_sensor: 2, capped: false, cap: null }]),
    ),
  }) as unknown as WinrmPreview;

const show = (ids: string[], setNames?: Record<string, L10n>) => {
  const p = preview(ids);
  return render(
    <DashWrap>
      <WinrmBindBlock
        preview={p}
        versionStatus="supported"
        support={null}
        value={initialWinrmChoice()}
        onChange={() => undefined}
        setNames={setNames}
      />
    </DashWrap>,
  );
};
const names = () =>
  within(screen.getByTestId('winrm-bind-sets'))
    .getAllByRole('listitem')
    .map((li) => li.textContent ?? '');

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('WinRM bind block set names', () => {
  it('windows_server sets incl. adapters, en and he, without the template names', async () => {
    show(['volumes', 'services', 'nics', 'adapters']);
    // sorted by id: adapters, nics, services, volumes; nics and adapters are told apart (the
    // template's names: interfaces / adapters)
    expect(names().map((x) => x.split(':')[0])).toEqual([
      'Network adapters',
      'Network interfaces',
      'Services',
      'Volumes',
    ]);
    cleanup();
    await i18n.changeLanguage('he');
    show(['adapters', 'processes']);
    const heGot = names().join(' | ');
    expect(heGot).toContain('מתאמי רשת');
    expect(heGot).toContain('תהליכים');
  });

  it('s3.set has adapters and processes in both languages', () => {
    for (const d of [en, he]) {
      const set = (d as { s3: { set: Record<string, string> } }).s3.set;
      expect(set.adapters).toBeTruthy();
      expect(set.processes).toBeTruthy();
    }
  });

  it.each(['en', 'he'] as const)(
    '%s: every WinRM template set is named, never by its raw id',
    async (lang) => {
      await i18n.changeLanguage(lang);
      const ids = Object.keys(TEMPLATE_SETS);
      show(ids, TEMPLATE_SETS);
      const items = names();
      // sorted by id; each label is the s3.set text or the template's own name, never the id
      [...ids].sort().forEach((id, i) => {
        expect(items[i].split(':')[0]).not.toBe(id);
      });
      const tpl = Object.values(TEMPLATE_SETS).map((n) => n[lang]);
      for (const it of items) expect(tpl).toContain(it.split(':')[0]);
      // a set with no s3.set text takes the template's own name
      expect(items.join(' | ')).toContain(TEMPLATE_SETS.cluster_services[lang]);
      expect(items.join(' | ')).toContain(TEMPLATE_SETS.copy_queues[lang]);
    },
  );

  it('an unknown set with no template name falls back to its id (nothing better to say)', () => {
    show(['brand_new']);
    expect(names()[0]).toContain('brand_new');
  });
});
