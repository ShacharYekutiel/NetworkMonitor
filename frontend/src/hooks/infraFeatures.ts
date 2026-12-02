// [dash-D1] [teams-T] Toggles of the infrastructure line, read from /api/settings/public.
//
// The shared `FEATURE_NAMES` list (and so `useFeatures()`) does not carry the infra toggles: adding
// them there would add rows to the network line's settings page and its i18n tests. The flags are
// read from the same cached query instead (`qk.publicSettings`, so no extra request).
import { useQuery } from '@tanstack/react-query';
import { endpoints, qk } from '../api/endpoints';

import type { InfraFeatureName } from '../lib/infraFeatures';

export type InfraFeature = InfraFeatureName;

export function infraFeatureOn(features: unknown, name: InfraFeature): boolean {
  return (
    !!features &&
    typeof features === 'object' &&
    (features as Record<string, unknown>)[name] === true
  );
}

/** `on` is false until the settings are loaded (OFF is the default, so nothing new flashes). */
export function useInfraFeature(name: InfraFeature): { on: boolean; loaded: boolean } {
  const q = useQuery({
    queryKey: qk.publicSettings,
    queryFn: endpoints.publicSettings,
    staleTime: 60_000,
  });
  return { on: infraFeatureOn(q.data?.features, name), loaded: !!q.data };
}
