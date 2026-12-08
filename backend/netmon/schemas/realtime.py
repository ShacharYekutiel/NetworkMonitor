"""[ws-burst] WebSocket outbox settings in `PUT /api/settings` (data-model "[ws-burst]")."""

from __future__ import annotations

from pydantic import BaseModel, Field

# bounds documented in data-model.md § [ws-burst]
QUEUE_MAX_MIN, QUEUE_MAX_MAX = 100, 100_000
SEND_TIMEOUT_MIN_S, SEND_TIMEOUT_MAX_S = 5, 600


class RealtimeSettingsMixin(BaseModel):
    ws_queue_max_frames: int | None = Field(default=None, ge=QUEUE_MAX_MIN, le=QUEUE_MAX_MAX)
    ws_send_timeout_s: int | None = Field(
        default=None, ge=SEND_TIMEOUT_MIN_S, le=SEND_TIMEOUT_MAX_S
    )
