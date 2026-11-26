// [grouping] /device-incidents/:id — one device incident (viewer and admin).
import { useQuery } from '@tanstack/react-query';
import { useParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../api/endpoints';
import { DeviceIncidentDetail } from '../components/grouping/DeviceIncidentDetail';
import { BackLink, ErrorBox, Loading, PageHeader } from '../components/ui';

export function DeviceIncidentPage() {
  const { id: idParam } = useParams();
  const id = Number(idParam);
  const { t } = useTranslation();
  const q = useQuery({
    queryKey: qk.deviceIncident(id),
    queryFn: () => endpoints.deviceIncident(id),
    enabled: Number.isInteger(id) && id > 0,
  });
  return (
    <div>
      <PageHeader
        breadcrumbs={<BackLink to="/device-incidents" label={t('di.title')} />}
        title={t('di.detailTitle', { id })}
        subtitle={
          q.data && (
            <bdi dir="ltr" className="font-display">
              {q.data.device_name}
            </bdi>
          )
        }
      />
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {q.data && <DeviceIncidentDetail incident={q.data} />}
    </div>
  );
}
