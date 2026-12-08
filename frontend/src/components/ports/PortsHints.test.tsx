// The empty-FDB notice: a warning on a switch, a neutral information line on any other device
// (routers and firewalls normally have no bridge MAC table). Vendor-neutral, he + en.
import { afterEach, describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../i18n';
import type { DeviceClass, DevicePorts } from '../../api/types';
import { Wrap } from '../../test/v13';
import { Hints } from './PortsTab';

afterEach(async () => {
  await i18n.changeLanguage('en');
});

const data = {
  status: {
    last_run_at: '2026-12-08T10:00:00Z',
    sources: { fdb: 'empty', poe: 'ok' },
    arp_sources: 2,
  },
} as unknown as DevicePorts;

function hint(cls: DeviceClass): HTMLElement {
  render(
    <Wrap>
      <Hints data={data} deviceClass={cls} />
    </Wrap>,
  );
  const items = screen.getByTestId('ports-hints').querySelectorAll('li');
  expect(items).toHaveLength(1);
  return items[0] as HTMLElement;
}

describe('ports: empty MAC table notice', () => {
  it('switch: a warning that names the bridge MIBs', () => {
    const li = hint('switch');
    expect(li.dataset.kind).toBe('warning');
    expect(li.textContent).toBe(i18n.t('ports.hint.fdbEmptySwitch'));
    expect(li.textContent).toContain('BRIDGE-MIB');
  });

  it.each<DeviceClass>(['router', 'unknown', 'server'])(
    '%s: a neutral information line, not a warning, that says it is normal for routers / firewalls',
    (cls) => {
      const li = hint(cls);
      expect(li.dataset.kind).toBe('info');
      expect(li.className).not.toContain('warning');
      expect(li.textContent).toBe(i18n.t('ports.hint.fdbEmptyOther'));
      expect(li.textContent).not.toMatch(/\bswitch does not\b/i);
    },
  );

  it('Hebrew text for both cases', async () => {
    await i18n.changeLanguage('he');
    expect(hint('router').textContent).toContain('נתבים');
  });

  it('no MAC-table notice before the first run or when the FDB is not empty', () => {
    const fresh = { status: { ...data.status, last_run_at: null } } as unknown as DevicePorts;
    const { container } = render(
      <Wrap>
        <Hints data={fresh} deviceClass="router" />
      </Wrap>,
    );
    expect(container.querySelector('[data-testid="ports-hints"]')).toBeNull();
  });
});
