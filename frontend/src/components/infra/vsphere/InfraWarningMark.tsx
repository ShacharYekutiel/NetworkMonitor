// [infra-S1] S1-F4: the permanent warning mark of a vCenter device (`infra_warnings`, api.md
// § [infra-S1] Type changes): a small icon in the inventory tree row, and a line with glyph and words
// in the device header (the server layout). Nothing renders for a device without the key, so the
// tree and the page of every network device stay as they are.
import { infraWarningsOf } from '../../../api/infraVsphere';
import { useInfraT } from '../../../i18n/infra';
import { AlertIcon } from '../../icons';

/** Tree row icon (aria-label / title: the warning texts). */
export function InfraWarningIcon({ device }: { device: object }) {
  const ti = useInfraT();
  const w = infraWarningsOf(device);
  if (!w.length) return null;
  const text = w.map((x) => ti(`s1.card.mark.${x}`)).join(' · ');
  return (
    <span title={text} className="inline-flex shrink-0" data-testid="tree-infra-warning">
      <AlertIcon size={12} className="text-status-warning" aria-label={text} aria-hidden={false} />
    </span>
  );
}

/** Device header line: glyph and words (never colour alone). */
export function InfraWarningLine({ device }: { device: object }) {
  const ti = useInfraT();
  const w = infraWarningsOf(device);
  if (!w.length) return null;
  return (
    <ul className="m-0 grid list-none gap-1 p-0" data-testid="device-infra-warnings">
      {w.map((x) => (
        <li
          key={x}
          data-warning={x}
          className="inline-flex items-center gap-1.5 text-[13.5px] font-medium text-status-warning"
        >
          <AlertIcon size={14} />
          {ti(`s1.card.mark.${x}`)}
        </li>
      ))}
    </ul>
  );
}
