// [1.11 stage D] (H1, api.md § [1.11 stage D] "What is removed") the SharePoint farm card and the
// SharePoint server sections are gone; their sensors are on the generic device page (and the
// views, where the template has some, on the Views tab). What sets up collection stays, on the farm's
// link in the device's Templates tab (admins): "Confirm servers…" — the stored member rows
// (GET …/members/preview, typed names added with `add_by_name`, no remote call), the shared editor,
// then POST …/members (new devices go to the farm device's group) —, and removing a membership
// (DELETE …/members/{device_id}; never the device, never its bindings) for a confirmed member. The
// members listed are the preview answer's `members`; its `items` (the servers not members yet)
// are what "Confirm servers…" offers.
import { useState } from 'react';
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router';
import { isApiError } from '../../../api/client';
import { endpoints, qk } from '../../../api/endpoints';
import {
  qkSharePoint,
  sharePointApi,
  type SharePointMemberItem,
} from '../../../api/infraSharePoint';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { useToast } from '../../toast';
import { Button, ErrorBox, Loading, Modal } from '../../ui';
import {
  AddByNameField,
  initialSharePointMembers,
  SharePointMembersEditor,
  sharePointMembersBody,
  type SharePointMembersChoice,
} from '../bindings/SharePointBindBlock';
import { membersInvalid } from '../bindings/MembersEditor';

type Farm = { bindingId: number; deviceId: number; name: string };

function MembersDialog({ farm, onClose }: { farm: Farm; onClose: () => void }) {
  const ti = useInfraT();
  const toast = useToast();
  const qc = useQueryClient();
  const [names, setNames] = useState<string[]>([]);
  const pv = useQuery({
    queryKey: qkSharePoint.membersPreview(farm.bindingId, names),
    queryFn: () => sharePointApi.membersPreview(farm.bindingId, names),
    placeholderData: keepPreviousData,
  });
  const dev = useQuery({
    queryKey: qk.device(farm.deviceId),
    queryFn: () => endpoints.device(farm.deviceId),
  });
  const [edited, setEdited] = useState<SharePointMembersChoice | null>(null);
  const rows = pv.data?.items ?? [];
  const value = edited ?? initialSharePointMembers(rows);
  // a created server goes to the farm device's group: confirm waits for the device's answer
  const groupPending =
    !dev.data && sharePointMembersBody(rows, value, null).some((i) => i.action === 'create');
  const confirm = useMutation({
    mutationFn: ({ items, addByName }: { items: SharePointMemberItem[]; addByName: string[] }) =>
      sharePointApi.members(farm.bindingId, items, addByName),
    onSuccess: (r) => {
      toast.push(
        'success',
        ti('s7.card.membersDone', {
          linked: formatNumber(r.linked, 0),
          created: formatNumber(r.created, 0),
          skipped: formatNumber(r.skipped, 0),
        }),
      );
      void qc.invalidateQueries({ queryKey: qkSharePoint.all });
      void qc.invalidateQueries({ queryKey: qk.tree });
      onClose();
    },
    onError: (e) => {
      // the stored rows changed since the preview: read them again
      if (isApiError(e) && e.code === 'unknown_server') {
        setEdited(null);
        void pv.refetch();
      }
    },
  });
  return (
    <Modal
      open
      wide
      title={ti('s7.card.membersTitle', { name: farm.name })}
      onClose={onClose}
      testId="sp-members-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            disabled={
              !pv.data ||
              pv.isPlaceholderData ||
              !rows.length ||
              membersInvalid(rows, value) ||
              groupPending
            }
            busy={confirm.isPending}
            onClick={() =>
              confirm.mutate({
                items: sharePointMembersBody(rows, value, dev.data?.group_id ?? null),
                addByName: names,
              })
            }
            data-testid="sp-members-do"
          >
            {ti('s6.card.membersDo')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        <AddByNameField
          names={names}
          onChange={(n) => {
            setNames(n);
            // the rows change with the names: the choices start again from the new proposal
            setEdited(null);
          }}
        />
        {pv.isLoading && <Loading />}
        <ErrorBox error={pv.error} />
        <ErrorBox error={dev.error} />
        {pv.data && rows.length === 0 && (
          <p className="m-0 text-[13.5px] text-ink-muted" data-testid="sp-members-none">
            {ti('s7.card.membersNone')}
          </p>
        )}
        {rows.length > 0 && (
          <SharePointMembersEditor servers={rows} value={value} onChange={setEdited} />
        )}
        <ErrorBox error={confirm.error} />
      </div>
    </Modal>
  );
}

