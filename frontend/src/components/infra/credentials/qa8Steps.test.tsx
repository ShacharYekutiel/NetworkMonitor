// [infra-S6] QA8 (100d271) items 1-2: the connection-test step names `bind`, `read`, `runspace`,
// `commands` in en + he (no raw words); the PSRP `commands` details the server writes in English said
// in the reader's language, any other detail as it comes; the Exchange card's Hebrew words match the
// templates (תעודה, תורי שליחה, תור הודעות פגומות).
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import i18n from '../../../i18n';
import he from '../../../i18n/locales/infra.he.json';
import { DashWrap } from '../../../test/dash';
import { TestSteps } from './HttpApiTestDialog';

const steps = [
  { step: 'bind', ok: true, detail: '', ms: 3 },
  { step: 'read', ok: true, detail: '', ms: 4 },
  { step: 'runspace', ok: true, detail: '', ms: 50 },
  { step: 'commands', ok: true, detail: 'only the approved commands', ms: 20 },
];
const show = (s = steps) =>
  render(
    <DashWrap>
      <TestSteps steps={s} />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('[infra-S6] QA8 test steps', () => {
  it('en: the four step names, the known commands detail localised', () => {
    show();
    const items = within(screen.getByTestId('http-test-steps')).getAllByRole('listitem');
    expect(items.map((li) => li.querySelector('.font-medium')!.textContent)).toEqual([
      'Directory sign-in (bind): passed',
      'Reading: passed',
      'PowerShell session (runspace): passed',
      'Commands: passed',
    ]);
    expect(screen.getByTestId('test-step-detail')).toHaveAttribute(
      'data-detail',
      'commandsApproved',
    );
  });

  it('each known commands detail maps; an unknown detail is shown raw, LTR', () => {
    show([
      { step: 'commands', ok: false, detail: 'more than the approved commands', ms: 1 },
      { step: 'commands', ok: false, detail: 'commands could not be listed', ms: 1 },
      { step: 'commands', ok: false, detail: 'WinRM said no', ms: 1 },
    ]);
    const d = screen.getAllByTestId('test-step-detail');
    expect(d.map((x) => x.textContent)).toEqual([
      'more than the approved commands',
      'the commands could not be listed',
    ]);
    const raw = screen.getByText('WinRM said no');
    expect(raw.tagName).toBe('BDI');
    expect(raw).toHaveAttribute('dir', 'ltr');
  });

  it('he: step names and details in Hebrew', async () => {
    await i18n.changeLanguage('he');
    show();
    const items = within(screen.getByTestId('http-test-steps')).getAllByRole('listitem');
    expect(items[0]).toHaveTextContent('התחברות לספרייה (bind)');
    expect(items[2]).toHaveTextContent('הפעלת PowerShell');
    expect(screen.getByTestId('test-step-detail')).toHaveTextContent('רק הפקודות המאושרות');
  });
});

describe('[infra-S6] QA8 Hebrew words on the Exchange card', () => {
  it('certificate = תעודה, queues = תורי שליחה, poison queue = תור הודעות פגומות', () => {
    const card = he.s6.card;
    expect(card.queues).toBe('תורי שליחה');
    expect(card.queueRow).toContain('תור ההודעות הפגומות');
    expect(card.certs).toContain('תעודות');
    expect(card.certsNone).toContain('תעודה');
    const all = JSON.stringify(he.s6.card);
    expect(all).not.toContain('תור הרעל');
    expect(all).not.toContain('תורי העברה');
    expect(all).not.toMatch(/אישור(ים)? שתוקפ/);
  });
});
