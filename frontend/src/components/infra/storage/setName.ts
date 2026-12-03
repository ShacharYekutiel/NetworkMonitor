// [infra-S2] The display name of an ONTAP set ("Volumes"); a set this build does not know keeps its id.
import type { InfraT } from '../../../i18n/infra';

export function storageSetName(ti: InfraT, set: string): string {
  const k = `s2.set.${set}`;
  const s = ti(k);
  return s === `infra.${k}` ? set : s;
}
