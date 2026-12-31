// [dash-D1] [teams-T] Toggles of the infrastructure line, read from /api/settings/public.
//
// The shared `FEATURE_NAMES` list (and so `useFeatures()`) does not carry the infra toggles: adding
// them there would add rows to the network line's settings page and its i18n tests. The flags are
// read from the same cached query instead (`qk.publicSettings`, so no extra request).
//
// [1.11 stage D] (api.md § [1.11 stage D] "What is removed") the five area toggles and the
// management-cmdlets toggle are gone: no setting, no API gate. Where the UI asked "is an area ON"
// it now asks "is infrastructure in use" — the backend's own rule for what a network-only
// installation must see exactly as 1.10: `GET /api/sensor-types` lists the binding-only types only
// while a schema-2 link (or a detached infra sensor) exists. So a network-only installation shows
// nothing of the infrastructure line (as before with every area OFF), and an installation that has
// links shows all of it (no area can be OFF any more). An older server's `features.<area>` flag
// still counts as "in use".
import { useQuery } from '@tanstack/react-query';
import { endpoints, qk } from '../api/endpoints';

import { INFRA_FEATURE_PARENT, type InfraFeatureName } from '../lib/infraFeatures';

const COLLECTOR_SWITCHES = Object.keys(INFRA_FEATURE_PARENT);
import { INFRA_AREAS, RETIRED_INFRA_FEATURES, type InfraArea } from '../api/infra';

export type RetiredInfraFeature = InfraArea | 'infra_mgmt_cmdlets';
export type InfraFeature = InfraFeatureName | RetiredInfraFeature;

const isRetired = (name: string): name is RetiredInfraFeature =>
  (RETIRED_INFRA_FEATURES as readonly string[]).includes(name);

export function infraFeatureOn(features: unknown, name: InfraFeature | string): boolean {
  return (
    !!features &&
    typeof features === 'object' &&
    (features as Record<string, unknown>)[name] === true
  );
}

/** A binding-only sensor type (listed by the server only while infrastructure is in use). */
export function isBindingOnlyType(t: unknown): boolean {
  if (!t || typeof t !== 'object') return false;
  const r = t as Record<string, unknown>;
  return r.binding_only === true || typeof r.source === 'string';
}

/** [1.11 stage D] Infrastructure is in use (see the file comment); `loaded` once both answers are in. */
export function useInfraInUse(): { on: boolean; loaded: boolean } {
  const pub = useQuery({
    queryKey: qk.publicSettings,
    queryFn: endpoints.publicSettings,
    staleTime: 60_000,
  });
  const types = useQuery({
    queryKey: qk.sensorTypes,
    queryFn: endpoints.sensorTypes,
    staleTime: 60_000,
    retry: false,
  });
  const legacy = INFRA_AREAS.some((a) => infraFeatureOn(pub.data?.features, a));
  // [1.11 stage E] a server or hardware collector switched ON (with its parent) counts as in use:
  // its credentials and settings are needed before the first link exists
  const collector =
    infraFeatureOn(pub.data?.features, 'server_collectors') &&
    COLLECTOR_SWITCHES.some((c) => infraFeatureOn(pub.data?.features, c));
  const items = (types.data as { items?: unknown[] } | undefined)?.items;
  const used = Array.isArray(items) && items.some(isBindingOnlyType);
  return {
    on: legacy || used || collector,
    loaded:
      legacy ||
      used ||
      collector ||
      ((!!pub.data || !!pub.error) && (!!types.data || !!types.error)),
  };
}

/** `on` is false until the settings are loaded (OFF is the default, so nothing new flashes). */
export function useInfraFeature(name: InfraFeature): { on: boolean; loaded: boolean } {
  const q = useQuery({
    queryKey: qk.publicSettings,
    queryFn: endpoints.publicSettings,
    staleTime: 60_000,
  });
  const inUse = useInfraInUse();
  // a removed toggle reads "infrastructure in use" (the area is always available once used)
  if (isRetired(name)) return inUse;
  return { on: infraFeatureOn(q.data?.features, name), loaded: !!q.data };
}

/** [infra-F0] Infrastructure is shown (1.10: at least one area toggle ON; 1.11: in use). */
export function useInfraAreasOn(): boolean {
  return useInfraInUse().on;
}
