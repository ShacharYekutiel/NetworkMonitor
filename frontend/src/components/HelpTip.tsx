// [help] The (i) help next to a setting (backlog 1.9.1 § 2, infra-pending-owner § 65): one product-wide
// component shared by the network / ops and the infra lines.
//
//   <HelpTip helpKey="help.<area>.<field>" fieldId="<input id>" />
//
// - An (i) button next to the setting's label; the text shows in a popover. No hint line under the field.
// - Opens on click / tap and on Enter / Space (focus stays on the button); closes on Esc (focus back on the
//   button), on an outside click and when focus leaves it.
// - Button: aria-label "Help: <field label>" (the `label` prop, else the text of the field's <label>, else
//   its aria-label), aria-expanded, aria-controls → the popover.
// - Popover: role="tooltip" for plain text, role="dialog" when the text holds links (`[text](/path)` or
//   `[text](https://…)`; Tab from the button moves into it). Fixed in <body>, placed by `floating.ts`
//   (RTL-aware, kept inside the viewport at any width, 390 px included).
// - The field (the element with id = fieldId) gets aria-describedby → a hidden copy of the text (in <body>,
//   outside the form), merged with its own describedby and removed on unmount: screen readers read it
//   without any hover.
// - Placeholders `{{default}}` / `{{min}}` / `{{max}}` come from lib/helpValues (the form's own constants)
//   merged with the `values` prop — never from a field value.
// - Always on (owner decision, 2026-12-10). The button carries `data-helptip="<helpKey>"`: a stable marker
//   for tests and for the e2e page comparisons (tests/e2e/lib/dash.ts HELP_ADDITIONS).
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type FocusEvent,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { InfoIcon } from './icons';
import { useFloatingPlacement } from './floating';
import { helpValues, type HelpValues } from '../lib/helpValues';

export type { HelpValues } from '../lib/helpValues';

/**
 * An id for a field that gets a HelpTip: `own` (the id the field already has) when given, else a stable
 * generated one.
 */
export function useHelpFieldId(own?: string): string {
  // not useId: an extra useId would renumber every later React id of the screen
  const auto = useRef<string | null>(null);
  if (own) return own;
  auto.current ??= `help-field-${++fieldSeq}`;
  return auto.current;
}
let fieldSeq = 0;

/** Width of the popover, px (less on a narrow screen: never wider than the viewport less 2 × 8 px). */
export const HELP_POP_WIDTH = 288;

type Part = string | { text: string; href: string };
const LINK_RE = /\[([^\]]+)\]\(([^)\s]+)\)/g;
/** Only app paths and https links become links; anything else stays text. */
const SAFE_HREF = /^(\/(?!\/)|https:\/\/)/;

/** A help text split into text and links (`[text](href)`). */
export function parseHelpText(s: string): Part[] {
  const out: Part[] = [];
  let at = 0;
  for (const m of s.matchAll(LINK_RE)) {
    const [whole, text, href] = m;
    const i = m.index ?? 0;
    if (i > at) out.push(s.slice(at, i));
    out.push(SAFE_HREF.test(href) ? { text, href } : text);
    at = i + whole.length;
  }
  if (at < s.length) out.push(s.slice(at));
  return out;
}

/** The text of a field's label: `<label for=id>`, a wrapping label, aria-label or aria-labelledby. */
export function fieldLabelText(fieldId: string): string {
  if (typeof document === 'undefined' || !fieldId) return '';
  const el = document.getElementById(fieldId);
  const clean = (n: Element) => {
    const c = n.cloneNode(true) as Element;
    c.querySelectorAll('[data-help-ui]').forEach((x) => x.remove());
    return (c.textContent ?? '')
      .replace(/\s+/g, ' ')
      .trim()
      .replace(/\s*\*$/, '');
  };
  const byFor = Array.from(document.getElementsByTagName('label')).find(
    (l) => l.htmlFor === fieldId,
  );
  if (byFor) return clean(byFor);
  const own = el && 'labels' in el ? (el as HTMLInputElement).labels?.[0] : undefined;
  if (own) return clean(own);
  const aria = el?.getAttribute('aria-label');
  if (aria) return aria.trim();
  const ids = el?.getAttribute('aria-labelledby')?.split(/\s+/).filter(Boolean) ?? [];
  return ids
    .map((i) => document.getElementById(i))
    .filter((x): x is HTMLElement => !!x)
    .map(clean)
    .join(' ')
    .trim();
}

