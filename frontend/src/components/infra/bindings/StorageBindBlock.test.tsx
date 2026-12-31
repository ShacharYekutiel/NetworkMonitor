// [infra-S2] S2-F2: the bind dialog's `storage` block, contract-mocked (api.md § [infra-S2]
// `BindingPreview.storage`, apply body `storage: {accept_risk_digest?}`): about with the support
// badge, each privilege state, the explicit accept step sends the preview's digest, 409
// privileges_changed reads the preview again, the SVM partial line, per-set counts with the capped
// line, he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { BindingPreview } from '../../../api/infra';
import type { StoragePreview } from '../../../api/infraStorage';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { BindingsTab } from './BindingsTab';
import { initialStorageChoice, storageBindBody } from './StorageBindBlock';

const DIGEST = 'f'.repeat(64);
const DIGEST2 = '2'.repeat(64);
const SECRET = 'Ontap-Secret#7';
const priv = (extra: Partial<PrivilegeReport> = {}): PrivilegeReport => ({
  state: 'read_only',
  method: 'ontap_role',
  excess: [],
  digest: null,
  checked_at: '2026-12-03T09:00:00Z',
  blocking: false,
  message_l10n: { en: 'Read rights only.', he: 'הרשאות קריאה בלבד.' },
  notes: [],
  ...extra,
});
const excess = (digest = DIGEST, blocking = true) =>
  priv({
    state: 'excess',
    blocking,
    digest,
    excess: [{ privilege: 'role admin (predefined)', entities: ['http', 'ssh'], more: 0 }],
    message_l10n: { en: '1 right beyond read.', he: 'הרשאה אחת מעבר לקריאה.' },
  });

const stoPreview = (extra: Partial<StoragePreview> = {}): StoragePreview => ({
  about_error: null,
  about: {
    product: 'ONTAP',
    version: '9.12.1',
    cluster_name: 'cluster1',
    cluster_uuid: '00000000-0000-4000-8000-000000000001',
  },
  account: { scope: 'cluster', svm: null, partial_text: null },
  privileges: priv({ notes: ['broad_read'] }),
  counts: {
    volumes: {
      rows: 5000,
      with_sensor: 500,
      capped: true,
      cap: {
        set: 'volumes',
        set_id: null,
        limit: 'set_max',
        matching: 4200,
        max_instances: 500,
        ceiling: 2000,
        setting: 'infra_set_max_instances',
      },
    },
    nodes: { rows: 2, with_sensor: 2, capped: false, cap: null },
    aggregates: { rows: 4, with_sensor: 4, capped: false, cap: null },
    disks: { rows: 48, with_sensor: 0, capped: false, cap: null },
    snapmirror: { rows: 0, with_sensor: 0, capped: false, cap: null },
    luns: {
      rows: 1200,
      with_sensor: 30,
      capped: true,
      cap: {
        set: 'luns',
        set_id: null,
        limit: 'query_rows',
        matching: null,
        max_instances: 1200,
        ceiling: 1200,
        setting: 'infra_query_max_rows',
      },
    },
    // an answer before c26d694: capped without `cap`
    qtrees: { rows: 3, with_sensor: 0, capped: true } as never,
  },
  ...extra,
});
const bindPreview = (
  sto: StoragePreview | null,
  extra: Partial<BindingPreview> = {},
): BindingPreview => ({
  template_id: 'netapp_ontap',
  template_version: 1,
  params: {},
  detected_version: '9.12.1',
  version_status: 'supported',
  infra_kind_change: null,
  queries: [],
  sensors: [],
  sets: [],
  views: [],
  dashboards: [],
  collection_status_sensor: true,
  warnings: [],
  support: {
    range: '>=9.12.1,<9.13',
    phase: 'limited',
    phase_ends: '2028-02-28',
    support_ends: '2028-02-28',
    ended: false,
    days_left: 452,
    notice: false,
  },
  vsphere: null,
  storage: sto,
  ...extra,
});

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(over: Over, lang: 'en' | 'he' = 'en') {
  return (m: string, url: string, body: unknown) => {
    const o = over(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_storage: true } },
      };
    if (url.startsWith('/api/devices/8/bindings') && m === 'GET')
      return { status: 200, body: { items: [] } };
    if (url === '/api/device-templates/netapp_ontap')
      return {
        status: 200,
        body: {
          id: 'netapp_ontap',
          name: { en: 'NetApp ONTAP', he: 'ONTAP של NetApp' },
          params: [],
          queries: [],
          views: [],
          instance_sets: [],
          sensors: [],
        },
      };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: { items: [{ id: 'netapp_ontap', name: 'NetApp ONTAP', schema: 2 }] },
      };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [], ungrouped: [] } };
    return undefined;
  };
}

