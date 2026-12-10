// [1.10.0] owner item 3: a connection failure's plain cause and its "What to check" hints, shown
// wherever a connection error or a connection Test result is shown. The hints reuse the AWS
// hint rendering (`HintItem`: the text in the reader's language, the values to compare, LTR).
import { useTranslation } from 'react-i18next';
import type { NetHint } from '../api/types';
import { apiNetCause, stepsCarryCause } from '../lib/netcause';
import { HintItem } from './HintItem';

export function NetCause({
  cause,
  hints,
  className,
  testId = 'net-cause',
}: {
  cause?: string | null;
  hints?: NetHint[] | null;
  className?: string;
  testId?: string;
}) {
  const { t } = useTranslation();
  const list = hints ?? [];
  if (!cause && list.length === 0) return null;
  return (
    <div
      className={['space-y-1 text-xs text-ink', className].filter(Boolean).join(' ')}
      data-testid={testId}
      data-cause={cause ?? ''}
    >
      {cause && (
        <p dir="auto">
          <span className="font-medium">{t('netcause.title')}: </span>
          {t(`netcause.cause.${cause}`, { defaultValue: cause })}
        </p>
      )}
      {list.length > 0 && (
        <div>
          <p className="font-medium">{t('netcause.whatToCheck')}</p>
          <ul className="list-disc space-y-1.5 ps-4">
            {list.map((h, i) => (
              <HintItem key={`${h.code}-${i}`} h={h} />
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** The cause + hints of an API error (nothing for any other error, nor when its Test steps
 * show them). */
export function ApiNetCause({ error, className }: { error: unknown; className?: string }) {
  const info = apiNetCause(error);
  if (!info || stepsCarryCause(error)) return null;
  return <NetCause cause={info.cause} hints={info.hints} className={className} />;
}
