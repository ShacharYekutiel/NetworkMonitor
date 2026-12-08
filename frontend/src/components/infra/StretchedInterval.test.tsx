// [infra-F0] b4e65eb: a stretched binding-sensor interval is shown, never silent.
import { afterEach, describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import { StretchedInterval, stretchedOf } from './StretchedInterval';

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('[infra-F0] stretched interval', () => {
  it('only a number above the interval counts', () => {
    expect(stretchedOf({ interval_s: 60 })).toBeNull(); // network sensor / older server
    expect(stretchedOf({ interval_s: 60, stretched_interval_s: null } as never)).toBeNull();
    expect(stretchedOf({ interval_s: 60, stretched_interval_s: 60 } as never)).toBeNull();
    expect(stretchedOf({ interval_s: 60, stretched_interval_s: 120 } as never)).toBe(120);
  });

  it('en and he wording with a glyph; nothing when not stretched', async () => {
    const { unmount } = render(
      <StretchedInterval sensor={{ interval_s: 60, stretched_interval_s: 120 } as never} />,
    );
    const el = screen.getByTestId('sensor-stretched');
    expect(el.textContent).toBe('stretched to 120 s while the system is loaded');
    expect(el.querySelector('svg')).not.toBeNull();
    unmount();
    await i18n.changeLanguage('he');
    const r = render(
      <StretchedInterval sensor={{ interval_s: 60, stretched_interval_s: 240 } as never} />,
    );
    expect(screen.getByTestId('sensor-stretched').textContent).toBe(
      'מוארך ל-240 שניות כל עוד המערכת עמוסה',
    );
    r.unmount();
    render(<StretchedInterval sensor={{ interval_s: 60 }} />);
    expect(screen.queryByTestId('sensor-stretched')).toBeNull();
  });
});
