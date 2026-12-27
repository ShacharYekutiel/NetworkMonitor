// [1.11 stage D] (H1) Where the removed SQL Server / Exchange / SharePoint cards' setup actions live
// now: on the application's link in the device's Templates tab (api.md § [1.11 stage D] "H1
// routes"). Only for an admin and only for the three applications' own link (`mssql_instance`,
// `exchange_org`, `sharepoint_farm`); every other link shows nothing new.
import type { TemplateLink } from '../../api/links';
import { EXCHANGE_ORG_TEMPLATE } from '../../api/infraExchange';
import { SHAREPOINT_FARM_TEMPLATE } from '../../api/infraSharePoint';
import { useAuth } from '../../hooks/auth';
import { SQL_TEMPLATE } from '../infra/bindings/SqlBindBlock';
import { ExchangeLinkSetup } from '../infra/exchange/ExchangeLinkSetup';
import { SharePointLinkSetup } from '../infra/sharepoint/SharePointLinkSetup';
import { SqlLinkSetup } from '../infra/sql/SqlLinkSetup';

export const APP_SETUP_TEMPLATES: readonly string[] = [
  SQL_TEMPLATE,
  EXCHANGE_ORG_TEMPLATE,
  SHAREPOINT_FARM_TEMPLATE,
];

export function AppLinkSetup({
  link,
  deviceId,
  deviceName,
}: {
  link: Pick<TemplateLink, 'link_id' | 'schema' | 'template_id'>;
  deviceId: number;
  deviceName: string;
}) {
  const { isAdmin } = useAuth();
  if (!isAdmin || link.schema !== 2 || !APP_SETUP_TEMPLATES.includes(link.template_id)) return null;
  return (
    <div className="grid gap-2 rounded-lg bg-surface-sunken p-3" data-testid="link-setup">
      {link.template_id === SQL_TEMPLATE && <SqlLinkSetup bindingId={link.link_id} />}
      {link.template_id === EXCHANGE_ORG_TEMPLATE && (
        <ExchangeLinkSetup bindingId={link.link_id} deviceId={deviceId} name={deviceName} />
      )}
      {link.template_id === SHAREPOINT_FARM_TEMPLATE && (
        <SharePointLinkSetup bindingId={link.link_id} deviceId={deviceId} name={deviceName} />
      )}
    </div>
  );
}
