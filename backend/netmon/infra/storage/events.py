"""[infra-S2] S2-06 kept import path: the vendor-events writer moved to `netmon.infra.vendor_events`
in [infra-S3] S3-09 (generic: storage EMS and Windows event logs). This module **is** that
module (one object: a monkeypatch through either name patches both)."""

import sys

from netmon.infra import vendor_events as _vendor_events

sys.modules[__name__] = _vendor_events
