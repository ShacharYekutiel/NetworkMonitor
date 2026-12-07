// Owner's ONTAP 9.12.1P5 round, finding 6: the preview's volume list named 17 of the 22 volumes
// that get a sensor. The preview carries a sample of at most 20 instances per set (api.md
// `PreviewSet.sample`, label order; root volumes without a sensor take sample places too), so
// the list must say how many more there are: "and N more" / "ועוד N".
import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import i18n from '../../../i18n';
import type { BindingPreview, PreviewSet } from '../../../api/infra';
import { BindPreview } from './BindPreview';

vi.mock('../../../hooks/auth', () => ({ useAuth: () => ({ isAdmin: true }) }));

afterEach(async () => {
  await i18n.changeLanguage('en');
});

/** 25 volumes in label order: 3 SVM roots (no sensor), 22 data volumes; the sample is 20. */
function volumes(): PreviewSet {
  const labels = [
    'svm1:svm1_root',
    'svm2:svm2_root',
    'svm3:svm3_root',
    ...Array.from({ length: 22 }, (_, i) => `svm1:vol_${String(i + 1).padStart(2, '0')}`),
  ];
  const sample = labels
    .slice(0, 20)
    .map((label) => ({ key: label, label, will_monitor: !label.endsWith('_root') }));
  return {
    set: 'volumes',
    name: { en: 'Volumes', he: 'Volumes' },
    query: 'volumes',
    rows: 25,
    dropped: { duplicate_key: 0, missing_key: 0, excluded: 0 },
    instances: 25,
    with_sensor: 22,
    capped: 0,
    rows_only: 3,
    max: 500,
    max_clamped_from: null,
    sample,
  };
}

const preview = (sets: PreviewSet[]): BindingPreview =>
  ({
    template_id: 'netapp_ontap',
    template_version: 4,
    params: {},
    detected_version: '9.12.1',
    version_status: 'supported',
    infra_kind_change: null,
    queries: [],
    sensors: [],
    sets,
    views: [],
    dashboards: [],
    collection_status_sensor: true,
    warnings: [],
  }) as BindingPreview;

const show = (p: BindingPreview) =>
  render(
    <MemoryRouter>
      <BindPreview p={p} tpl={undefined} />
    </MemoryRouter>,
  );

describe('finding 6: a sampled list says how many more', () => {
  it('17 named + "and 5 more" for 22 sensors', () => {
    show(preview([volumes()]));
    const head = screen.getByTestId('preview-set-head');
    expect(head).toHaveTextContent('svm1:vol_17');
    expect(head).not.toHaveTextContent('svm1:vol_18');
    expect(head).toHaveTextContent('svm1:vol_17, and 5 more)');
    expect(screen.getByTestId('preview-more-sensor')).toHaveAttribute('data-count', '5');
  });

  it('Hebrew: "ועוד 5"', async () => {
    await i18n.changeLanguage('he');
    show(preview([volumes()]));
    expect(screen.getByTestId('preview-set-head')).toHaveTextContent('ועוד 5');
  });

  it('a list that is complete has no "more"', () => {
    const s = volumes();
    show(preview([{ ...s, rows: 20, instances: 20, with_sensor: 17, rows_only: 3 }]));
    expect(screen.queryByTestId('preview-more-sensor')).toBeNull();
    expect(screen.queryByTestId('preview-more-rows')).toBeNull();
  });

  it('the rows-only list too', () => {
    const s = volumes();
    const sample = s.sample.map((x) => ({ ...x, will_monitor: false }));
    show(preview([{ ...s, with_sensor: 0, rows_only: 25, sample }]));
    expect(screen.getByTestId('preview-more-rows')).toHaveAttribute('data-count', '5');
  });
});
