// [1.11 stage E] The `ipmi` credential form: validation (IPMI 2.0 lengths, a password for a new
// credential), the input sent (no password when none typed, port empty = 623), cipher suite 0 never
// offered, an (i) help on every field, the weak-authentication notice, both languages.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../../../i18n';
import type { IpmiCredentials } from '../../../api/infraIpmi';
import { IpmiFields } from './IpmiFields';
import { ipmiFormErrors, ipmiFormFrom, ipmiFormToInput, type IpmiForm } from './ipmiForm';

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const stored: IpmiCredentials = {
  username: 'monitor',
  password: null,
  password_set: true,
  port: 6230,
  cipher_suite: 3,
  credentials_unreadable: false,
};

describe('[1.11 stage E] ipmiForm', () => {
  it('a new credential needs a user name and a password; lengths as IPMI 2.0', () => {
    const f = ipmiFormFrom(null);
    expect(f).toEqual({ username: '', password: '', port: '', cipher_suite: 17 });
    expect(ipmiFormErrors(f, null)).toEqual(['username', 'password']);
    expect(ipmiFormErrors({ ...f, username: 'a'.repeat(17), password: 'x' }, null)).toEqual([
      'username',
    ]);
    expect(ipmiFormErrors({ ...f, username: 'u', password: 'p'.repeat(21) }, null)).toEqual([
      'password',
    ]);
    expect(ipmiFormErrors({ ...f, username: 'u', password: 'p', port: '70000' }, null)).toEqual([
      'port',
    ]);
    expect(ipmiFormErrors({ ...f, username: 'u', password: 'p' }, null)).toEqual([]);
  });

  it('a stored password is kept when none is typed; the input never carries an empty one', () => {
    const f = ipmiFormFrom(stored);
    expect(f).toEqual({ username: 'monitor', password: '', port: '6230', cipher_suite: 3 });
    expect(ipmiFormErrors(f, stored)).toEqual([]);
    expect(ipmiFormToInput(f)).toEqual({ username: 'monitor', port: 6230, cipher_suite: 3 });
    expect(ipmiFormToInput({ ...f, port: '', password: 'new' })).toEqual({
      username: 'monitor',
      password: 'new',
      port: null,
      cipher_suite: 3,
    });
  });
});

function Harness({ existing }: { existing: IpmiCredentials | null }) {
  const [f, setF] = useState<IpmiForm>(ipmiFormFrom(existing));
  return <IpmiFields value={f} onChange={setF} existing={existing} />;
}

describe('[1.11 stage E] IpmiFields', () => {
  it('every field has its (i); suite 0 is not offered; the weak-auth notice is shown', () => {
    render(<Harness existing={null} />);
    const box = screen.getByTestId('ipmi-fields');
    expect(within(box).getAllByRole('button', { name: /help|\(i\)|about/i }).length).toBe(4);
    const opts = [...(screen.getByTestId('ipmi-cipher') as HTMLSelectElement).options].map(
      (o) => o.value,
    );
    expect(opts).toEqual(['17', '12', '8', '3']);
    expect(screen.getByTestId('ipmi-weak')).toHaveTextContent(/weaker than Redfish/);
    fireEvent.change(screen.getByTestId('ipmi-username'), { target: { value: 'monitor' } });
    expect((screen.getByTestId('ipmi-username') as HTMLInputElement).value).toBe('monitor');
    expect((screen.getByTestId('ipmi-password') as HTMLInputElement).type).toBe('password');
  });

  it('a stored password is never shown: the field is empty with a placeholder', () => {
    render(<Harness existing={stored} />);
    const pw = screen.getByTestId('ipmi-password') as HTMLInputElement;
    expect(pw.value).toBe('');
    expect(pw.placeholder).not.toBe('');
  });

  it('in Hebrew', async () => {
    await i18n.changeLanguage('he');
    render(<Harness existing={null} />);
    expect(screen.getByText('שם משתמש')).toBeInTheDocument();
    expect(screen.getByTestId('ipmi-weak').textContent).toMatch(/[\u0590-\u05FF]/);
  });
});
