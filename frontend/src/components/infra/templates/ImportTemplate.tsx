// [infra-F0] F0-F2: template import (architecture § IT.3.12, api.md POST /api/device-templates/import):
// choose a file → dry run (the safety summary, or the refusal messages with their paths) → confirm
// (replace an existing user template / override a built-in one only when ticked) → saved. The file
// is read in the browser and sent as text; nothing is stored before the confirmation.
import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { isApiError } from '../../../api/client';
import { qk } from '../../../api/endpoints';
import {
  infraApi,
  TEMPLATE_IMPORT_MAX_CHARS,
  type TemplateImportPreview,
} from '../../../api/infra';
import { useInfraAreasOn } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { useToast } from '../../toast';
import { Button, Checkbox, ErrorBox, Field, Modal, Notice } from '../../ui';
import { INFRA_PROTECTIONS_ANCHOR } from '../settings/InfraProtections';
import { SafetySummaryView } from './SafetySummaryView';

type Picked = { name: string; content: string };

export function ImportTemplateDialog({ onClose }: { onClose: () => void }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const toast = useToast();
  const qc = useQueryClient();
  const [file, setFile] = useState<Picked | null>(null);
  const [tooBig, setTooBig] = useState(false);
  const [preview, setPreview] = useState<TemplateImportPreview | null>(null);
  const [replace, setReplace] = useState(false);

  const check = useMutation({
    mutationFn: (f: Picked) => infraApi.importPreview(f.name, f.content),
    onSuccess: (p) => {
      setPreview(p);
      setReplace(false);
    },
  });
  const save = useMutation({
    // the request is built by the click handler (see ImportWizard: `useMutation` takes a new
    // `mutationFn` only in a passive effect, so one reading state could send the previous render's)
    mutationFn: (a: { file: Picked; digest: string; replace: boolean }) =>
      infraApi.importApply(a.file.name, a.file.content, a.digest, a.replace),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.deviceTemplates });
      void qc.invalidateQueries({ queryKey: ['deviceTemplate'] });
      toast.push('success', ti('f0.tpl.imp.saved'));
      onClose();
    },
  });

  const pick = async (f: File | undefined) => {
    setPreview(null);
    save.reset();
    check.reset();
    if (!f) return setFile(null);
    const content = await f.text();
    if (content.length > TEMPLATE_IMPORT_MAX_CHARS) {
      setTooBig(true);
      return setFile(null);
    }
    setTooBig(false);
    const p = { name: f.name, content };
    setFile(p);
    check.mutate(p);
  };

  const exists = preview?.exists ?? 'none';
  const needsReplace = exists !== 'none';
  const canSave = !!preview?.ok && (!needsReplace || replace);
  const saveErr = save.error;
  const saveMsg =
    isApiError(saveErr) && saveErr.code === 'import_digest_mismatch'
      ? ti('f0.tpl.imp.stale')
      : isApiError(saveErr) && saveErr.code === 'conflict'
        ? ti('f0.tpl.imp.needReplace')
        : null;

  return (
    <Modal
      open
      wide
      title={ti('f0.tpl.imp.title')}
      onClose={onClose}
      testId="tpl-import"
      footer={
        <>
          <Button onClick={onClose}>{ti('f0.tpl.imp.cancel')}</Button>
          {saveMsg && file && (
            <Button onClick={() => check.mutate(file)} busy={check.isPending}>
              {ti('f0.tpl.imp.again')}
            </Button>
          )}
          <Button
            variant="primary"
            disabled={!canSave}
            busy={save.isPending}
            onClick={() =>
              file && preview && save.mutate({ file, digest: preview.digest, replace })
            }
            data-testid="tpl-import-save"
          >
            {ti('f0.tpl.imp.save')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        <Field label={ti('f0.tpl.imp.file')}>
          <input
            type="file"
            accept=".yaml,.yml,.json"
            data-testid="tpl-import-file"
            onChange={(e) => void pick(e.target.files?.[0])}
            className="text-sm"
          />
        </Field>
        {tooBig && <Notice tone="warning">{ti('f0.tpl.imp.tooBig')}</Notice>}
        {check.isPending && (
          <p className="m-0 text-sm text-ink-muted">{ti('f0.tpl.imp.checking')}</p>
        )}
        {isApiError(check.error) && check.error.code === 'feature_disabled' ? (
          <Notice tone="warning">{ti('f0.tpl.imp.off')}</Notice>
        ) : (
          <ErrorBox error={check.error} />
        )}
        {preview && !preview.ok && (
          <div role="alert" data-testid="tpl-import-errors" className="grid gap-1 text-[13.5px]">
            <b>{ti('f0.tpl.imp.errors')}</b>
            <ul className="m-0 grid gap-1 ps-5">
              {preview.errors.map((e, i) => (
                <li key={i} data-testid="tpl-import-error">
                  {e.path && (
                    <>
                      <code dir="ltr">{e.path}</code>
                      {': '}
                    </>
                  )}
                  <bdi dir="auto">
                    {(e.message_l10n &&
                      (i18n.language === 'he' ? e.message_l10n.he : e.message_l10n.en)) ||
                      e.message}
                  </bdi>
                  {/* IT-X4: a refusal for user SQL links to the switch */}
                  {e.message.includes('infra_user_sql_allowed') && (
                    <>
                      {' — '}
                      <Link
                        to={`/settings?tab=features#${INFRA_PROTECTIONS_ANCHOR}`}
                        onClick={onClose}
                        className="font-medium text-accent-ink hover:underline"
                        data-testid="tpl-import-usersql-link"
                      >
                        {ti('f0.tpl.imp.userSqlLink')}
                      </Link>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}
        {preview?.ok && (
          <>
            {preview.summary ? (
              <SafetySummaryView s={preview.summary} />
            ) : (
              <Notice tone="info">{ti('f0.tpl.imp.schema1')}</Notice>
            )}
            {needsReplace && (
              <div className="grid gap-1.5" data-testid="tpl-import-exists" data-exists={exists}>
                <Notice tone="warning">
                  {exists === 'builtin'
                    ? ti('f0.tpl.imp.existsBuiltin')
                    : ti('f0.tpl.imp.existsUser')}
                </Notice>
                <Checkbox
                  label={ti('f0.tpl.imp.replace')}
                  checked={replace}
                  onChange={setReplace}
                />
              </div>
            )}
          </>
        )}
        {saveMsg ? <Notice tone="warning">{saveMsg}</Notice> : <ErrorBox error={saveErr} />}
      </div>
    </Modal>
  );
}

/** "Import" on the Templates page: admins, while an infra area is ON (else the endpoint is 409). */
export function ImportTemplateButton() {
  const ti = useInfraT();
  const on = useInfraAreasOn();
  const [open, setOpen] = useState(false);
  if (!on) return null;
  return (
    <>
      <Button onClick={() => setOpen(true)} data-testid="tpl-import-open">
        {ti('f0.tpl.import')}
      </Button>
      {open && <ImportTemplateDialog onClose={() => setOpen(false)} />}
    </>
  );
}
