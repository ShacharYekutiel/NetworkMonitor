// [dash-D1] QA open item 5: the "taller than a wall screen" warnings in the editor are compact —
// with several screens one summary line (count in the text) and the per-screen warnings on demand
// (collapsed by default at phone width, open on wider screens); never dismissible; he + en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { KioskScreenRef } from '../../api/dashboards';
import { mkDefinition, mkWidget } from '../../test/dashFixtures';
import { stubViewport } from '../../test/dash';
import { KioskTallWarnings } from './KioskTallWarning';

const tall = mkDefinition([mkWidget('a', 'value', 0, 0, 12, 16)]); // 1008 px
const huge = mkDefinition([mkWidget('a', 'value', 0, 0, 12, 30)]);
const three: KioskScreenRef[] = [
  { id: 1, name: 'NOC left', display: 'fit', viewport: { w: 1920, h: 1080 } },
  { id: 2, name: 'NOC right', display: 'scroll', viewport: null },
  { id: 3, name: 'Lobby', display: 'fit', viewport: null },
];

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe('[dash-D1] editor: taller than a wall screen — compact', () => {
  it('phone width, several screens: one summary line with the count, collapsed; the button opens the details', () => {
    stubViewport(390);
    render(<KioskTallWarnings definition={tall} screens={three} />);
    const box = screen.getByTestId('dash-kiosk-tall');
    expect(screen.getByTestId('kiosk-tall-summary')).toHaveTextContent(
      'Taller than one screen on 3 wall screens that show it',
    );
    const toggle = screen.getByRole('button', { name: 'Details per screen' });
    expect(toggle).toBe(screen.getByTestId('dash-kiosk-tall-toggle'));
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    const list = screen.getByTestId('dash-kiosk-tall-list');
    expect(toggle.getAttribute('aria-controls')).toBe(list.id);
    expect(list).not.toBeVisible();
    // the per-screen warnings, unchanged, are in the list
    expect(
      within(list)
        .getAllByTestId('kiosk-tall')
        .map((x) => x.dataset.kind),
    ).toEqual(['fit', 'scroll', 'fit']);
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(list).toBeVisible();
    expect(within(list).getAllByTestId('kiosk-tall')[0]).toHaveTextContent(
      'Taller than one screen of “NOC left”',
    );
    // collapsing keeps the warning itself: not dismissible
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(box).toBeVisible();
    expect(within(box).getAllByRole('button')).toEqual([toggle]);
  });

  it('wide screen, several screens: the summary and the details open by default', () => {
    stubViewport(1280);
    render(<KioskTallWarnings definition={tall} screens={three} />);
    const toggle = screen.getByTestId('dash-kiosk-tall-toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('dash-kiosk-tall-list')).toBeVisible();
    expect(screen.getAllByTestId('kiosk-tall')).toHaveLength(3);
  });

  it('one screen: its warning as it is, no summary and no button', () => {
    stubViewport(390);
    render(<KioskTallWarnings definition={tall} screens={three.slice(0, 1)} />);
    const box = screen.getByTestId('dash-kiosk-tall');
    expect(screen.queryByTestId('kiosk-tall-summary')).toBeNull();
    expect(within(box).queryByRole('button')).toBeNull();
    expect(screen.getByTestId('kiosk-tall')).toBeVisible();
  });

  it('the summary says how many are too tall to fit legibly; Hebrew', async () => {
    stubViewport(390);
    const { rerender } = render(<KioskTallWarnings definition={huge} screens={three} />);
    expect(screen.getByTestId('kiosk-tall-summary')).toHaveTextContent(
      'Too tall to fit legibly on 2 of them.',
    );
    await act(async () => {
      await i18n.changeLanguage('he');
    });
    rerender(<KioskTallWarnings definition={huge} screens={three} />);
    const sum = screen.getByTestId('kiosk-tall-summary');
    expect(sum).toHaveTextContent('גבוה ממסך אחד ב-3 מסכי קיר שמציגים אותו');
    expect(sum).toHaveTextContent('גבוה מדי כדי להיכנס בצורה קריאה ל-2 מהם.');
    expect(screen.getByRole('button', { name: 'פירוט לפי מסך' })).toHaveAttribute(
      'aria-expanded',
      'false',
    );
  });

  it('nothing when it fits on every screen', () => {
    stubViewport(390);
    const { container } = render(
      <KioskTallWarnings
        definition={mkDefinition([mkWidget('a', 'value', 0, 0, 12, 4)])}
        screens={three}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
