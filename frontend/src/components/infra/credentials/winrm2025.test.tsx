// [infra-S3] owner finding, WinRM test against Windows Server 2025 Standard 10.0.26100 (Kerberos over
// HTTP 5985): the header showed the raw key `infra.s3.productType.undefined` — the test's `about`
// came with the WMI names; a missing or unknown product type is now left out, never a raw key.
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../../i18n';
import { productTypeOf, winrmAboutOf } from '../../../api/infraServers';
import { DashWrap } from '../../../test/dash';
import { WinrmAboutText } from './WinrmTestDialog';

const S2025 = {
  caption: 'Microsoft Windows Server 2025 Standard',
  version: '10.0.26100',
  product_type: 3 as const,
};

const about = (a: unknown) =>
  render(
    <DashWrap>
      <WinrmAboutText about={a as never} />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('[infra-S3] owner: Server 2025 about line', () => {
  it('2025 (build 26100, ProductType 3): caption · version · server', () => {
    about(S2025);
    expect(screen.getByTestId('winrm-about')).toHaveTextContent(
      'Microsoft Windows Server 2025 Standard · 10.0.26100 · server',
    );
    expect(screen.getByTestId('winrm-about')).toHaveAttribute('data-product-type', '3');
  });

  it('an older server that sent the WMI names (Caption, Version, ProductType "3") reads the same', () => {
    about({ Caption: S2025.caption, Version: S2025.version, ProductType: '3' });
    expect(screen.getByTestId('winrm-about')).toHaveTextContent(
      'Microsoft Windows Server 2025 Standard · 10.0.26100 · server',
    );
  });

  it('he: the product type in Hebrew', async () => {
    await i18n.changeLanguage('he');
    about({ ...S2025, product_type: 2 });
    expect(screen.getByTestId('winrm-about-product-type').textContent).not.toMatch(
      /infra\.|undefined/,
    );
    expect(screen.getByTestId('winrm-about-product-type').textContent).toBeTruthy();
  });

  it.each([
    ['missing', { caption: S2025.caption, version: S2025.version }],
    ['null', { ...S2025, product_type: null }],
    ['unknown (7)', { ...S2025, product_type: 7 }],
    ['not a number', { ...S2025, product_type: 'server' }],
  ])('product type %s: the segment is left out, no raw key, no dangling separator', (_n, a) => {
    about(a);
    const el = screen.getByTestId('winrm-about');
    expect(el.textContent).toBe('Microsoft Windows Server 2025 Standard · 10.0.26100');
    expect(el.textContent).not.toMatch(/infra\.|undefined|null/);
    expect(screen.queryByTestId('winrm-about-product-type')).toBeNull();
  });

  it('no caption / version: only what is known; nothing known → nothing shown', () => {
    const { unmount } = about({ product_type: 3 });
    expect(screen.getByTestId('winrm-about').textContent).toBe('server');
    unmount();
    about({ caption: '', version: null, product_type: undefined });
    expect(screen.queryByTestId('winrm-about')).toBeNull();
  });

  it('winrmAboutOf / productTypeOf', () => {
    expect(winrmAboutOf({ Caption: 'C', Version: 'V', ProductType: 3 })).toEqual({
      caption: 'C',
      version: 'V',
      product_type: 3,
    });
    expect(winrmAboutOf(null)).toBeNull();
    expect(winrmAboutOf({})).toBeNull();
    expect(productTypeOf('2')).toBe(2);
    expect(productTypeOf(4)).toBeNull();
    expect(productTypeOf(undefined)).toBeNull();
  });
});
