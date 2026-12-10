// [help] The maintenance window form: every field has its (i) help (one-time and weekly, each scope).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import i18n from '../i18n';
import { mockFetch, Wrap } from '../test/v13';
import { expectEveryFieldHasHelp, HelpOn } from '../test/help';
import { MaintenanceWindowModal } from './Maintenance';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[help] maintenance window form', () => {
  it('one-time for a group, then weekly for a device', () => {
    mockFetch(() => undefined);
    render(
      <Wrap>
        <HelpOn>
          <MaintenanceWindowModal open onClose={() => undefined} />
        </HelpOn>
      </Wrap>,
    );
    const dialog = screen.getByRole('dialog');
    fireEvent.click(within(dialog).getByLabelText('Group'));
    // name, enabled, 3 scopes, group, starts, ends, comment
    expect(expectEveryFieldHasHelp(dialog)).toEqual({ fields: 9, covered: 9 });
    fireEvent.click(within(dialog).getByLabelText('Device'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Weekly' }));
    // name, enabled, 3 scopes, device, start time, duration, comment
    expect(expectEveryFieldHasHelp(dialog)).toEqual({ fields: 9, covered: 9 });
    expect(within(dialog).getByRole('spinbutton')).toHaveAccessibleDescription(/1–10,080/);
  });
});
