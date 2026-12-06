// [dash-D1] Block `ai_incidents`: open AI-correlation incidents (feature `ai_correlation`; nothing
// while it is off or no incident is open). Today's component, unchanged.
import { DashboardIncidents } from '../../assistant/Incidents';

export function AiIncidents() {
  return <DashboardIncidents />;
}
