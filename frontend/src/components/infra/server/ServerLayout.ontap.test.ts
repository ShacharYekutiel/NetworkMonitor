import { describe, expect, it } from 'vitest';
import { showsOntapCard } from './ServerLayout';

describe('ServerLayout: the NetApp ONTAP card (owner round §5)', () => {
  it('shows on a service or a storage device (the ONTAP template applies to both)', () => {
    expect(showsOntapCard('service')).toBe(true);
    expect(showsOntapCard('storage')).toBe(true);
  });
  it('not on other kinds or no kind', () => {
    for (const k of ['server', 'hypervisor', 'vm', null, undefined])
      expect(showsOntapCard(k)).toBe(false);
  });
});
