// [teams-T] T-F1: create / edit a team (name, description, where the members come from, the
// directory group) and, for an LDAP team, "test with a user name".
import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../api/client';
import {
  qkTeams,
  teamsApi,
  TEAM_SOURCES,
  type DirectoryTest,
  type Team,
  type TeamInput,
  type TeamSource,
} from '../../api/teams';
import { useInfraT } from '../../i18n/infra';
import { useToast } from '../toast';
import { Button, ErrorBox, Field, Input, Modal, Notice, Select, Textarea } from '../ui';

export function teamFormErrors(v: {
  name: string;
  source: TeamSource;
  directory_ref: string;
}): string[] {
  const e: string[] = [];
  if (!v.name.trim()) e.push('nameRequired');
  if (v.source !== 'local' && !v.directory_ref.trim()) e.push('refRequired');
  return e;
}

/** The PATCH body of an edited team: only what changed (+ the re-save of a suspended directory team). */
export function teamPatch(
  team: Team,
  body: { name: string; description: string; directory_ref: string | null },
): Partial<TeamInput> {
  const out: Partial<TeamInput> = {};
  if (body.name !== team.name) out.name = body.name;
  if (body.description !== team.description) out.description = body.description;
  if (
    team.source !== 'local' &&
    (body.directory_ref !== team.directory_ref || team.directory_missing)
  )
    out.directory_ref = body.directory_ref;
  return out;
}

function DirectoryTestBox({ team }: { team: Team }) {
  const ti = useInfraT();
  const [user, setUser] = useState('');
  const [res, setRes] = useState<DirectoryTest | null>(null);
  const m = useMutation({
    mutationFn: () => teamsApi.directoryTest(team.id, user.trim()),
    onSuccess: setRes,
  });
  if (team.source === 'oidc')
    return <p className="m-0 text-[13px] text-ink-muted">{ti('teams.test.oidc')}</p>;
  return (
    <div className="grid gap-2 rounded-lg bg-chip p-3" data-testid="team-test">
      <b className="text-[14px]">{ti('teams.test.title')}</b>
      <div className="flex flex-wrap items-end gap-2">
        <Field label={ti('teams.test.username')} className="min-w-[180px] flex-1">
          <Input
            dir="ltr"
            value={user}
            onChange={(e) => setUser(e.target.value)}
            data-testid="team-test-user"
          />
        </Field>
        <Button
          disabled={!user.trim()}
          busy={m.isPending}
          onClick={() => m.mutate()}
          data-testid="team-test-run"
        >
          {ti('teams.test.run')}
        </Button>
      </div>
      {res && (
        <p role="status" className="m-0 text-[13.5px]" data-testid="team-test-result">
          {!res.group_found
            ? ti('teams.test.noGroup')
            : !res.user_found
              ? ti('teams.test.noUser')
              : ti(res.member ? 'teams.test.member' : 'teams.test.notMember', {
                  user: user.trim(),
                })}
          {res.detail && (
            <bdi dir="ltr" className="ms-1 text-ink-muted">
              ({res.detail})
            </bdi>
          )}
        </p>
      )}
      <ErrorBox error={m.error} />
    </div>
  );
}

export function TeamForm({ team, onClose }: { team: Team | null; onClose: () => void }) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState(team?.name ?? '');
  const [description, setDescription] = useState(team?.description ?? '');
  const [source, setSource] = useState<TeamSource>(team?.source ?? 'local');
  const [ref, setRef] = useState(team?.directory_ref ?? '');
  const [shown, setShown] = useState<string[]>([]);
  const save = useMutation({
    mutationFn: () => {
      const body = {
        name: name.trim(),
        description,
        directory_ref: source === 'local' ? null : ref.trim(),
      };
      if (!team) return teamsApi.create({ ...body, source });
      // PATCH = the changed subset (api.md § [teams-T]): sending an unchanged `directory_ref` is the
      // "re-save" that re-binds a directory team, so it goes only with a change or for a suspended team.
      return teamsApi.update(team.id, teamPatch(team, body));
    },
    onSuccess: (t) => {
      void qc.invalidateQueries({ queryKey: qkTeams.all });
      if (t.directory_missing) toast.push('error', ti('teams.form.savedMissing'));
      onClose();
    },
  });
  const nameTaken = isApiError(save.error) && save.error.code === 'conflict';
  return (
    <Modal
      open
      title={team ? ti('teams.form.edit', { name: team.name }) : ti('teams.form.new')}
      onClose={onClose}
      testId="team-form"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            busy={save.isPending}
            data-testid="team-save"
            onClick={() => {
              const e = teamFormErrors({ name, source, directory_ref: ref });
              setShown(e);
              if (!e.length) save.mutate();
            }}
          >
            {ti('dash.set.apply')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        {team?.directory_missing && <Notice tone="warning">{ti('teams.missing')}</Notice>}
        <Field label={ti('teams.form.name')} required>
          <Input
            dir="auto"
            maxLength={128}
            value={name}
            onChange={(e) => setName(e.target.value)}
            data-testid="team-name"
          />
          {(shown.includes('nameRequired') || nameTaken) && (
            <span role="alert" className="mt-1 block text-[13px] text-status-down">
              {ti(nameTaken ? 'teams.form.nameTaken' : 'teams.form.nameRequired')}
            </span>
          )}
        </Field>
        <Field label={ti('teams.form.description')}>
          <Textarea
            dir="auto"
            rows={2}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </Field>
        <Field label={ti('teams.form.source')}>
          <Select
            value={source}
            disabled={!!team}
            onChange={(e) => setSource(e.target.value as TeamSource)}
            data-testid="team-source"
          >
            {TEAM_SOURCES.map((s) => (
              <option key={s} value={s}>
                {ti(`teams.source.${s}`)}
              </option>
            ))}
          </Select>
        </Field>
        {source !== 'local' && (
          <Field
            label={ti('teams.form.ref')}
            hint={ti(source === 'ldap' ? 'teams.form.refLdap' : 'teams.form.refOidc')}
          >
            <Input
              dir="ltr"
              maxLength={1024}
              value={ref}
              onChange={(e) => setRef(e.target.value)}
              data-testid="team-ref"
            />
            {shown.includes('refRequired') && (
              <span role="alert" className="mt-1 block text-[13px] text-status-down">
                {ti('teams.form.refRequired')}
              </span>
            )}
          </Field>
        )}
        {!nameTaken && <ErrorBox error={save.error} />}
        {team && team.source !== 'local' && <DirectoryTestBox team={team} />}
      </div>
    </Modal>
  );
}
