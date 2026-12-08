import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../i18n';
import { LiveResyncContext, WsStateContext } from '../hooks/live';
import type { WsState } from '../api/ws';
import { ConnectionIndicator } from './Controls';

function show(state: WsState, catchingUp: boolean) {
  return render(
    <WsStateContext.Provider value={state}>
      <LiveResyncContext.Provider value={catchingUp}>
        <ConnectionIndicator />
      </LiveResyncContext.Provider>
    </WsStateContext.Provider>,
  );
}

describe('[ws-burst] connection indicator', () => {
  it('shows "catching up" while the client refetches after a resync', async () => {
    await i18n.changeLanguage('en');
    const { unmount } = show('open', true);
    expect(screen.getByTestId('ws-indicator')).toHaveTextContent('Catching up…');
    expect(screen.getByTestId('ws-indicator').querySelector('.bg-status-warning')).not.toBeNull();
    unmount();
    show('open', false);
    expect(screen.getByTestId('ws-indicator')).toHaveTextContent(i18n.t('live.open'));
  });

  it('a closed socket is shown as offline, whatever the resync state', async () => {
    await i18n.changeLanguage('en');
    show('closed', true);
    expect(screen.getByTestId('ws-indicator')).toHaveTextContent(i18n.t('live.closed'));
  });
});
