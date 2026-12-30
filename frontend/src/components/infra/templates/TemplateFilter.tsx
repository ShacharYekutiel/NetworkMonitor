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

/** [infra-S1] S1-F8: how many schema-2 (service) templates the list holds. */
export function serviceTemplateCount(items: object[]): number {
  return items.filter((t) => serviceInfo(t) !== null).length;
}

export function TemplateFilter({
  value,
  onChange,
  count,
}: {
  value: TemplateFilterValue;
  onChange: (v: TemplateFilterValue) => void;
  /**
   * [infra-S1] S1-F8: the service templates' own count. The library line's `builtin_count` counts
   * device (schema-1) templates only (network lead's condition), so the service cards are counted here.
   */
  count?: number;
}) {
  const ti = useInfraT();
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <div
        role="tablist"
        aria-label={ti('f0.tpl.filter.label')}
        className={cx(SEG_TRACK, 'inline-flex')}
        data-testid="tpl-filter"
      >
        {(['all', 'service'] as const).map((k) => (
          <button
            key={k}
            type="button"
            role="tab"
            aria-selected={value === k}
            onClick={() => onChange(k)}
            className={tabClass(value === k)}
          >
            {ti(`f0.tpl.filter.${k}`)}
          </button>
        ))}
      </div>
      {count !== undefined && (
        <span className="text-[13px] text-ink-muted" data-testid="tpl-service-count">
          {ti('f0.tpl.filter.count', { count })}
        </span>
      )}
    </div>
  );
}
