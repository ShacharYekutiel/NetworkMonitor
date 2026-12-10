// [help] Test helpers for the (i) help (HelpTip): turn it on, and check that every field of a form has one.
import type { ReactNode } from 'react';
import { expect } from 'vitest';
import i18n from '../i18n';

/**
 * The (i) help is always on (owner decision, 2026-12-10): this wrapper changes nothing and is kept so
 * the coverage tests say what they check.
 */
export function HelpOn({ children }: { children: ReactNode }) {
  return <>{children}</>;
}

/** `render(ui, { wrapper: HelpOn })` shortcut for a wrapper that already exists: nest it inside. */
export function withHelp(ui: ReactNode): ReactNode {
  return <HelpOn>{ui}</HelpOn>;
}

/**
 * Fields without help: a name (the field's id, name, data-testid, aria-label or label text) → the reason.
 * Only fields that are not settings: search boxes, table filters, row selections.
 */
export type HelpOptOut = Record<string, string>;

const FIELD_SELECTOR = [
  'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image])',
  'select',
  'textarea',
  '[role=switch]',
  // ARIA radios / checkboxes drawn with buttons (segmented choices): covered by their group's help
  '[role=radio]:not(input)',
  '[role=checkbox]:not(input)',
].join(',');

function helpTextOf(root: ParentNode, id: string): Element | null {
  const doc = (root as Node).ownerDocument ?? document;
  const el = doc.getElementById(id);
  return el && el.hasAttribute('data-help-text') ? el : null;
}

/** The help text element(s) describing `el` (its own describedby, or a HelpTip with fieldId = its id). */
function helpFor(el: Element): Element | null {
  const doc = el.ownerDocument;
  for (const id of (el.getAttribute('aria-describedby') ?? '').split(/\s+/).filter(Boolean)) {
    const h = helpTextOf(doc, id);
    if (h) return h;
  }
  if (el.id) {
    const btn = Array.from(doc.querySelectorAll('[data-help-for]')).find(
      (b) => b.getAttribute('data-help-for') === el.id,
    );
    if (btn) {
      const key = btn.getAttribute('data-helptip');
      const txt = Array.from(doc.querySelectorAll('[data-help-text]')).find(
        (x) => x.getAttribute('data-help-text') === key,
      );
      if (txt) return txt;
    }
  }
  return null;
}

function labelText(el: Element): string {
  const own = (el as HTMLInputElement).labels?.[0];
  if (own) {
    const c = own.cloneNode(true) as Element;
    c.querySelectorAll('[data-help-ui]').forEach((x) => x.remove());
    return (c.textContent ?? '').replace(/\s+/g, ' ').trim();
  }
  return '';
}

/** The names an opt-out entry may use for a field. */
function namesOf(el: Element): string[] {
  return [
    el.id,
    el.getAttribute('name'),
    el.getAttribute('data-testid'),
    el.getAttribute('aria-label'),
    el.getAttribute('placeholder'),
    labelText(el),
  ].filter((x): x is string => !!x);
}

function fieldName(el: Element): string {
  const n = namesOf(el);
  return `<${el.tagName.toLowerCase()}${el.getAttribute('type') ? ` type=${el.getAttribute('type')}` : ''}> ${n.length ? n.map((x) => JSON.stringify(x)).join(' / ') : '(no name)'}`;
}

/** The help of the field, of its radio siblings, or of its group (role=group / radiogroup, fieldset). */
function coveredBy(el: Element, container: Element): Element | null {
  const own = helpFor(el);
  if (own) return own;
  if (el instanceof HTMLInputElement && el.type === 'radio' && el.name) {
    for (const r of Array.from(
      container.querySelectorAll<HTMLInputElement>('input[type=radio]'),
    ).filter((x) => x.name === el.name)) {
      const h = helpFor(r);
      if (h) return h;
    }
  }
  let g = el.parentElement?.closest('[role=group],[role=radiogroup],fieldset');
  while (g && container.contains(g)) {
    const h = helpFor(g);
    if (h) return h;
    g = g.parentElement?.closest('[role=group],[role=radiogroup],fieldset');
  }
  return null;
}

/**
 * Every input / select / textarea / switch inside `container` has an (i) help with a text in the
 * catalog (render the form inside <HelpOn>), except the named opt-outs (each with a reason, each used).
 * Also checks that no help text contains the field's current value (help is catalog and metadata only).
 */
export function expectEveryFieldHasHelp(
  container: Element,
  opts: { optOut?: HelpOptOut } = {},
): { fields: number; covered: number } {
  const optOut = opts.optOut ?? {};
  for (const [k, why] of Object.entries(optOut))
    expect(why.trim(), `opt-out "${k}" needs a reason`).not.toBe('');
  const used = new Set<string>();
  const missing: string[] = [];
  const noText: string[] = [];
  const leaks: string[] = [];
  const fields = Array.from(container.querySelectorAll(FIELD_SELECTOR)).filter(
    (el) => !el.closest('[hidden],[aria-hidden="true"],[data-help-ui]'),
  );
  let covered = 0;
  for (const el of fields) {
    const opt = namesOf(el).find((n) => n in optOut);
    if (opt) {
      used.add(opt);
      continue;
    }
    const h = coveredBy(el, container);
    if (!h) {
      missing.push(fieldName(el));
      continue;
    }
    covered += 1;
    const text = h.textContent ?? '';
    if (h.hasAttribute('data-help-missing') || !text.trim())
      noText.push(`${fieldName(el)} → ${h.getAttribute('data-help-text')}`);
    const v = (el as HTMLInputElement).value;
    // a value in the rendered text that the catalog text itself does not hold (an example
    // like "eu-west-1" written in the catalog is not an interpolation)
    const key = h.getAttribute('data-help-text') ?? '';
    const raw = String(i18n.getResource(i18n.language, 'translation', key) ?? '');
    if (
      typeof v === 'string' &&
      v.trim().length >= 4 &&
      !/^[\d\s.,:-]+$/.test(v) &&
      text.includes(v.trim()) &&
      !raw.includes(v.trim())
    )
      leaks.push(`${fieldName(el)}: help text contains the field value`);
  }
  expect(missing, `fields without an (i) help:\n${missing.join('\n')}`).toEqual([]);
  expect(noText, `help keys without a catalog text:\n${noText.join('\n')}`).toEqual([]);
  expect(leaks, leaks.join('\n')).toEqual([]);
  const unused = Object.keys(optOut).filter((k) => !used.has(k));
  expect(unused, `opt-out entries that match no field: ${unused.join(', ')}`).toEqual([]);
  return { fields: fields.length, covered };
}
