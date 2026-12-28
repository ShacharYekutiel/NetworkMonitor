// [help] HelpTip (always on): keyboard, Esc, outside click, aria wiring, links, RTL, 390 px.
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import i18n from '../i18n';
import { fieldLabelText, HelpTip, HELP_POP_WIDTH, parseHelpText } from './HelpTip';
import { Checkbox, Field, FieldGroup, Input, Modal, Switch } from './ui';
import { placeFloating } from './floating';
import { registerHelpValues } from '../lib/helpValues';
import { expectEveryFieldHasHelp, HelpOn } from '../test/help';

const TEXTS = {
  en: {
    plain: 'How often it runs. Default {{default}}, {{min}}–{{max}} s.',
    linked: 'See [the guide](/settings?tab=general) or [docs](https://example.org/x).',
    other: 'Another field.',
  },
  he: {
    plain: 'כל כמה זמן זה רץ. ברירת מחדל {{default}}, {{min}}–{{max}} שניות.',
    linked: 'ראו [המדריך](/settings?tab=general) או [תיעוד](https://example.org/x).',
    other: 'שדה אחר.',
  },
};

beforeAll(() => {
  for (const lang of ['en', 'he'] as const)
    i18n.addResourceBundle(lang, 'translation', { help: { zzTest: TEXTS[lang] } }, true, true);
  registerHelpValues({
    'help.zzTest.plain': () => ({ default: 60, min: 10, max: 86400 }),
  });
});
afterEach(async () => {
  await i18n.changeLanguage('en');
  document.documentElement.dir = '';
  vi.restoreAllMocks();
});
afterAll(async () => {
  await i18n.changeLanguage('en');
});

function Form({ describedBy }: { describedBy?: string }) {
  return (
    <div>
      <label htmlFor="iv">Interval</label>
      <HelpTip helpKey="help.zzTest.plain" fieldId="iv" />
      <input id="iv" defaultValue="30" aria-describedby={describedBy} />
      <span id="own">own hint</span>
    </div>
  );
}

