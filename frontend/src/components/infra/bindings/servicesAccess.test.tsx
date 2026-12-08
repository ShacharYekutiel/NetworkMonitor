// owner (Server 2025, a dedicated non-admin account): the Service Control Manager refuses the
// service list. The bind block says the services set could not be read (never "nothing found"),
// and the privilege report warns up front (`services_denied`; `services_start_mode_unknown: <name>`
// for services listed without a start mode), en / he.
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { WinrmPreview } from '../../../api/infraServers';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { DashWrap } from '../../../test/dash';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { initialWinrmChoice, WinrmBindBlock } from './WinrmBindBlock';

const report = (notes: string[]): PrivilegeReport =>
  ({
    state: 'read_only',
    method: 'check_access',
    excess: [],
    digest: null,
    checked_at: '2026-12-07T09:00:00Z',
    blocking: false,
    message_l10n: null,
    notes,
  }) as unknown as PrivilegeReport;

const preview = (services: WinrmPreview['counts'][string]): WinrmPreview =>
  ({
    about: {
      caption: 'Microsoft Windows Server 2025 Standard',
      version: '10.0.26100',
      product_type: 3,
    },
    about_error: null,
    privileges: report(['services_denied']),
    services: null,
    counts: {
      volumes: { rows: 2, with_sensor: 2, capped: false, cap: null },
      services,
    },
  }) as WinrmPreview;

const block = (p: WinrmPreview) =>
  render(
    <DashWrap>
      <WinrmBindBlock
        preview={p}
        versionStatus="supported"
        support={null}
        value={initialWinrmChoice()}
        onChange={() => undefined}
      />
    </DashWrap>,
  );
const setItem = (id: string) =>
  within(screen.getByTestId('winrm-bind-sets'))
    .getAllByTestId('winrm-bind-set')
    .find((li) => li.getAttribute('data-set') === id)!;

afterEach(async () => {
  cleanup();
  await i18n.changeLanguage('en');
});

describe('services set refused', () => {
  it('en: "could not be read (Access denied)", a warning, never "nothing found"', () => {
    block(preview({ rows: 0, with_sensor: 0, capped: false, cap: null, status: 'denied' }));
    const li = setItem('services');
    expect(li).toHaveAttribute('data-status', 'denied');
    expect(li.textContent).toBe('Services: could not be read (Access denied)');
    expect(within(li).getByTestId('winrm-bind-set-failed')).toHaveClass('text-status-warning');
    expect(setItem('volumes')).toHaveAttribute('data-status', 'ok');
    // the report's warning is in the same block
    const note = screen
      .getAllByTestId('priv-note')
      .find((n) => n.getAttribute('data-note') === 'services_denied')!;
    expect(note).toHaveAttribute('data-tone', 'warning');
    expect(note.textContent).toContain('section 3.1');
  });

  it('he', async () => {
    await i18n.changeLanguage('he');
    block(preview({ rows: 0, with_sensor: 0, capped: false, cap: null, status: 'denied' }));
    expect(setItem('services').textContent).toBe('שירותים: לא ניתן היה לקרוא (הגישה נדחתה)');
    expect(screen.getByText(/סעיף 3\.1/)).toBeTruthy();
  });

  it('a set that was read keeps its count', () => {
    block(preview({ rows: 3, with_sensor: 3, capped: false, cap: null }));
    expect(setItem('services')).toHaveAttribute('data-status', 'ok');
    expect(setItem('services').textContent).not.toContain('could not be read');
  });
});

describe('services listed without a start mode', () => {
  it('a warning naming the services, en / he', async () => {
    const r = report([
      'services_start_mode_unknown: AcmeAgent',
      'services_start_mode_unknown: VendorBackup',
    ]);
    render(
      <DashWrap>
        <PrivilegeReportView report={r} source="winrm" />
      </DashWrap>,
    );
    const note = screen.getByTestId('priv-note');
    expect(note).toHaveAttribute('data-note', 'services_start_mode_unknown');
    expect(note).toHaveAttribute('data-tone', 'warning');
    expect(within(note).getByTestId('priv-note-data').textContent).toContain(
      'AcmeAgent, VendorBackup',
    );
    cleanup();
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <PrivilegeReportView report={r} source="winrm" />
      </DashWrap>,
    );
    expect(screen.getByTestId('priv-note').textContent).toContain('אופן ההפעלה');
  });
});
