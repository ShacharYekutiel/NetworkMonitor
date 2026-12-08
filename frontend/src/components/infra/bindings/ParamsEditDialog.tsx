// [infra-S3] S3-F6: change the parameters of an existing binding (api.md § [infra-S3] IT.8.5a rows,
// `PATCH /api/bindings/{id}` with `params` and `removed_items`). The form starts from the stored
// values; a list item removed (by id) asks what happens to its sensors — keep / pause (default) /
// delete, owner rule 4 "give the choice" — before the request, and a `422` at
// `["body","removed_items"]` opens the same choice. The click builds the body.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { qk } from '../../../api/endpoints';
import { infraApi, qkInfra, type Binding } from '../../../api/infra';
import { useInfraT } from '../../../i18n/infra';
import { l10n } from '../../dash/widgetUtil';
import { RADIO } from '../../kit';
import { useToast } from '../../toast';
import { Button, ErrorBox, Loading, Modal } from '../../ui';
import { SHAREPOINT_FARM_TEMPLATE } from '../../../api/infraSharePoint';
import { removedItems } from './objectList';
import { useSharePointParamExtras } from './SharePointBindBlock';
import {
  paramErrors,
  ParamsForm,
  paramsBody,
  paramValuesOf,
  serverParamErrors,
  type ParamValues,
} from './ParamsForm';

export type RemovedChoice = 'keep' | 'pause' | 'delete';
type Body = { params: Record<string, unknown>; removed_items?: RemovedChoice };

export function ParamsEditDialog({ b, onClose }: { b: Binding; onClose: () => void }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const toast = useToast();
  const qc = useQueryClient();
  const tpl = useQuery({
    queryKey: ['infra', 'template', b.template_id],
    queryFn: () => infraApi.template(b.template_id),
  });
  const params = tpl.data?.params ?? [];
  const [edited, setEdited] = useState<ParamValues | null>(null);
  const values = edited ?? paramValuesOf(params, b.params);
  // the removed-items choice: open with the body waiting for it
  const [asking, setAsking] = useState<Body | null>(null);
  const [choice, setChoice] = useState<RemovedChoice>('pause');
  const save = useMutation({
    mutationFn: (body: Body) => infraApi.patchBinding(b.id, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qkInfra.bindings(b.device_id) });
      void qc.invalidateQueries({ queryKey: qk.device(b.device_id) });
      toast.push('success', ti('s3.olist.saved'));
      onClose();
    },
    onError: (e, body) => {
      // the server says removed items have sensors: ask, then send again with the choice
      if (
        isApiError(e) &&
        (e.details ?? []).some(
          (d) => Array.isArray(d.loc) && d.loc[0] === 'body' && d.loc[1] === 'removed_items',
        )
      ) {
        setChoice('pause');
        setAsking(body);
      }
    },
  });
  const next = () => paramsBody(params, values);
  const removed = removedItems(params, b.params, next());
  // [infra-S7] the SharePoint farm's web applications editor and content-database count
  const extras = useSharePointParamExtras(b.template_id === SHAREPOINT_FARM_TEMPLATE);
  const invalid = Object.keys(paramErrors(params, values, undefined, extras)).length > 0;
  const onSave = () => {
    const body: Body = { params: next() };
    if (removed.length) {
      setChoice('pause');
      setAsking(body);
    } else save.mutate(body);
  };
  const askingRemoved = asking ? removedItems(params, b.params, asking.params) : [];
  const handled =
    isApiError(save.error) &&
    (save.error.details ?? []).some((d) => Array.isArray(d.loc) && d.loc[1] === 'removed_items');
  return (
    <Modal
      open
      wide
      title={ti('s3.olist.editTitle', { name: l10n(b.template_name, i18n.language) })}
      onClose={onClose}
      testId="params-edit-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            disabled={!tpl.data || invalid || !edited}
            busy={save.isPending && !asking}
            onClick={onSave}
            data-testid="params-edit-save"
          >
            {ti('s3.olist.save')}
          </Button>
        </>
      }
    >
      {tpl.isLoading && <Loading />}
      <ErrorBox error={tpl.error} />
      {tpl.data && (
        <ParamsForm
          extras={extras}
          params={params}
          values={values}
          onChange={setEdited}
          serverErrors={serverParamErrors(save.error)}
          error={save.error}
        />
      )}
      {!handled && !Object.keys(serverParamErrors(save.error)).length && (
        <ErrorBox
          error={
            // errors at a parameter (an item, a list's cap) are shown at that parameter
            isApiError(save.error) &&
            (save.error.details ?? []).some(
              (d) => Array.isArray(d.loc) && d.loc[0] === 'body' && d.loc[1] === 'params',
            )
              ? null
              : save.error
          }
        />
      )}
      {asking && (
        <Modal
          open
          title={ti('s3.olist.removedTitle')}
          onClose={() => setAsking(null)}
          testId="removed-items-dialog"
          footer={
            <>
              <Button onClick={() => setAsking(null)}>{ti('dash.set.cancel')}</Button>
              <Button
                variant={choice === 'delete' ? 'danger' : 'primary'}
                busy={save.isPending}
                onClick={() => {
                  const body = { ...asking, removed_items: choice };
                  setAsking(null);
                  save.mutate(body);
                }}
                data-testid="removed-items-do"
              >
                {ti('s3.olist.save')}
              </Button>
            </>
          }
        >
          <div className="grid gap-3">
            <p className="m-0 text-[13.5px]">{ti('s3.olist.removedBody')}</p>
            <ul
              className="m-0 grid list-none gap-1 p-0 text-[13.5px]"
              data-testid="removed-items-list"
            >
              {askingRemoved.map((r) =>
                r.ids.map((x) => (
                  <li key={`${r.key}-${x}`} data-testid="removed-item" data-id={x}>
                    <bdi dir="ltr" className="font-mono text-[12.5px]">
                      {x}
                    </bdi>
                  </li>
                )),
              )}
            </ul>
            <div
              role="radiogroup"
              className="grid gap-1.5 text-[14px]"
              data-testid="removed-items-choice"
            >
              {(['pause', 'keep', 'delete'] as const).map((c) => (
                <label key={c} className="flex items-start gap-2">
                  <input
                    type="radio"
                    className={RADIO}
                    name="removed-items"
                    checked={choice === c}
                    onChange={() => setChoice(c)}
                  />
                  <span>
                    {ti(`s3.olist.removed.${c}`)}
                    <span className="block text-xs text-ink-muted">
                      {ti(`s3.olist.removedHint.${c}`)}
                    </span>
                  </span>
                </label>
              ))}
            </div>
            <p className="m-0 text-xs text-ink-muted">{ti('s3.olist.idChange')}</p>
          </div>
        </Modal>
      )}
    </Modal>
  );
}