function addToken(el: Element, attr: string, token: string) {
  const list = (el.getAttribute(attr) ?? '').split(/\s+/).filter(Boolean);
  if (!list.includes(token)) el.setAttribute(attr, [...list, token].join(' '));
}
function removeToken(el: Element, attr: string, token: string) {
  const list = (el.getAttribute(attr) ?? '').split(/\s+/).filter((x) => x && x !== token);
  if (list.length) el.setAttribute(attr, list.join(' '));
  else el.removeAttribute(attr);
}

export type HelpTipProps = {
  /** `help.<area>.<field>` in the he / en catalogs */
  helpKey: string;
  /** id of the field this explains (gets aria-describedby → the text) */
  fieldId: string;
  /** the field's label for the button's name (default: read from the field's <label>) */
  label?: string;
  /** placeholder values on top of lib/helpValues — catalog / metadata only, never a field value */
  values?: HelpValues;
  className?: string;
};

export function HelpTip({ helpKey, fieldId, label, values, className }: HelpTipProps) {
  const { t, i18n } = useTranslation();
  const uid = useId();
  const popId = `help-pop-${uid}`;
  const descId = `help-desc-${uid}`;
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const [derived, setDerived] = useState('');

  const nf = new Intl.NumberFormat(i18n.language);
  const vals = Object.fromEntries(
    Object.entries({ ...helpValues(helpKey), ...values }).map(([k, v]) => [
      k,
      typeof v === 'number' ? nf.format(v) : v,
    ]),
  );
  const missing = !i18n.exists(helpKey);
  const text = missing ? '' : t(helpKey, { ...vals, interpolation: { escapeValue: false } });
  const parts = parseHelpText(text);
  const hasLinks = parts.some((p) => typeof p !== 'string');
  const plain = parts.map((p) => (typeof p === 'string' ? p : p.text)).join('');

  // the field's label, read after the commit (also after a language switch)
  useLayoutEffect(() => {
    if (label === undefined) setDerived(fieldLabelText(fieldId));
  }, [label, fieldId, i18n.language]);
  const name = label ?? derived;
  const aria = name ? t('help.ui.button', { label: name }) : t('help.ui.buttonBare');

  // aria-describedby on the field: added on every commit (the field may mount after this tip), moved
  // when the field changes, removed on unmount
  const attached = useRef<Element | null>(null);
  useLayoutEffect(() => {
    const el = document.getElementById(fieldId);
    if (attached.current && attached.current !== el)
      removeToken(attached.current, 'aria-describedby', descId);
    if (el) addToken(el, 'aria-describedby', descId);
    attached.current = el;
  });
  useEffect(
    () => () => {
      if (attached.current) removeToken(attached.current, 'aria-describedby', descId);
      attached.current = null;
    },
    [descId],
  );

  const style = useFloatingPlacement(open, btn, pop, {
    maxHeight: 320,
    minWidth: HELP_POP_WIDTH,
    onAway: () => setOpen(false),
  });

  // an outside click (or tap) closes it
  useEffect(() => {
    if (!open) return;
    const onDown = (e: Event) => {
      const n = e.target as Node;
      if (btn.current?.contains(n) || pop.current?.contains(n)) return;
      setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('touchstart', onDown);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('touchstart', onDown);
    };
  }, [open]);

  const toggle = () => {
    setOpen((o) => !o);
    btn.current?.focus(); // focus stays on (or comes to) the button
  };
  const close = () => {
    setOpen(false);
    btn.current?.focus();
  };
  const links = () => Array.from(pop.current?.querySelectorAll<HTMLElement>('a[href]') ?? []);

  const onBtnKey = (e: KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      // handled here (the native click of the key is prevented): one toggle per key press
      e.preventDefault();
      e.stopPropagation();
      toggle();
    } else if (e.key === 'Escape' && open) {
      e.preventDefault();
      e.stopPropagation(); // a dialog around the field stays open
      close();
    } else if (e.key === 'Tab' && !e.shiftKey && open && hasLinks) {
      const first = links()[0];
      if (first) {
        e.preventDefault();
        e.stopPropagation();
        first.focus();
      }
    }
  };
  const onPopKey = (e: KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      close();
      return;
    }
    if (e.key !== 'Tab') return;
    const all = links();
    const i = all.indexOf(document.activeElement as HTMLElement);
    if ((e.shiftKey && i <= 0) || (!e.shiftKey && i === all.length - 1)) {
      e.preventDefault();
      e.stopPropagation();
      if (e.shiftKey) btn.current?.focus();
      else close();
    }
  };
  // focus leaving both the button and the popover closes it
  const onBlur = (e: FocusEvent) => {
    const next = e.relatedTarget as Node | null;
    if (next && (btn.current?.contains(next) || pop.current?.contains(next))) return;
    if (next) setOpen(false);
  };

  return (
    <>
      <button
        ref={btn}
        type="button"
        data-help-ui=""
        data-helptip={helpKey}
        data-help-for={fieldId}
        aria-label={aria}
        aria-expanded={open}
        aria-controls={popId}
        onClick={toggle}
        onKeyDown={onBtnKey}
        onKeyUp={(e) => {
          if (e.key === ' ') e.preventDefault();
        }}
        onBlur={onBlur}
        className={[
          "relative inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full align-middle text-ink-subtle transition-colors before:absolute before:-inset-2 before:content-[''] hover:bg-chip hover:text-ink focus:outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-focus",
          open ? 'bg-chip text-ink' : '',
          className ?? '',
        ].join(' ')}
      >
        <InfoIcon size={15} />
      </button>
      {/* the text for aria-describedby: `hidden` and kept in <body>, outside the form, so it is never part
          of a form's or a card's text (screen readers still read it as the field's description) */}
      {createPortal(
        <span
          id={descId}
          hidden
          data-help-ui=""
          data-help-text={helpKey}
          data-help-missing={missing ? '' : undefined}
        >
          {plain}
        </span>,
        document.body,
      )}
      {open &&
        createPortal(
          <div
            ref={pop}
            id={popId}
            role={hasLinks ? 'dialog' : 'tooltip'}
            aria-label={hasLinks ? aria : undefined}
            tabIndex={-1}
            data-help-ui=""
            data-testid="help-pop"
            style={style}
            onKeyDown={onPopKey}
            onBlur={onBlur}
            className="z-[60] max-w-[calc(100vw-16px)] overflow-y-auto whitespace-normal break-words rounded-[14px] bg-surface p-3 text-start text-[13px] font-normal leading-snug text-ink shadow-[0_18px_60px_rgba(0,0,0,0.18),0_0_0_1px_var(--border)] focus:outline-none motion-safe:animate-[nm-pop-in_.2s_cubic-bezier(.32,.72,0,1)]"
          >
            {parts.map((p, i) =>
              typeof p === 'string' ? (
                <span key={i}>{p}</span>
              ) : (
                <a
                  key={i}
                  href={p.href}
                  {...(p.href.startsWith('https://')
                    ? { target: '_blank', rel: 'noopener noreferrer' }
                    : {})}
                  className="font-medium text-accent-ink underline"
                >
                  {p.text}
                </a>
              ),
            )}
          </div>,
          document.body,
        )}
    </>
  );
}

/** A field's label with its (i) next to it (for forms that do not use <Field>). */
export function LabelWithHelp({
  children,
  helpKey,
  fieldId,
  values,
  className,
}: {
  children: ReactNode;
  helpKey: string;
  fieldId: string | undefined;
  values?: HelpValues;
  className?: string;
}) {
  if (!fieldId) return <>{children}</>;
  return (
    <span className={className ?? 'inline-flex items-center gap-1'}>
      {children}
      <HelpTip helpKey={helpKey} fieldId={fieldId} values={values} />
    </span>
  );
}
