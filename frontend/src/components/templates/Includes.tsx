// [1.11 H7] Nested templates (`include:`): the included templates of a parent with each one's entries (the
// item's provenance: "from <template>"), shared by the Templates page card and the apply dialog. Renders
// nothing for a template without `include:` (every shipped template), so those screens are unchanged.
import { useTranslation } from 'react-i18next';
import type { DeviceTemplate, TemplateEntry, TemplateInclude } from '../../api/types';
import { describeEntry, l10n } from '../../lib/templates';

export type IncludedTemplate = { node: TemplateInclude; tpl: DeviceTemplate | undefined };

/** The tree of a parent (depth-first, as the API lists it) with each template's full record when the
 * caller has it (the device-template list). */
export function includedTemplates(
  tpl: Pick<DeviceTemplate, 'includes'> | undefined,
  all: DeviceTemplate[] | undefined,
): IncludedTemplate[] {
  if (!tpl?.includes?.length) return [];
  const byId = new Map((all ?? []).map((x) => [x.id, x]));
  return tpl.includes.map((node) => ({ node, tpl: byId.get(node.id) }));
}

/** Every entry of the tree: the parent's own, then each included template's. */
export function treeEntries(
  tpl: DeviceTemplate | undefined,
  all: DeviceTemplate[] | undefined,
): TemplateEntry[] {
  if (!tpl) return [];
  return [
    ...(tpl.entries ?? []),
    ...includedTemplates(tpl, all).flatMap((x) => x.tpl?.entries ?? []),
  ];
}

/** The included templates and what each creates. `compact`: the apply dialog's small list style. */
export function IncludedList({
  tpl,
  all,
  compact = false,
}: {
  tpl: Pick<DeviceTemplate, 'id' | 'name' | 'includes'>;
  all: DeviceTemplate[] | undefined;
  compact?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const lang = i18n.language;
  const tree = includedTemplates(tpl, all);
  if (!tree.length) return null;
  const nameOf = (id: string) => {
    if (id === tpl.id) return l10n(tpl.name, lang);
    const n = tree.find((x) => x.node.id === id)?.node.name;
    return n ? l10n(n, lang) : id;
  };
  return (
    <div data-testid="template-includes" className={compact ? 'mt-2' : undefined}>
      <div
        className={compact ? 'text-xs font-medium text-ink-muted' : 'text-[12.5px] text-ink-muted'}
      >
        {t('templates.includes.title')}
      </div>
      <p className="m-0 text-xs text-ink-muted">{t('templates.includes.hint')}</p>
      <ul className="m-0 mt-1 grid list-none gap-2 p-0">
        {tree.map(({ node, tpl: child }) => (
          <li
            key={node.id}
            className="min-w-0 border-s-2 border-line ps-2"
            style={{ marginInlineStart: `${(node.depth - 1) * 12}px` }}
            data-testid="template-include"
            data-include={node.id}
          >
            <div className="flex flex-wrap items-baseline gap-x-2 text-[13px]">
              <bdi dir="auto" className="font-medium text-ink">
                {l10n(node.name, lang)}
              </bdi>
              <code dir="ltr" className="text-xs text-ink-muted">
                {node.id}
              </code>
              {node.depth > 1 && (
                <span className="text-xs text-ink-muted">
                  {t('templates.includes.by', { name: nameOf(node.parent) })}
                </span>
              )}
            </div>
            {child?.entries?.length ? (
              <ul
                className={
                  compact
                    ? 'ms-4 mt-0.5 list-disc text-xs text-ink-muted'
                    : 'ms-4 mt-0.5 list-disc text-[13px] text-ink'
                }
              >
                {child.entries.map((e, i) => (
                  <li key={i} data-testid="template-include-entry">
                    <bdi dir="auto">{describeEntry(e, lang, t)}</bdi>{' '}
                    <span className="text-xs text-ink-muted">
                      ({t('templates.includes.from', { name: l10n(node.name, lang) })})
                    </span>
                  </li>
                ))}
              </ul>
            ) : child ? null : (
              <div className="text-xs text-ink-muted">
                {node.schema === 2
                  ? t('templates.includes.service')
                  : t('templates.includes.noEntries')}
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
