// Stale-closure race: the SIEM target dialog copies the target into its form in an effect when it
// opens. "Test" pressed right away must send the test message to that target, not to the
// previously edited one.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../../i18n';
import type { SiemTarget } from '../../api/types';
import { clickWhenReady, RaceProbe, settle, stubFetch, valueOf } from '../../test/mutationRace';
import { Wrap } from '../../test/v13';
import { TargetModal } from './SiemSettings';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const target = (id: string, name: string, host: string): SiemTarget => ({
  id,
  name,
  enabled: true,
  host,
  port: 6514,
  protocol: 'tls',
  tls_verify: true,
  kinds: ['syslog'],
  min_severity: 7,
  sources: [],
  include_unknown: true,
});

describe('SIEM target dialog', () => {
  it('Test right after opening a target tests that target', async () => {
    const calls = stubFetch((method, url) => {
      if (url.startsWith('/api/settings/public'))
        return { status: 200, body: { features: { siem_forwarding: true } } };
      if (method === 'POST' && url === '/api/ingest/forwarders/test')
        return { status: 200, body: { ok: true, message: 'sent' } };
      return undefined;
    });
    const a = target('a', 'old-siem', 'old-siem.example');
    const b = target('b', 'new-siem', 'new-siem.example');
    function Page() {
      const [open, setOpen] = useState<SiemTarget | null>(a);
      return (
        <>
          <button type="button" onClick={() => setOpen(b)}>
            edit-b
          </button>
          <TargetModal target={open} onClose={() => setOpen(null)} onSave={() => {}} />
        </>
      );
    }
    render(
      <Wrap>
        <RaceProbe>
          <Page />
        </RaceProbe>
      </Wrap>,
    );
    await screen.findByDisplayValue('old-siem.example');
    screen.getByRole('button', { name: i18n.t('common.cancel') }).click();
    await settle();
    const host = () => screen.queryByDisplayValue('new-siem.example');
    const test = () => screen.queryByRole('button', { name: i18n.t('siem.test') });
    const clicked = clickWhenReady(
      () => valueOf(host()) === 'new-siem.example' && !(test() as HTMLButtonElement)?.disabled,
      test,
    );
    screen.getByRole('button', { name: 'edit-b' }).click();
    await clicked;
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    const body = calls.find((c) => c.method === 'POST')!.body as { target: SiemTarget };
    expect(body.target.host).toBe('new-siem.example');
  });
});