const isApply = (c: Call) =>
  c.method === 'POST' &&
  c.url === '/api/devices/8/bindings' &&
  !(c.body as { dry_run: boolean }).dry_run;
const isDry = (c: Call) =>
  c.method === 'POST' &&
  c.url === '/api/devices/8/bindings' &&
  (c.body as { dry_run: boolean }).dry_run;

async function openPreview() {
  fireEvent.click(await screen.findByTestId('bind-open'));
  const dlg = await screen.findByTestId('bind-dialog');
  const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
  await waitFor(() => expect(sel.options.length).toBe(2));
  fireEvent.change(sel, { target: { value: 'netapp_ontap' } });
  await waitFor(() =>
    expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(false),
  );
  fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
  await within(dlg).findByTestId('bind-preview');
  return dlg;
}

const render = () =>
  rtlRender(
    <DashWrap>
      <BindingsTab deviceId={8} />
    </DashWrap>,
  );

/** dry run answers `previews` in turn (the last one repeats); apply answers `apply` in turn */
function flow(
  previews: BindingPreview[],
  apply: { status: number; body?: unknown }[],
  lang?: 'en' | 'he',
) {
  let d = 0;
  let a = 0;
  return mockFetch(
    routes((m, url, body) => {
      if (m !== 'POST' || url !== '/api/devices/8/bindings') return undefined;
      if ((body as { dry_run: boolean }).dry_run)
        return { status: 200, body: previews[Math.min(d++, previews.length - 1)] };
      return apply[Math.min(a++, apply.length - 1)];
    }, lang),
  );
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S2] S2-F2 body', () => {
  it('the digest only for an excess account the user accepted', () => {
    const c = initialStorageChoice();
    expect(storageBindBody(stoPreview(), c)).toEqual({});
    expect(storageBindBody(stoPreview(), { acceptRisk: true })).toEqual({});
    const p = stoPreview({ privileges: excess() });
    expect(storageBindBody(p, c)).toEqual({});
    expect(storageBindBody(p, { acceptRisk: true })).toEqual({ accept_risk_digest: DIGEST });
  });
});

