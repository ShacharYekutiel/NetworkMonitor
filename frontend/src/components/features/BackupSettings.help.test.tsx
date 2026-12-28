// [help] Settings → Backups: every setting has its (i) help (ranges and defaults from SETTING_RANGES).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import type { Settings } from '../../api/types';
import { mockFetch, Wrap } from '../../test/v13';
import { expectEveryFieldHasHelp, HelpOn } from '../../test/help';
import { BackupSettingsTab } from './Phase3Settings';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[help] Settings → Backups', () => {
  it('time, 8 numbers, 3 switches', () => {
    mockFetch(() => undefined);
    const { container } = render(
      <Wrap>
        <HelpOn>
          <BackupSettingsTab
            settings={
              {
                feature_config_backup_enabled: true,
                config_backup_time: '02:47',
                config_backup_window_min: 60,
              } as unknown as Settings
            }
          />
        </HelpOn>
      </Wrap>,
    );
    const r = expectEveryFieldHasHelp(container, {
      optOut: {
        'Configuration backup': 'the feature switch of the tab; Settings › Features explains it',
      },
    });
    expect(r).toEqual({ fields: 13, covered: 12 });
    expect(screen.getByRole('button', { name: /^Help: Spread over/ })).toBeTruthy();
  });
});
