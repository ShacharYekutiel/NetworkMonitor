// [1.10] The Resources tab of /cloud: the inventory rows (GET /api/cloud/resources) with a type
// filter, a search (name, id, CIDR), "include deleted" and paging; a row opens the resource panel.
import { useEffect, useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import { AWS_RESOURCE_TYPES } from '../../api/typesAwsInventory';
import { formatDateTime } from '../../lib/format';
import { Pagination } from '../Pagination';
import {
  Card,
  Checkbox,
  Empty,
  ErrorBox,
  Field,
  Input,
  Loading,
  Ltr,
  Select,
  Table,
  td,
  th,
} from '../ui';
import { StateChip } from './CloudResourcePanel';

export const RESOURCES_PAGE_SIZE = 50;
const SEARCH_DEBOUNCE_MS = 300;

export function CloudResourcesView({ onOpen }: { onOpen: (id: number) => void }) {
  const { t } = useTranslation();
  const [type, setType] = useState('');
  const [text, setText] = useState('');
  const [q, setQ] = useState('');
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [page, setPage] = useState(1);

  useEffect(() => {
    const h = setTimeout(() => {
      setQ(text.trim());
      setPage(1);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(h);
  }, [text]);

  const query = {
    type: type || undefined,
    q: q || undefined,
    include_deleted: includeDeleted || undefined,
    page,
    page_size: RESOURCES_PAGE_SIZE,
  };
  const res = useQuery({
    queryKey: qkAwsInventory.resources(query),
    queryFn: () => endpointsAwsInventory.resources(query),
    placeholderData: keepPreviousData,
  });
  const typeName = (x: string) => t(`cloud.nodeType.${x}`, { defaultValue: x });

  return (
    <div className="grid min-w-0 gap-4" data-testid="cloud-resources">
      <div className="grid grid-cols-1 items-end gap-3 sm:grid-cols-[minmax(0,12rem)_minmax(0,1fr)_auto]">
        <Field label={t('cloud.filter.type')} help="help.cloud.type">
          <Select
            value={type}
            data-testid="res-type"
            onChange={(e) => {
              setType(e.target.value);
              setPage(1);
            }}
          >
            <option value="">{t('cloud.filter.allTypes')}</option>
            {AWS_RESOURCE_TYPES.map((x) => (
              <option key={x} value={x}>
                {typeName(x)}
              </option>
            ))}
          </Select>
        </Field>
        <Field label={t('cloud.filter.search')} help="help.cloud.search">
          <Input
            type="search"
            value={text}
            data-testid="res-q"
            placeholder={t('cloud.filter.searchHint')}
            onChange={(e) => setText(e.target.value)}
          />
        </Field>
        <div className="pb-2">
          <Checkbox
            label={t('cloud.filter.includeDeleted')}
            help="help.cloud.includeDeleted"
            checked={includeDeleted}
            onChange={(v) => {
              setIncludeDeleted(v);
              setPage(1);
            }}
          />
        </div>
      </div>

      <Card bodyClassName="p-0">
        {res.isLoading ? (
          <div className="p-5">
            <Loading />
          </div>
        ) : res.error ? (
          <div className="p-5">
            <ErrorBox error={res.error} />
          </div>
        ) : !res.data?.items.length ? (
          <div className="p-5">
            <Empty>{t('cloud.resources.empty')}</Empty>
          </div>
        ) : (
          <>
            <Table>
              <thead>
                <tr>
                  <th className={th}>{t('cloud.field.type')}</th>
                  <th className={th}>{t('cloud.field.nameId')}</th>
                  <th className={th}>{t('cloud.field.where')}</th>
                  <th className={th}>{t('cloud.field.cidrs')}</th>
                  <th className={th}>{t('cloud.field.state')}</th>
                  <th className={th}>{t('cloud.field.lastSeen')}</th>
                </tr>
              </thead>
              <tbody>
                {res.data.items.map((r) => (
                  <tr
                    key={r.id}
                    data-resource={r.id}
                    tabIndex={0}
                    className="cursor-pointer"
                    onClick={() => onOpen(r.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        onOpen(r.id);
                      }
                    }}
                  >
                    <td className={td}>{typeName(r.type)}</td>
                    <td className={td}>
                      <div className="grid">
                        {r.name && <Ltr className="font-medium">{r.name}</Ltr>}
                        <Ltr className="text-xs text-ink-muted">{r.resource_id}</Ltr>
                      </div>
                    </td>
                    <td className={td}>
                      <Ltr className="whitespace-nowrap text-xs">
                        {r.account_id} · {r.region}
                      </Ltr>
                    </td>
                    <td className={td}>
                      <Ltr className="text-xs">{r.cidrs.join(', ') || '—'}</Ltr>
                    </td>
                    <td className={td}>
                      <StateChip state={r.deleted_at ? 'deleted' : r.state} />
                    </td>
                    <td className={`${td} whitespace-nowrap text-xs text-ink-muted`}>
                      {formatDateTime(r.last_seen)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </Table>
            <Pagination
              page={res.data.page}
              pageSize={res.data.page_size}
              total={res.data.total}
              onPage={setPage}
            />
          </>
        )}
      </Card>
    </div>
  );
}