describe('[infra-S2] S2-F2 bind dialog storage block', () => {
  it('read-only account: about with the support badge, broad_read note, no accept step; apply body', async () => {
    const calls = flow([bindPreview(stoPreview())], [{ status: 201, body: { id: 1 } }]);
    render();
    const dlg = await openPreview();
    const blk = await within(dlg).findByTestId('sto-bind');
    expect(within(blk).getByTestId('sto-bind-about')).toHaveTextContent(
      'ONTAP 9.12.1 · cluster cluster1',
    );
    expect(within(blk).getByTestId('version-badge')).toHaveAttribute('data-status', 'supported');
    expect(within(blk).getByTestId('support-text')).toHaveTextContent(
      'limited support (fixes for critical issues only) — until',
    );
    expect(within(blk).getByTestId('storage-account')).toHaveTextContent('Cluster account');
    expect(within(blk).getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'read_only');
    expect(within(blk).getByTestId('priv-note')).toHaveAttribute('data-note', 'broad_read');
    expect(within(blk).queryByTestId('sto-bind-accept')).toBeNull();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect(calls.find(isApply)!.body).toEqual({
      template_id: 'netapp_ontap',
      params: {},
      storage: {},
      dry_run: false,
    });
    // nothing secret ever travels in a bind
    expect(JSON.stringify(calls.map((c) => c.body))).not.toContain(SECRET);
  });

  it('sets in contract order, unknown sets after; counts; which limit capped a set and what to raise', async () => {
    flow([bindPreview(stoPreview())], [{ status: 201, body: { id: 1 } }]);
    render();
    const dlg = await openPreview();
    const sets = within(dlg).getAllByTestId('sto-bind-set');
    expect(sets.map((s) => s.getAttribute('data-set'))).toEqual([
      'nodes',
      'aggregates',
      'volumes',
      'luns',
      'disks',
      'snapmirror',
      'qtrees',
    ]);
    const vol = sets[2];
    expect(vol).toHaveTextContent('Volumes: 5,000 found — 500 get their own sensor');
    const vcap = within(vol).getByTestId('sto-bind-capped');
    expect(vcap).toHaveAttribute('data-limit', 'set_max');
    expect(vcap).toHaveTextContent(
      "Volumes: 4,200 match the rules, the list's own limit is 500 — only that many get their own sensor",
    );
    expect(vcap).toHaveTextContent("raise the list's limit (up to 2,000)");
    // dry run: nothing stored, so no per-set edit; the setting is linked for admins
    expect(within(vcap).queryByTestId('sto-bind-capped-edit')).toBeNull();
    expect(within(vcap).getByTestId('sto-bind-capped-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_set_max_instances',
    );
    expect(within(vcap).getByTestId('sto-bind-capped-setting')).toHaveTextContent(
      'Items per list (ceiling)',
    );
    const lcap = within(sets[3]).getByTestId('sto-bind-capped');
    expect(lcap).toHaveAttribute('data-limit', 'query_rows');
    expect(lcap).toHaveTextContent(
      'more rows than the limit of 1,200 rows per query — the list is incomplete',
    );
    expect(within(lcap).getByTestId('sto-bind-capped-setting')).toHaveAttribute(
      'href',
      '/settings?tab=features#infra-limit-infra_query_max_rows',
    );
    // older answer without `cap`: the counts line
    expect(within(sets[6]).getByTestId('sto-bind-capped')).toHaveTextContent(
      'the sensor limit of this list was reached',
    );
    expect(sets[0]).toHaveTextContent('Nodes: 2 found — each gets its own sensor');
    expect(sets[4]).toHaveTextContent('Disks: 48 found — counted in the summaries');
    expect(sets[5]).toHaveTextContent('SnapMirror relationships: nothing found');
    expect(within(dlg).getAllByTestId('sto-bind-capped')).toHaveLength(3);
  });

  it('excess, protection on: blocked note; apply without acceptance sends no digest', async () => {
    const calls = flow(
      [bindPreview(stoPreview({ privileges: excess() }))],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview();
    const acc = await within(dlg).findByTestId('sto-bind-accept');
    expect(within(acc).getByTestId('sto-bind-blocked-note')).toHaveTextContent(
      'Not accepted: the template link is created blocked.',
    );
    expect(within(dlg).getByTestId('vs-priv-blocking')).toHaveAttribute('data-blocking', 'true');
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect((calls.find(isApply)!.body as { storage: unknown }).storage).toEqual({});
  });

  it('excess: the explicit accept step sends the preview digest', async () => {
    const calls = flow(
      [bindPreview(stoPreview({ privileges: excess() }))],
      [{ status: 201, body: { id: 1 } }],
    );
    render();
    const dlg = await openPreview();
    const acc = await within(dlg).findByTestId('sto-bind-accept');
    fireEvent.click(within(acc).getByRole('checkbox'));
    expect(within(acc).queryByTestId('sto-bind-blocked-note')).toBeNull();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect((calls.find(isApply)!.body as { storage: unknown }).storage).toEqual({
      accept_risk_digest: DIGEST,
    });
  });

  it('excess, protection off: warning-only note', async () => {
    flow([bindPreview(stoPreview({ privileges: excess(DIGEST, false) }))], [{ status: 201 }]);
    render();
    const dlg = await openPreview();
    expect(await within(dlg).findByTestId('sto-bind-blocked-note')).toHaveTextContent(
      'the template link collects (the protection is off)',
    );
  });

  it.each([
    ['unknown', priv({ state: 'unknown', method: 'none' }), 'Could not be read'],
    [
      'not_checked',
      priv({ state: 'not_checked', checked_at: null, method: null }),
      'Not checked yet',
    ],
  ])('%s: state word, no accept step', async (state, report, word) => {
    flow([bindPreview(stoPreview({ privileges: report }))], [{ status: 201 }]);
    render();
    const dlg = await openPreview();
    const badge = await within(dlg).findByTestId('vs-priv-state');
    expect(badge).toHaveAttribute('data-state', state);
    expect(badge).toHaveTextContent(word);
    expect(within(dlg).queryByTestId('sto-bind-accept')).toBeNull();
  });

  it('409 privileges_changed: the preview is read again, the acceptance is reset, the new digest is sent', async () => {
    const calls = flow(
      [
        bindPreview(stoPreview({ privileges: excess(DIGEST) })),
        bindPreview(stoPreview({ privileges: excess(DIGEST2) })),
      ],
      [
        {
          status: 409,
          body: {
            error: {
              code: 'privileges_changed',
              message: 'privileges changed',
              details: [{ digest: DIGEST2 }],
            },
          },
        },
        { status: 201, body: { id: 1 } },
      ],
    );
    render();
    const dlg = await openPreview();
    fireEvent.click(
      within(await within(dlg).findByTestId('sto-bind-accept')).getByRole('checkbox'),
    );
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await within(dlg).findByTestId('sto-bind-priv-changed');
    await waitFor(() => expect(calls.filter(isDry)).toHaveLength(2));
    const acc = within(dlg).getByTestId('sto-bind-accept');
    await waitFor(() => expect(within(acc).getByRole('checkbox')).not.toBeChecked());
    // no raw error box for the handled 409
    expect(within(dlg).queryByText('privileges changed')).toBeNull();
    fireEvent.click(within(acc).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.filter(isApply)).toHaveLength(2));
    expect((calls.filter(isApply)[1].body as { storage: unknown }).storage).toEqual({
      accept_risk_digest: DIGEST2,
    });
  });

  it('SVM account: scope and the server partial line; no login: said so', async () => {
    flow(
      [
        bindPreview(
          stoPreview({
            account: {
              scope: 'svm',
              svm: 'svm_nfs',
              partial_text: {
                en: 'SVM account: nodes, aggregates, disks and ports are not visible.',
                he: 'חשבון SVM: צמתים, aggregates, דיסקים ופורטים אינם גלויים.',
              },
            },
          }),
        ),
      ],
      [{ status: 201 }],
    );
    render();
    const dlg = await openPreview();
    expect(await within(dlg).findByTestId('storage-account')).toHaveTextContent(
      'SVM account (svm_nfs)',
    );
    expect(within(dlg).getByTestId('sto-bind-partial')).toHaveTextContent(
      'nodes, aggregates, disks and ports are not visible',
    );
  });

  it('no login: about null is said', async () => {
    flow([bindPreview(stoPreview({ about: null, counts: {} }))], [{ status: 201 }]);
    render();
    const dlg = await openPreview();
    expect(await within(dlg).findByTestId('sto-bind-nologin')).toBeInTheDocument();
    expect(within(dlg).queryByTestId('sto-bind-sets')).toBeNull();
  });

  it('about_error rest_unavailable: the ONTAP-from-9.6 line', async () => {
    flow(
      [
        bindPreview(
          stoPreview({
            about: null,
            counts: {},
            about_error: {
              step: 'about',
              reason: 'rest_unavailable',
              message_l10n: { en: 'server text', he: 'טקסט שרת' },
            },
          }),
        ),
      ],
      [{ status: 201 }],
    );
    render();
    const dlg = await openPreview();
    const e = await within(dlg).findByTestId('sto-bind-about-error');
    expect(e).toHaveAttribute('data-reason', 'rest_unavailable');
    expect(e).toHaveTextContent('ONTAP has a REST API from release 9.6');
  });

  it('about_error with another reason: the server text in the viewer language', async () => {
    await i18n.changeLanguage('he');
    flow(
      [
        bindPreview(
          stoPreview({
            about: null,
            counts: {},
            about_error: {
              step: 'auth',
              reason: 'auth_failed',
              message_l10n: { en: 'Sign-in refused (401).', he: 'הכניסה נדחתה (401).' },
            },
          }),
        ),
      ],
      [{ status: 201 }],
      'he',
    );
    render();
    const dlg = await openPreview();
    expect(await within(dlg).findByTestId('sto-bind-about-error')).toHaveTextContent(
      'הכניסה נדחתה (401).',
    );
  });

  it('another template (storage null): no storage block, no storage key in the body', async () => {
    const calls = flow([bindPreview(null)], [{ status: 201, body: { id: 1 } }]);
    render();
    const dlg = await openPreview();
    expect(within(dlg).queryByTestId('sto-bind')).toBeNull();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(calls.some(isApply)).toBe(true));
    expect('storage' in (calls.find(isApply)!.body as object)).toBe(false);
  });

  it('Hebrew, phone width: block texts in Hebrew; numbers and ids isolated', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    flow([bindPreview(stoPreview({ privileges: excess() }))], [{ status: 201 }], 'he');
    render();
    const dlg = await openPreview();
    const blk = await within(dlg).findByTestId('sto-bind');
    expect(within(blk).getByText('ONTAP של NetApp')).toBeInTheDocument();
    expect(within(blk).getByTestId('sto-bind-accept')).toHaveTextContent(
      'החשבון הזה יכול לשנות את האשכול',
    );
    expect(within(blk).getByTestId('storage-account')).toHaveTextContent('חשבון אשכול');
    expect(within(blk).getAllByTestId('sto-bind-capped')[0]).toHaveTextContent(
      'המגבלה של הרשימה עצמה היא 500',
    );
    expect(within(blk).getByTestId('sto-bind-about').querySelector('bdi')).toHaveAttribute(
      'dir',
      'ltr',
    );
  });
});
