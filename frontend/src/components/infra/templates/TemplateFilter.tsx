// [infra-F0] F0-F2: the Templates page filter "Service templates" (schema 2). Shown only when the
// list holds a schema-2 item (which happens only while an infra area is ON), so the page is as
// today otherwise.
import { serviceInfo } from '../../../api/infra';
import { useInfraT } from '../../../i18n/infra';
import { SEG_TRACK, cx, tabClass } from '../../ui';

export type TemplateFilterValue = 'all' | 'service';

export function hasServiceTemplates(items: object[]): boolean {
  return items.some((t) => serviceInfo(t) !== null);
}

export function filterTemplates<T extends object>(items: T[], f: TemplateFilterValue): T[] {
  return f === 'service' ? items.filter((t) => serviceInfo(t) !== null) : items;
}

export function TemplateFilter({
  value,
  onChange,
}: {
  value: TemplateFilterValue;
  onChange: (v: TemplateFilterValue) => void;
}) {
  const ti = useInfraT();
  return (
    <div role="tablist" aria-label={ti('f0.tpl.filter.label')} className={cx(SEG_TRACK, 'inline-flex')} data-testid="tpl-filter">
      {(['all', 'service'] as const).map((k) => (
        <button key={k} type="button" role="tab" aria-selected={value === k} onClick={() => onChange(k)} className={tabClass(value === k)}>
          {ti(`f0.tpl.filter.${k}`)}
        </button>
      ))}
    </div>
  );
}
