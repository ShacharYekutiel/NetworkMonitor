// [dash-D1] D1-F8: the add-widget palette (a sheet; a bottom sheet on a phone): every widget type and
// every home page block.
import type { BuiltinBlock, WidgetType } from '../../../api/dashboards';
import { BUILTIN_BLOCKS, WIDGET_TYPES } from '../../../api/dashboards';
import { useInfraT } from '../../../i18n/infra';
import { Modal } from '../../ui';

export function Palette({
  open,
  onClose,
  onPick,
}: {
  open: boolean;
  onClose: () => void;
  onPick: (type: WidgetType, block?: BuiltinBlock) => void;
}) {
  const ti = useInfraT();
  const item =
    'grid w-full gap-0.5 rounded-lg px-3 py-2.5 text-start hover:bg-chip focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus';
  return (
    <Modal open={open} onClose={onClose} title={ti('dash.pal.title')} sheet testId="dash-palette">
      <div className="grid gap-4">
        <section aria-label={ti('dash.pal.types')}>
          <h3 className="m-0 mb-1 text-[13px] font-semibold text-ink-muted">
            {ti('dash.pal.types')}
          </h3>
          <ul className="m-0 grid list-none gap-0.5 p-0">
            {WIDGET_TYPES.filter((t) => t !== 'builtin').map((t) => (
              <li key={t}>
                <button type="button" className={item} data-type={t} onClick={() => onPick(t)}>
                  <span className="text-[14.5px] font-medium">{ti(`dash.type.${t}`)}</span>
                  <span className="text-[13px] text-ink-muted">{ti(`dash.pal.desc.${t}`)}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
        <section aria-label={ti('dash.pal.blocks')}>
          <h3 className="m-0 mb-1 text-[13px] font-semibold text-ink-muted">
            {ti('dash.pal.blocks')}
          </h3>
          <ul className="m-0 grid list-none grid-cols-2 gap-0.5 p-0">
            {BUILTIN_BLOCKS.map((b) => (
              <li key={b}>
                <button
                  type="button"
                  className={item}
                  data-block={b}
                  onClick={() => onPick('builtin', b)}
                >
                  <span className="text-[14px]">{ti(`dash.block.${b}`)}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      </div>
    </Modal>
  );
}
