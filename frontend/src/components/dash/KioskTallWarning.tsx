// [dash-D1] Owner decision 2026-12-03: the editor always says when the dashboard is taller than
// one screen of a wall screen that shows it (nobody scrolls a wall), at that screen's size (the
// size it reported, else 1920×1080 assumed), and what the screen does about it: scale it to fit,
// scroll it slowly — or, when fitting would make the text too small, that it is too tall to fit
// legibly (slow scroll or splitting it across the rotation). Not dismissible: it goes away when
// the dashboard fits.
import type { DashboardDefinition, KioskScreenRef } from '../../api/dashboards';
import { useInfraT } from '../../i18n/infra';
import { ASSUMED_VIEWPORT, displayOf, FIT_FLOOR, kioskFit } from '../../lib/kioskFit';
import { Banner } from '../kit';

export function KioskTallWarnings({
  definition,
  screens,
}: {
  definition: DashboardDefinition;
  screens: readonly KioskScreenRef[];
}) {
  const ti = useInfraT();
  const items = screens
    .map((s) => {
      const vp = s.viewport ?? ASSUMED_VIEWPORT;
      return { s, vp, fit: kioskFit(definition, vp), display: displayOf(s.display) };
    })
    .filter((x) => x.fit.tall);
  if (!items.length) return null;
  return (
    <div className="mb-4 grid gap-2" data-testid="dash-kiosk-tall">
      {items.map(({ s, vp, fit, display }) => {
        const vars = {
          screen: s.name,
          size: `${vp.w}×${vp.h}`,
          assumed: s.viewport ? '' : ti('dash.kiosk.tall.assumed'),
          pct: Math.floor(fit.scale * 100),
          floor: Math.round(FIT_FLOOR * 100),
          s: fit.pass_s,
        };
        const kind = display === 'scroll' ? 'scroll' : fit.illegible ? 'illegible' : 'fit';
        return (
          <div key={s.id} data-testid="kiosk-tall" data-screen-id={s.id} data-kind={kind}>
            <Banner tone="warn" title={ti(`dash.kiosk.tall.${kind}Title`, vars)}>
              <span dir="auto">{ti(`dash.kiosk.tall.${kind}`, vars)}</span>
            </Banner>
          </div>
        );
      })}
    </div>
  );
}
