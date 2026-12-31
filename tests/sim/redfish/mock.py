"""[1.11 stage E] A Redfish service mock for the collector's tests (standard library only).

DMTF-shaped synthetic fixtures (DSP0266 / the DSP8010 schemas; no vendor's data): a service
root, one ComputerSystem, one Manager and one Chassis, in two profiles:

- ``legacy``: Chassis → ``Thermal`` (Temperatures[], Fans[]) and ``Power`` (PowerSupplies[],
  PowerControl[]), the deprecated resources most BMCs serve;
- ``modern``: Chassis → ``ThermalSubsystem`` (Fans collection), ``PowerSubsystem``
  (PowerSupplies collection), ``Sensors`` (ReadingType Temperature), ``EnvironmentMetrics``.

HTTPS with a per-run self-signed certificate (``openssl`` CLI); basic authentication with the
per-run password the test passes in (never stored). Every request is recorded (method, path) so a
test proves that only GET was ever sent; any other method answers 405.
"""

from __future__ import annotations

import base64
import json
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

R = "/redfish/v1"


def _status(health: str = "OK", state: str = "Enabled") -> dict[str, str]:
    return {"Health": health, "State": state}


def fixtures(profile: str, members: int = 1) -> dict[str, dict[str, Any]]:
    docs: dict[str, dict[str, Any]] = {
        R: {
            "@odata.id": R,
            "RedfishVersion": "1.15.0",
            "Systems": {"@odata.id": f"{R}/Systems"},
            "Managers": {"@odata.id": f"{R}/Managers"},
            "Chassis": {"@odata.id": f"{R}/Chassis"},
        },
        f"{R}/Systems": {
            "Members": [{"@odata.id": f"{R}/Systems/{i}"} for i in range(1, members + 1)]
        },
        f"{R}/Managers": {"Members": [{"@odata.id": f"{R}/Managers/bmc"}]},
        f"{R}/Managers/bmc": {
            "Id": "bmc", "Name": "Manager", "ManagerType": "BMC", "FirmwareVersion": "1.2.3",
            "Status": _status(),
        },
        f"{R}/Chassis": {"Members": [{"@odata.id": f"{R}/Chassis/1"}]},
    }  # fmt: skip
    for i in range(1, members + 1):
        docs[f"{R}/Systems/{i}"] = {
            "Id": str(i), "Name": f"System {i}", "PowerState": "On",
            "Manufacturer": "Example", "Model": "Model X", "SerialNumber": f"SN{i}",
            "BiosVersion": "2.0", "Status": {**_status(), "HealthRollup": "Warning"},
            "ProcessorSummary": {"Count": 2, "Status": _status()},
            "MemorySummary": {"TotalSystemMemoryGiB": 128, "Status": _status()},
        }  # fmt: skip
    chassis: dict[str, Any] = {"@odata.id": f"{R}/Chassis/1", "Id": "1", "Name": "Chassis"}
    if profile == "legacy":
        chassis["Thermal"] = {"@odata.id": f"{R}/Chassis/1/Thermal"}
        chassis["Power"] = {"@odata.id": f"{R}/Chassis/1/Power"}
        docs[f"{R}/Chassis/1/Thermal"] = {
            "Temperatures": [
                {"MemberId": "0", "Name": "CPU1 Temp", "ReadingCelsius": 54,
                 "UpperThresholdNonCritical": 85, "UpperThresholdCritical": 95,
                 "Status": _status()},
                {"MemberId": "1", "Name": "Inlet Temp", "ReadingCelsius": 41,
                 "UpperThresholdCritical": 42, "Status": _status("Warning")},
                {"MemberId": "2", "Name": "Absent", "Status": _status("OK", "Absent")},
            ],
            "Fans": [
                {"MemberId": "0", "Name": "Fan1", "Reading": 6000, "ReadingUnits": "RPM",
                 "Status": _status()},
            ],
        }  # fmt: skip
        docs[f"{R}/Chassis/1/Power"] = {
            "PowerSupplies": [
                {"MemberId": "0", "Name": "PSU1", "PowerCapacityWatts": 800,
                 "LastPowerOutputWatts": 210, "Status": _status()},
                {"MemberId": "1", "Name": "PSU2", "Status": _status("Critical")},
            ],
            "PowerControl": [{"MemberId": "0", "Name": "System", "PowerConsumedWatts": 230}],
        }  # fmt: skip
    else:
        chassis["ThermalSubsystem"] = {"@odata.id": f"{R}/Chassis/1/ThermalSubsystem"}
        chassis["PowerSubsystem"] = {"@odata.id": f"{R}/Chassis/1/PowerSubsystem"}
        chassis["Sensors"] = {"@odata.id": f"{R}/Chassis/1/Sensors"}
        chassis["EnvironmentMetrics"] = {"@odata.id": f"{R}/Chassis/1/EnvironmentMetrics"}
        docs[f"{R}/Chassis/1/ThermalSubsystem"] = {
            "Fans": {"@odata.id": f"{R}/Chassis/1/ThermalSubsystem/Fans"}
        }
        docs[f"{R}/Chassis/1/ThermalSubsystem/Fans"] = {
            "Members": [{"@odata.id": f"{R}/Chassis/1/ThermalSubsystem/Fans/1"}]
        }
        docs[f"{R}/Chassis/1/ThermalSubsystem/Fans/1"] = {
            "Id": "1", "Name": "Fan1", "SpeedPercent": {"Reading": 40}, "Status": _status(),
        }  # fmt: skip
        docs[f"{R}/Chassis/1/PowerSubsystem"] = {
            "PowerSupplies": {"@odata.id": f"{R}/Chassis/1/PowerSubsystem/PowerSupplies"}
        }
        docs[f"{R}/Chassis/1/PowerSubsystem/PowerSupplies"] = {
            "Members": [{"@odata.id": f"{R}/Chassis/1/PowerSubsystem/PowerSupplies/1"}]
        }
        docs[f"{R}/Chassis/1/PowerSubsystem/PowerSupplies/1"] = {
            "Id": "1", "Name": "PSU1", "PowerCapacityWatts": 1100, "Status": _status(),
        }  # fmt: skip
        docs[f"{R}/Chassis/1/Sensors"] = {
            "Members": [
                {"@odata.id": f"{R}/Chassis/1/Sensors/CPU1Temp"},
                {"@odata.id": f"{R}/Chassis/1/Sensors/PSU1Volt"},
            ]
        }
        docs[f"{R}/Chassis/1/Sensors/CPU1Temp"] = {
            "Id": "CPU1Temp", "Name": "CPU1 Temp", "ReadingType": "Temperature", "Reading": 61,
            "Thresholds": {"UpperCaution": {"Reading": 85}, "UpperCritical": {"Reading": 95}},
            "Status": _status(),
        }  # fmt: skip
        docs[f"{R}/Chassis/1/Sensors/PSU1Volt"] = {
            "Id": "PSU1Volt", "Name": "PSU1 Voltage", "ReadingType": "Voltage", "Reading": 12.1,
            "Status": _status(),
        }  # fmt: skip
        docs[f"{R}/Chassis/1/EnvironmentMetrics"] = {"PowerWatts": {"Reading": 315}}
    docs[f"{R}/Chassis/1"] = chassis
    return docs


def make_cert(directory: Path) -> tuple[Path, Path]:
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(  # noqa: S603
        [  # noqa: S607
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "1",
            "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return cert, key


class RedfishMock:
    def __init__(self, directory: Path, password: str, profile: str = "legacy", members: int = 1):
        self.docs = fixtures(profile, members)
        self.requests: list[tuple[str, str]] = []
        self.user, self.password = "monitor", password
        cert, key = make_cert(directory)
        self.cert_pem = cert.read_text()
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def _record(self) -> None:
                mock.requests.append((self.command, self.path))

            def _send(self, code: int, body: Any = None) -> None:
                raw = json.dumps(body or {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                self._record()
                want = "Basic " + base64.b64encode(
                    f"{mock.user}:{mock.password}".encode()
                ).decode()
                if self.headers.get("Authorization") != want and self.path != R:
                    self._send(401, {"error": "unauthorized"})
                    return
                doc = mock.docs.get(self.path.rstrip("/") or R)
                self._send(200, doc) if doc is not None else self._send(404, {"error": "nf"})

            def _refuse(self) -> None:
                self._record()
                self._send(405, {"error": "method not allowed"})

            do_POST = do_PATCH = do_PUT = do_DELETE = do_HEAD = _refuse  # noqa: N815

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
