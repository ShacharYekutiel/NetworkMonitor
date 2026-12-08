// A render error in one settings card stays in that card (en / he message, retry); the rest of the page
// keeps working. Owner defect on release-infra bef8545: one card's crash blanked the whole page.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../i18n';
import { SectionBoundary } from './SectionBoundary';

let explode = true;
function Bomb() {
  if (explode) throw new TypeError("Cannot read properties of undefined (reading 'trim')");
  return <p data-testid="bomb-ok">recovered</p>;
}

function PageWithCards({ tab = 'a' }: { tab?: string }) {
  const [n, setN] = useState(0);
  return (
    <div>
      <SectionBoundary name="first" resetKey={tab}>
        <Bomb />
      </SectionBoundary>
      <SectionBoundary name="second" resetKey={tab}>
        <button type="button" data-testid="other-card" onClick={() => setN(n + 1)}>
          clicked {n}
        </button>
      </SectionBoundary>
    </div>
  );
}

beforeEach(() => {
  explode = true;
  vi.spyOn(console, 'error').mockImplementation(() => {});
});
afterEach(async () => {
  vi.restoreAllMocks();
  await i18n.changeLanguage('en');
});

describe('SectionBoundary', () => {
  it('a throwing card shows a contained message; the other card stays usable', () => {
    render(<PageWithCards />);
    const err = screen.getByTestId('section-error');
    expect(err.textContent).toContain('This section could not be shown');
    expect(err.textContent).toContain(
      "TypeError: Cannot read properties of undefined (reading 'trim')",
    );
    fireEvent.click(screen.getByTestId('other-card'));
    expect(screen.getByTestId('other-card').textContent).toBe('clicked 1');
    expect(screen.getAllByTestId('section-error')).toHaveLength(1);
    // the error is still reported (console), not swallowed
    expect(
      (console.error as unknown as { mock: { calls: unknown[][] } }).mock.calls.some((c) =>
        String(c[0]).includes('[SectionBoundary] first'),
      ),
    ).toBe(true);
  });

  it('Hebrew message', async () => {
    await i18n.changeLanguage('he');
    render(<PageWithCards />);
    const err = screen.getByTestId('section-error');
    expect(err.textContent).toContain('לא ניתן להציג את החלק הזה');
    expect(screen.getByTestId('section-error-retry').textContent).toBe('נסו שוב');
  });

  it('"Try again" renders the card again; a resetKey change clears the error', () => {
    const v = render(<PageWithCards />);
    explode = false;
    fireEvent.click(screen.getByTestId('section-error-retry'));
    expect(screen.getByTestId('bomb-ok')).toBeTruthy();
    explode = true;
    v.rerender(<PageWithCards tab="b" />);
    expect(screen.getByTestId('section-error')).toBeTruthy();
    explode = false;
    v.rerender(<PageWithCards tab="c" />);
    expect(screen.queryByTestId('section-error')).toBeNull();
    expect(screen.getByTestId('bomb-ok')).toBeTruthy();
  });
});
