// [infra-S5] InfraSaveError (ProfileForm's save error): 422 ntlm_disabled → the notice with its link;
// any other error renders exactly as the plain ErrorBox did (same markup, same text).
import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import '../../../i18n';
import { ApiError } from '../../../api/client';
import { ErrorBox } from '../../ui';
import { InfraSaveError } from './NtlmDisabled';

const html = (node: React.ReactNode) =>
  render(<MemoryRouter>{node}</MemoryRouter>).container.innerHTML;

describe('[infra-S5] InfraSaveError', () => {
  it.each([
    new ApiError(422, 'validation_error', 'bad', [{ loc: ['body', 'name'], msg: 'required' }]),
    new ApiError(409, 'conflict', 'exists'),
    new ApiError(500, 'internal_error', 'boom'),
    new ApiError(409, 'feature_disabled', 'off', [{ feature: 'infra_servers' } as never]),
    new Error('network down'),
    null,
  ])('a non-infra error renders exactly as ErrorBox (%s)', (e) => {
    expect(html(<InfraSaveError error={e} />)).toBe(html(<ErrorBox error={e} />));
  });

  it('ntlm_disabled: the notice with the link instead', () => {
    const v = render(
      <MemoryRouter>
        <InfraSaveError error={new ApiError(422, 'ntlm_disabled', 'NTLM disabled')} />
      </MemoryRouter>,
    );
    expect(v.getByTestId('ntlm-disabled')).toBeInTheDocument();
    expect(v.queryByText('NTLM disabled')).toBeNull();
  });
});