function RemoveDialog({
  farm,
  member,
  onClose,
}: {
  farm: Farm;
  member: { device_id: number; name: string };
  onClose: () => void;
}) {
  const ti = useInfraT();
  const qc = useQueryClient();
  const rm = useMutation({
    mutationFn: () => sharePointApi.removeMember(farm.bindingId, member.device_id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkSharePoint.all });
      onClose();
    },
  });
  return (
    <Modal
      open
      title={ti('s7.card.removeTitle', { name: member.name })}
      onClose={onClose}
      testId="sp-remove-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="danger"
            busy={rm.isPending}
            onClick={() => rm.mutate()}
            data-testid="sp-remove-do"
          >
            {ti('s7.card.removeDo')}
          </Button>
        </>
      }
    >
      <p className="m-0 text-[13.5px]">{ti('s7.card.removeBody')}</p>
      <ErrorBox error={rm.error} />
    </Modal>
  );
}

/** The farm's confirmed members (the preview answer's `members`), with "Remove from the farm". */
function Members({
  farm,
  onRemove,
}: {
  farm: Farm;
  onRemove: (m: { device_id: number; name: string }) => void;
}) {
  const ti = useInfraT();
  const pv = useQuery({
    queryKey: qkSharePoint.membersPreview(farm.bindingId, []),
    queryFn: () => sharePointApi.membersPreview(farm.bindingId, []),
  });
  // `members`: the confirmed ones (the preview's `items` are the servers not members yet)
  const members = pv.data?.members ?? [];
  if (pv.isLoading) return <Loading />;
  return (
    <>
      <ErrorBox error={pv.error} />
      {members.length > 0 && (
        <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]" data-testid="sp-members">
          {members.map((m) => (
            <li
              key={m.device_id}
              className="flex flex-wrap items-center gap-2"
              data-testid="sp-member"
            >
              <Link
                to={`/devices/${m.device_id}`}
                className="text-accent-ink underline underline-offset-2"
              >
                <bdi dir="ltr">{m.name}</bdi>
              </Link>
              {m.server_role && <span className="text-ink-muted">{m.server_role}</span>}
              <Button
                size="sm"
                variant="ghost"
                onClick={() => onRemove({ device_id: m.device_id, name: m.name })}
                data-testid="sp-remove"
              >
                {ti('s7.card.remove')}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** The setup of a SharePoint farm link (Templates tab, admins). */
export function SharePointLinkSetup({
  bindingId,
  deviceId,
  name,
}: {
  bindingId: number;
  deviceId: number;
  name: string;
}) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const [open, setOpen] = useState(false);
  const [removing, setRemoving] = useState<{ device_id: number; name: string } | null>(null);
  if (!isAdmin) return null;
  const farm = { bindingId, deviceId, name };
  return (
    <section
      className="grid gap-2"
      data-testid="link-setup-sharepoint"
      aria-label={ti('s7.setup.title')}
    >
      <div className="text-[13px] font-medium text-ink-muted">{ti('s7.setup.title')}</div>
      <p className="m-0 text-[13px] text-ink-muted">{ti('s7.setup.intro')}</p>
      <Members farm={farm} onRemove={setRemoving} />
      <div>
        <Button size="sm" onClick={() => setOpen(true)} data-testid="sp-members-open">
          {ti('s7.card.membersOpen')}
        </Button>
      </div>
      {open && <MembersDialog farm={farm} onClose={() => setOpen(false)} />}
      {removing && <RemoveDialog farm={farm} member={removing} onClose={() => setRemoving(null)} />}
    </section>
  );
}