describe('HelpTip', () => {
  it('button: aria-label from the field label, aria-expanded, aria-controls; describedby merged', () => {
    render(<Form describedBy="own" />, { wrapper: HelpOn });
    const btn = screen.getByRole('button', { name: 'Help: Interval' });
    expect(btn).toHaveAttribute('aria-expanded', 'false');
    // the stable marker of tests and of the e2e page comparisons
    expect(btn).toHaveAttribute('data-helptip', 'help.zzTest.plain');
    const field = screen.getByLabelText('Interval');
    const ids = field.getAttribute('aria-describedby')!.split(' ');
    expect(ids[0]).toBe('own');
    expect(ids).toHaveLength(2);
    // screen readers get the text without opening anything (placeholders from the registry)
    expect(field).toHaveAccessibleDescription(
      'own hint How often it runs. Default 60, 10–86,400 s.',
    );
    // exact getByLabelText of the field label still finds only the field
    expect(screen.getAllByLabelText('Interval')).toHaveLength(1);
    fireEvent.click(btn);
    expect(btn).toHaveAttribute('aria-expanded', 'true');
    const pop = screen.getByRole('tooltip');
    expect(btn.getAttribute('aria-controls')).toBe(pop.id);
    expect(pop).toHaveTextContent('Default 60, 10–86,400 s.');
    // the field value (30) is never in the text
    expect(pop.textContent).not.toContain('30');
  });

  it('removes its describedby token on unmount, keeping the field’s own', () => {
    function Toggle({ show }: { show: boolean }) {
      return (
        <div>
          <label htmlFor="f2">Port</label>
          {show && <HelpTip helpKey="help.zzTest.other" fieldId="f2" />}
          <input id="f2" aria-describedby="own2" />
          <span id="own2">x</span>
        </div>
      );
    }
    const r = render(<Toggle show />, { wrapper: HelpOn });
    expect(screen.getByLabelText('Port').getAttribute('aria-describedby')).toMatch(/^own2 \S+$/);
    r.rerender(<Toggle show={false} />);
    expect(screen.getByLabelText('Port').getAttribute('aria-describedby')).toBe('own2');
  });

  it('keyboard: Enter and Space toggle, focus stays on the button; Esc closes and refocuses', () => {
    render(<Form />, { wrapper: HelpOn });
    const btn = screen.getByRole('button', { name: 'Help: Interval' });
    fireEvent.keyDown(btn, { key: 'Enter' });
    expect(screen.getByRole('tooltip')).toBeInTheDocument();
    expect(document.activeElement).toBe(btn);
    fireEvent.keyDown(btn, { key: 'Escape' });
    expect(screen.queryByRole('tooltip')).toBeNull();
    expect(document.activeElement).toBe(btn);
    fireEvent.keyDown(btn, { key: ' ' });
    expect(screen.getByRole('tooltip')).toBeInTheDocument();
    fireEvent.keyDown(btn, { key: ' ' });
    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('closes on an outside click, not on a click inside the popover', () => {
    render(
      <div>
        <Form />
        <p>elsewhere</p>
      </div>,
      { wrapper: HelpOn },
    );
    fireEvent.click(screen.getByRole('button', { name: 'Help: Interval' }));
    fireEvent.mouseDown(screen.getByRole('tooltip'));
    expect(screen.getByRole('tooltip')).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByText('elsewhere'));
    expect(screen.queryByRole('tooltip')).toBeNull();
  });

  it('Esc inside a dialog closes only the help, not the dialog', () => {
    const onClose = vi.fn();
    render(
      <Modal open title="Edit" onClose={onClose}>
        <Field label="Interval" help="help.zzTest.plain">
          <Input defaultValue="" />
        </Field>
      </Modal>,
      { wrapper: HelpOn },
    );
    const btn = screen.getByRole('button', { name: 'Help: Interval' });
    fireEvent.click(btn);
    fireEvent.keyDown(btn, { key: 'Escape' });
    expect(screen.queryByRole('tooltip')).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
    // with the help closed, Esc closes the dialog as before
    fireEvent.keyDown(btn, { key: 'Escape' });
    expect(onClose).toHaveBeenCalled();
  });

  it('text with links: role=dialog, safe links only, Tab moves into it and back out', () => {
    expect(parseHelpText('a [x](/p) b [y](javascript:void) [z](https://e.org)')).toEqual([
      'a ',
      { text: 'x', href: '/p' },
      ' b ',
      'y',
      ' ',
      { text: 'z', href: 'https://e.org' },
    ]);
    render(
      <div>
        <label htmlFor="g">Guide</label>
        <HelpTip helpKey="help.zzTest.linked" fieldId="g" />
        <input id="g" />
      </div>,
      { wrapper: HelpOn },
    );
    const btn = screen.getByRole('button', { name: 'Help: Guide' });
    fireEvent.click(btn);
    const dlg = screen.getByRole('dialog', { name: 'Help: Guide' });
    const [a1, a2] = Array.from(dlg.querySelectorAll('a'));
    expect(a1).toHaveAttribute('href', '/settings?tab=general');
    expect(a2).toHaveAttribute('rel', 'noopener noreferrer');
    fireEvent.keyDown(btn, { key: 'Tab' });
    expect(document.activeElement).toBe(a1);
    fireEvent.keyDown(a1, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(btn);
    a2.focus();
    fireEvent.keyDown(a2, { key: 'Tab' });
    expect(document.activeElement).toBe(btn);
    expect(screen.queryByRole('dialog')).toBeNull();
    // the describedby copy holds the plain text
    expect(screen.getByLabelText('Guide')).toHaveAccessibleDescription('See the guide or docs.');
  });

  it('Hebrew: name and text in Hebrew, the label prop wins over the <label>', async () => {
    await act(() => i18n.changeLanguage('he'));
    render(
      <div dir="rtl">
        <label htmlFor="h">מרווח</label>
        <HelpTip helpKey="help.zzTest.plain" fieldId="h" label="תווית" />
        <input id="h" />
      </div>,
      { wrapper: HelpOn },
    );
    fireEvent.click(screen.getByRole('button', { name: 'עזרה: תווית' }));
    expect(screen.getByRole('tooltip')).toHaveTextContent('ברירת מחדל 60');
  });

  it('Field / Checkbox / Switch / FieldGroup with `help` while ON: wired and counted by the helper', () => {
    const { container } = render(
      <form>
        <Field label="Name" required help="help.zzTest.other">
          <Input defaultValue="" />
        </Field>
        <FieldGroup label="Days" help="help.zzTest.other">
          <label>
            <input type="checkbox" /> Mon
          </label>
        </FieldGroup>
        <Checkbox label="On" checked={false} onChange={() => {}} help="help.zzTest.other" />
        <Switch label="Live" checked={false} onChange={() => {}} help="help.zzTest.other" />
        <input type="search" aria-label="Filter rows" />
      </form>,
      { wrapper: HelpOn },
    );
    // the field keeps its label (getByLabel of "Name" still finds the field, and only it)
    expect(screen.getByLabelText(/^Name/)).toBe(container.querySelector('input'));
    expect(screen.getByRole('button', { name: 'Help: Name' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Help: On' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Help: Live' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Help: Days' })).toBeInTheDocument();
    const r = expectEveryFieldHasHelp(container, {
      optOut: { 'Filter rows': 'a table filter, not a setting' },
    });
    expect(r).toEqual({ fields: 5, covered: 4 });
  });

  it('the coverage helper fails on a field without help, on an unused opt-out, on a missing key', () => {
    const a = render(
      <div>
        <input aria-label="Lonely" />
      </div>,
      { wrapper: HelpOn },
    );
    expect(() => expectEveryFieldHasHelp(a.container)).toThrow(/Lonely/);
    expect(() =>
      expectEveryFieldHasHelp(a.container, { optOut: { Lonely: 'x', Ghost: 'y' } }),
    ).toThrow(/Ghost/);
    expect(() => expectEveryFieldHasHelp(a.container, { optOut: { Lonely: ' ' } })).toThrow(
      /reason/,
    );
    const b = render(
      <Field label="Missing" help="help.zzTest.nope">
        <Input defaultValue="" />
      </Field>,
      { wrapper: HelpOn },
    );
    expect(() => expectEveryFieldHasHelp(b.container)).toThrow(/help\.zzTest\.nope/);
  });

  it('the coverage helper fails when a help text holds the field’s value', () => {
    const c = render(
      <div>
        <label htmlFor="v">Community</label>
        <HelpTip helpKey="help.zzTest.plain" fieldId="v" values={{ default: 'leaky-value' }} />
        <input id="v" defaultValue="leaky-value" />
      </div>,
      { wrapper: HelpOn },
    );
    expect(() => expectEveryFieldHasHelp(c.container)).toThrow(/contains the field value/);
  });

  it('fieldLabelText: label[for], wrapping label (without the help UI), aria-label, a trailing *', () => {
    document.body.innerHTML = `
      <label for="a">Alpha *</label><input id="a">
      <label>Beta <input id="b"><span data-help-ui>Help: Beta</span></label>
      <input id="c" aria-label="Gamma">
      <span id="dl">Delta</span><input id="d" aria-labelledby="dl">`;
    expect(fieldLabelText('a')).toBe('Alpha');
    expect(fieldLabelText('b')).toBe('Beta');
    expect(fieldLabelText('c')).toBe('Gamma');
    expect(fieldLabelText('d')).toBe('Delta');
    document.body.innerHTML = '';
  });
});

describe('placement at 390 px (RTL-aware, inside the viewport)', () => {
  const view = { width: 390, height: 800 };
  for (const rtl of [false, true]) {
    it(`${rtl ? 'RTL' : 'LTR'}: the popover stays within [8, 382] wherever the (i) sits`, () => {
      for (const left of [0, 20, 180, 360, 370]) {
        const a = { left, right: left + 20, top: 100, bottom: 120, width: 20 };
        const p = placeFloating(a, { height: 120 }, view, {
          rtl,
          maxHeight: 320,
          minWidth: HELP_POP_WIDTH,
        });
        expect(p.left).toBeGreaterThanOrEqual(8);
        expect(p.left + p.width).toBeLessThanOrEqual(382);
        expect(p.width).toBe(HELP_POP_WIDTH);
      }
      // a viewport narrower than the popover: as wide as the viewport less 2 × 8 px
      const p = placeFloating(
        { left: 100, right: 120, top: 10, bottom: 30, width: 20 },
        { height: 50 },
        { width: 280, height: 600 },
        { rtl, maxHeight: 320, minWidth: HELP_POP_WIDTH },
      );
      expect(p).toMatchObject({ left: 8, width: 264 });
    });
  }

  it('RTL: starts at the button’s right edge (inline start) when it fits', () => {
    const a = { left: 340, right: 360, top: 100, bottom: 120, width: 20 };
    const p = placeFloating(a, { height: 100 }, view, {
      rtl: true,
      maxHeight: 320,
      minWidth: HELP_POP_WIDTH,
    });
    expect(p.left + p.width).toBe(360);
  });

  it('the open popover carries the viewport cap class and the fixed style', () => {
    render(<Form />, { wrapper: HelpOn });
    fireEvent.click(screen.getByRole('button', { name: 'Help: Interval' }));
    const pop = screen.getByRole('tooltip');
    expect(pop.className).toContain('max-w-[calc(100vw-16px)]');
    expect(pop.style.position).toBe('fixed');
    expect(pop.parentElement).toBe(document.body);
  });
});
