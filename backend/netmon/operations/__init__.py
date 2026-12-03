"""[ops] My operations: one row per long user action (architecture § 18).

`rt.operations` is a `netmon.operations.service.OperationsService`; subsystems use the
`Handle` it returns from `start`. Kinds: `netmon.operations.registry`.
"""

from netmon.operations.service import (
    FileSpec,
    Handle,
    OperationsService,
    ResultRef,
    Target,
    Terminal,
)

__all__ = ["FileSpec", "Handle", "OperationsService", "ResultRef", "Target", "Terminal"]
