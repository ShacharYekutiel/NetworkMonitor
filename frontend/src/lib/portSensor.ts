// [1.8.1] The interface sensor that follows a port's "important" mark (api.md "[1.8.1] Important
// port: automatic interface sensor"): the PUT's `sensor_effect` and the dry-run preview.
import { api } from '../api/client';
import type { Port } from '../api/types';

export type PortSensorRef = { sensor_id: number; name: string };

export type PortSensorEffect = {
  auto_sensor: boolean;
  dry_run: boolean;
  sensor_created: {
    sensor_id: number | null;
    name: string;
    impact: 'critical';
    template_id: string;
    device_template: boolean;
  } | null;
  impact_raised: (PortSensorRef & { old_impact: 'warning' | 'none' })[];
  sensor_deleted: PortSensorRef[];
  sensor_kept: PortSensorRef[];
};

/** `PUT …/importance` answer: the Port plus what happened to its sensor (older servers: none). */
export type PortImportanceOut = Port & { sensor_effect?: PortSensorEffect };

/** Settings key (General › Important ports); a server without it behaves as OFF. */
export const AUTO_SENSOR_KEY = 'important_port_auto_sensor';

const path = (deviceId: number, ifIndex: number) =>
  `/devices/${deviceId}/ports/${ifIndex}/importance`;

export const portSensorApi = {
  set: (deviceId: number, ifIndex: number, important: boolean | null) =>
    api.put<PortImportanceOut>(path(deviceId, ifIndex), { important }),
  preview: (deviceId: number, ifIndex: number, important: boolean | null) =>
    api.post<PortSensorEffect>(`${path(deviceId, ifIndex)}/preview`, { important }),
};

/** The importance change needs the confirmation dialog: it would delete sensors. */
export function needsConfirm(e: PortSensorEffect | null | undefined): boolean {
  return !!e && e.auto_sensor && e.sensor_deleted.length > 0;
}
