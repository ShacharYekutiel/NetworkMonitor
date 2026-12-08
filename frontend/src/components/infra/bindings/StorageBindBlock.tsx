// [infra-S2] S2-F2: the `storage` block of the bind dialog for `netapp_ontap` (api.md § [infra-S2]
// `BindingPreview.storage` and the apply body `storage: {accept_risk_digest?}`): what was read (ONTAP
// version, cluster name) with the version / support badge, the account scope (an SVM account gives
// a partial binding: the server's line says what is not visible), the privilege report with the
// explicit "I accept the risk" step for an account that can change the cluster (S1 decision 4
// applied to ONTAP: without it the binding is created blocked), the `broad_read` information line,
// and per set what was found, how many get a sensor and when the set's sensor limit was reached.
// A 409 privileges_changed on apply reads the preview again (the dialog does it; this block says so).
import { useTranslation } from 'react-i18next';
import type { BindingSupport, VersionStatus } from '../../../api/infra';
import {
  orderedSets,
  type StorageBindBody,
  type StoragePreview,
  type StoragePreviewCount,
} from '../../../api/infraStorage';
import { serverText, useInfraT } from '../../../i18n/infra';
import { storageSetName } from '../storage/setName';
import { SetCapLine } from '../storage/SetCapLine';
import { formatNumber } from '../../../lib/format';
import { Banner } from '../../kit';
import { Checkbox, Notice } from '../../ui';
import { AccountScopeText, StorageFailureText } from '../credentials/StorageTestDialog';
import { useAuth } from '../../../hooks/auth';
import { PrivilegeReportView } from '../vsphere/PrivilegeReport';
import { SupportText } from './SupportText';
import { VersionBadge } from './VersionBadge';

/** What the user chose in the block (kept by the dialog; reset with every new preview). */
export type StorageBindChoice = { acceptRisk: boolean };

export function initialStorageChoice(): StorageBindChoice {
  return { acceptRisk: false };
}

/** The apply body's `storage` key: the digest only for an excess account the user accepted. */
export function storageBindBody(p: StoragePreview, c: StorageBindChoice): StorageBindBody {
  return p.privileges.state === 'excess' && c.acceptRisk && p.privileges.digest
    ? { accept_risk_digest: p.privileges.digest }
    : {};
}

function SetCount({ set, c }: { set: string; c: StoragePreviewCount }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const name = storageSetName(ti, set);
  return (
    <li className="grid gap-0.5" data-testid="sto-bind-set" data-set={set} data-capped={c.capped}>
      <span>
        <b dir="auto">{name}</b>
        {': '}
        {c.rows === 0
          ? ti('f0.bind.nothingFound')
          : ti('s2.bind.found', {
              count: c.rows,
              n: formatNumber(c.rows, 0),
            })}
        {c.rows > 0 && (
          <span className="text-ink-muted">
            {' — '}
            {c.with_sensor === 0
              ? ti('s2.bind.noSensor')
              : c.with_sensor === c.rows
                ? ti('s2.bind.eachSensor')
                : ti('s2.bind.someSensor', {
                    count: c.with_sensor,
                    n: formatNumber(c.with_sensor, 0),
                  })}
          </span>
        )}
      </span>
      {c.capped && c.cap && <SetCapLine cap={c.cap} admin={isAdmin} testId="sto-bind-capped" />}
      {/* an answer without `cap` (before c26d694): the counts only */}
      {c.capped && !c.cap && (
        <span className="text-[13px] text-status-warning" data-testid="sto-bind-capped">
          {ti('s2.bind.capped', {
            set: name,
            with_sensor: formatNumber(c.with_sensor, 0),
            rows: formatNumber(c.rows, 0),
          })}
        </span>
      )}
    </li>
  );
}

export function StorageBindBlock({
  preview: p,
  versionStatus,
  support,
  value,
  onChange,
  privilegesChanged,
}: {
  preview: StoragePreview;
  /** the preview's version status and vendor support (BindingPreview top level) */
  versionStatus: VersionStatus | null;
  support: BindingSupport | null | undefined;
  value: StorageBindChoice;
  onChange: (c: StorageBindChoice) => void;
  /** the apply answered 409 privileges_changed and the preview was read again */
  privilegesChanged?: boolean;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const excess = p.privileges.state === 'excess';
  const partial = p.account.partial_text
    ? serverText('', p.account.partial_text, i18n.language)
    : '';
  const sets = orderedSets(Object.keys(p.counts));
  return (
    <div className="grid gap-5 rounded-xl border border-line p-4" data-testid="sto-bind">
      <div className="grid gap-1.5">
        <h3 className="m-0 text-[15px] font-semibold">{ti('s2.bind.title')}</h3>
        {p.about ? (
          <p
            className="m-0 flex flex-wrap items-center gap-2 text-[13.5px]"
            data-testid="sto-bind-about"
          >
            <bdi dir="ltr">
              {ti('s2.about', { version: p.about.version, cluster: p.about.cluster_name })}
            </bdi>
            <VersionBadge status={versionStatus} phase={support?.phase} />
            <SupportText support={support} />
          </p>
        ) : (
          <Notice tone="warning" className="text-[13px]">
            <span data-testid="sto-bind-nologin" className="grid gap-1">
              <span>{ti('s2.bind.noLogin')}</span>
              {p.about_error && (
                <StorageFailureText
                  reason={p.about_error.reason}
                  message={p.about_error.message_l10n}
                  testId="sto-bind-about-error"
                />
              )}
            </span>
          </Notice>
        )}
        {p.account.scope && (
          <p className="m-0 text-[13.5px]">
            <AccountScopeText scope={p.account.scope} svm={p.account.svm} />
          </p>
        )}
        {partial && (
          <Notice tone="neutral" className="text-[13px]">
            <span data-testid="sto-bind-partial">{partial}</span>
          </Notice>
        )}
      </div>

      {privilegesChanged && (
        <Banner tone="warn" title={ti('s2.bind.accept.changed')}>
          <span data-testid="sto-bind-priv-changed" />
        </Banner>
      )}
      <PrivilegeReportView report={p.privileges} source="storage" />
      {excess && (
        <div
          className="grid gap-2 rounded-lg bg-status-down-soft px-4 py-3"
          data-testid="sto-bind-accept"
        >
          <b className="text-[14px]">{ti('s2.bind.accept.title')}</b>
          <p className="m-0 text-[13px]">{ti('s2.bind.accept.body')}</p>
          <Checkbox
            label={ti('s2.bind.accept.check')}
            checked={value.acceptRisk}
            disabled={!p.privileges.digest}
            onChange={(v) => onChange({ ...value, acceptRisk: v })}
          />
          {!value.acceptRisk && (
            <p
              className="m-0 text-[13px] font-medium"
              data-testid="sto-bind-blocked-note"
              data-blocking={p.privileges.blocking}
            >
              {p.privileges.blocking
                ? ti('s2.bind.accept.blockedNote')
                : ti('s2.bind.accept.warnNote')}
            </p>
          )}
        </div>
      )}

      {sets.length > 0 && (
        <section className="grid gap-2" data-testid="sto-bind-sets">
          <h3 className="m-0 text-[15px] font-semibold">{ti('s2.bind.setsTitle')}</h3>
          <ul className="m-0 grid list-none gap-1.5 p-0 text-[14px]">
            {sets.map((s) => (
              <SetCount key={s} set={s} c={p.counts[s]} />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
