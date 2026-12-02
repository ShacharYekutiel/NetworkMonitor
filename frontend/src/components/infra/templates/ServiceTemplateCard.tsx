// [infra-F0] F0-F2: the card of a schema-2 (service) template on the Templates page (architecture
// § IT.3.12): the version, `verified` and maturity marks, the feature it needs, the kinds of device it
// is for, vendor-support coverage, bound / update-available counts, the safety summary and the
// per-query version coverage with `verified` marks; Export for admins.
import { useTranslation } from 'react-i18next';
import { infraApi, type ServiceTemplateInfo } from '../../../api/infra';
import type { DeviceTemplate } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import { l10n } from '../../../lib/templates';
import { VerifiedBadge } from '../../Templates';
import { buttonClass, Card, cx, TAG, TAG_TONE } from '../../ui';
import { SafetySummaryView } from './SafetySummaryView';

/** "1 Dec 2026" (a calendar date, no time of day). */
function dateText(d: string, lang: string): string {
  const v = new Date(`${d.slice(0, 10)}T12:00:00Z`);
  return Number.isNaN(v.getTime()) ? d : new Intl.DateTimeFormat(lang, { dateStyle: 'medium' }).format(v);
}

export function ServiceTemplateCard({
  tpl,
  info,
  vendor,
  isAdmin,
}: {
  tpl: DeviceTemplate;
  info: ServiceTemplateInfo;
  vendor: string;
  isAdmin: boolean;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const lang = i18n.language;
  const name = l10n(tpl.name, lang);
  const description = l10n(tpl.description, lang);
  const maturity = ['shipped', 'community', 'user'].includes(info.maturity) ? info.maturity : null;
  return (
    <Card
      className="flex flex-col"
      bodyClassName="flex flex-1 flex-col gap-3 px-[22px] pb-5 pt-0"
      title={
        <span className="grid w-full gap-0.5">
          <span className="flex items-baseline justify-between gap-3 text-[12.5px] font-medium text-ink-subtle">
            <span>{vendor}</span>
            <code dir="ltr" className="num text-xs font-normal">
              {tpl.id}
            </code>
          </span>
          <span className="flex flex-wrap items-center gap-2">
            <bdi dir="auto">{name}</bdi>
            {tpl.verified !== undefined && <VerifiedBadge tpl={tpl} />}
          </span>
        </span>
      }
    >
      <div data-testid="service-template" data-template={tpl.id} className="contents">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className={cx(TAG, TAG_TONE.accent)}>{ti('f0.tpl.service')}</span>
          {maturity && (
            <span
              data-testid="tpl-maturity"
              className={cx(TAG, maturity === 'community' ? TAG_TONE.warning : TAG_TONE.neutral)}
            >
              {ti(`f0.tpl.maturity.${maturity}`)}
            </span>
          )}
          <span className={cx(TAG, TAG_TONE.neutral)}>
            {ti('f0.tpl.requires', { feature: ti(`features.name.${info.requires.feature}`) })}
          </span>
          {!!info.applies_to?.infra_kind?.length && (
            <span className={cx(TAG, TAG_TONE.neutral)}>
              {ti('f0.tpl.appliesTo')}: {info.applies_to.infra_kind.map((k) => ti(`f0.kind.${k}`)).join(', ')}
            </span>
          )}
        </div>
        {description && (
          <p className="m-0 text-[13.5px] text-ink-muted">
            <bdi dir="auto">{description}</bdi>
          </p>
        )}
        <p className="m-0 flex flex-wrap gap-x-3 gap-y-1 text-[13px] text-ink-muted">
          <span data-testid="tpl-bound">{ti('f0.tpl.bound', { count: info.bound_count })}</span>
          {info.upgrade_available_count > 0 && (
            <span className="text-accent-ink" data-testid="tpl-upgrades">
              {ti('f0.tpl.upgrades', { count: info.upgrade_available_count })}
            </span>
          )}
          {info.coverage_date && <span>{ti('f0.tpl.coverage', { date: dateText(info.coverage_date, lang) })}</span>}
        </p>
        {info.supported_versions.length > 0 && (
          <p className="m-0 text-[13px]">
            {ti('f0.tpl.supported')}: <bdi dir="ltr">{info.supported_versions.join(' · ')}</bdi>
          </p>
        )}
        <details className="group mt-auto min-w-0" data-testid="tpl-details">
          <summary className="cursor-pointer text-[13px] text-ink-muted hover:text-ink">
            {ti('f0.tpl.safety.title')} · <span className="num">v{tpl.version}</span>
          </summary>
          <div className="mt-3 grid gap-4 border-t border-line pt-3">
            <SafetySummaryView s={info.safety} />
            {!!info.queries?.length && (
              <section data-testid="tpl-queries">
                <h4 className="m-0 mb-1 text-[12.5px] font-semibold text-ink-muted">{ti('f0.tpl.queries.title')}</h4>
                <ul className="m-0 grid list-none gap-1.5 p-0 text-[13px]">
                  {info.queries.map((q) => (
                    <li key={q.id} className="min-w-0" data-testid="tpl-query">
                      <bdi dir="ltr" className="font-medium">
                        {q.id}
                      </bdi>{' '}
                      <span className="text-ink-muted">
                        (<bdi dir="ltr">{q.kind ?? q.variants?.[0]?.kind ?? q.source}</bdi>)
                      </span>
                      {q.variants ? (
                        <ul className="m-0 mt-0.5 list-none ps-4">
                          {q.variants.map((v, i) => (
                            <li key={i} data-testid="tpl-variant" data-verified={v.verified}>
                              {v.when.version ? (
                                <>
                                  {ti('f0.tpl.queries.when', { range: '' })}
                                  <bdi dir="ltr">{v.when.version}</bdi>
                                </>
                              ) : (
                                ti('f0.tpl.queries.anyVersion')
                              )}{' '}
                              ·{' '}
                              <span className={v.verified ? 'text-status-up' : 'text-ink-muted'}>
                                {v.verified ? ti('f0.tpl.queries.verified') : ti('f0.tpl.queries.notVerified')}
                              </span>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <span className="text-ink-muted"> · {ti('f0.tpl.queries.anyVersion')}</span>
                      )}
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </div>
        </details>
        {isAdmin && (
          <div>
            <a
              href={infraApi.exportUrl(tpl.id)}
              download
              className={buttonClass('secondary', 'sm')}
              aria-label={ti('f0.tpl.exportOf', { name })}
              data-testid="tpl-export"
            >
              {ti('f0.tpl.export')}
            </a>
          </div>
        )}
      </div>
    </Card>
  );
}
