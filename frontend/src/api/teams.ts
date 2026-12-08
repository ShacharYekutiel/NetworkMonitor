// [teams-T] Teams: types and endpoints (docs/api.md § [teams-T]). Membership only; a team owns and
// shares dashboards ([dash-D1]). Every endpoint but /mine answers 409 feature_disabled while OFF.
import { api } from './client';

export type TeamSource = 'local' | 'ldap' | 'oidc';
export const TEAM_SOURCES: TeamSource[] = ['local', 'ldap', 'oidc'];
export type Team = {
  id: number;
  name: string;
  description: string;
  source: TeamSource;
  directory_ref: string | null;
  directory_sid: string | null;
  directory_missing: boolean;
  last_directory_check_at: string | null;
  member_count: number;
  dashboard_count: number;
  created_at: string;
  updated_at: string;
};
export type TeamMember = {
  user_id: number;
  username: string;
  display_name: string | null;
  source: 'local' | 'ldap' | 'oidc';
  is_active: boolean;
  origin: 'manual' | 'directory';
  synced_at: string | null;
};
export type TeamInput = {
  name: string;
  description: string;
  source: TeamSource;
  directory_ref: string | null;
};
export type DirectoryTest = {
  member: boolean;
  user_found: boolean;
  group_found: boolean;
  detail: string;
};

export const qkTeams = {
  all: ['teams', 'list'] as const,
  members: (id: number) => ['teams', 'members', id] as const,
};

export const teamsApi = {
  list: (q?: { q?: string; source?: TeamSource }) => api.get<{ items: Team[] }>('/teams', q),
  create: (body: TeamInput) => api.post<Team>('/teams', body),
  get: (id: number) => api.get<Team>(`/teams/${id}`),
  update: (id: number, body: Partial<TeamInput>) => api.patch<Team>(`/teams/${id}`, body),
  /** `dashboards` is required when the team owns dashboards (409 team_has_dashboards). */
  remove: (id: number, dashboards?: 'delete' | 'personal') =>
    api.del(`/teams/${id}`, { dashboards }),
  members: (id: number) => api.get<{ items: TeamMember[] }>(`/teams/${id}/members`),
  setMembers: (id: number, userIds: number[]) =>
    api.put<{ items: TeamMember[] }>(`/teams/${id}/members`, { user_ids: userIds }),
  directoryTest: (id: number, username: string) =>
    api.post<DirectoryTest>(`/teams/${id}/directory-test`, { username }),
};
