"""[infra-S4] S4-05 collection of a failover cluster through its member nodes (architecture
§ IT.9.1). Pure: plans and results only (the runtime reads the database and runs the jobs);
under the collector import rule.

- **Never the cluster's own host.** A cluster binding's units are planned on the cluster device
  (`infra_kind = service`), but every job is built on a member node's device, with that node's
  credential, back-off pair, privilege state and session.
- **Collection node.** The ordinary queries run in one node's job: the first node of the
  binding's node order that is usable (not blocked, not in back-off, not inside its retry time
  after a failure). A connect / TLS / authentication / timeout failure moves the same pass to
  the next node at once; the failed node is skipped for `infra_cluster_node_retry_s`, then
  tried again at its place in the order (the order is restored).
- **`each_node` queries** run in every usable member node's own job; their rows gain `node`
  (the node device's name) and are merged into one result per query (the cluster's sensors and
  vendor events see every node's rows). The stored cursor of a node is kept under
  `<query id>@<node device id>` (`schema2.node_cursor_id`): each node result's cursor rides the
  merged result as an empty `ok` result of that id, which the writer stores like any cursor.
- **All nodes unusable** → one failed result naming each node's reason. When the only reason is
  that no node has a WinRM credential (none resolved, or the stored one could not be opened) the
  failure is the single-device one (`auth` / `no_credentials`, never back-off), not a connect
  failure.
- **Credentials are resolved at job time.** Every pass resolves each member node's credential
  afresh (owner finding, RC day: a node is never "no WinRM credentials" from an earlier answer),
  and a node whose job failed for lack of a credential is not put in its retry time: it is asked
  again at the next pass (a credential saved meanwhile is used at once).
- **No member node known** (none linked yet, or every one disabled): the binding is not collected
  at all; its sensors read unknown "no data yet" (`NO_MEMBERS_MESSAGE`), never down.
- The merged result belongs to the cluster device and binding (the writer attributes it to the
  cluster; the collection state of (cluster device, winrm) mirrors the serving node).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from netmon.infra.collector.interface import CollectError, CollectResult, QueryResult

EACH_NODE_FIELD = "node"  # schema2.EACH_NODE_FIELD (kept here: this module stays pure)
NODE_CURSOR_MAX = 64
# a failed node job that moves the pass to the next node (IT.9.1): connect / TLS / auth /
# timeout, and a node blocked by its own privilege state
MOVE_STEPS = frozenset({"connect", "auth", "privileges"})
MOVE_CLASSES = frozenset(
    {"timeout", "tls", "unreachable", "refused", "auth_failed", "no_credentials"}
)
FAILURE_MESSAGE_MAX = 300  # infra_collection_state.error
NO_CREDENTIALS = "no WinRM credentials"  # a node's reason when no credential resolves for it
CREDENTIAL_CLASSES = frozenset({"no_credentials"})  # a node job that failed for lack of one
# the sensors of a cluster binding with no member node to collect through (not a failure)
NO_MEMBERS_MESSAGE = "No data yet: the cluster has no enabled member node to collect through"


@dataclass
class ClusterPlan:
    """A cluster binding's collection: planned on the cluster device, run on its nodes."""

    binding_id: int
    device_id: int  # the cluster device: never contacted
    nodes: list[int] = field(default_factory=list)  # member node devices, collection order
    names: dict[int, str] = field(default_factory=dict)  # node device id -> name


def node_cursor_id(query_id: str, node_device_id: int) -> str:
    """`<query id>@<node device id>` (as `schema2.node_cursor_id`)."""
    out = f"{query_id}@{int(node_device_id)}"
    if len(out) > NODE_CURSOR_MAX:
        raise ValueError(f"cursor id longer than {NODE_CURSOR_MAX} characters")
    return out


def collection_order(
    order: Iterable[int], members: Iterable[int], names: Mapping[int, str]
) -> list[int]:
    """The binding's node order (ids that are not member devices skipped), then the members
    not in it, by name then id."""
    member_set = set(members)
    out: list[int] = []
    for did in order:
        if did in member_set and did not in out:
            out.append(int(did))
    rest = sorted(member_set - set(out), key=lambda d: ((names.get(d) or "").lower(), d))
    return out + rest


def moves_on(res: CollectResult) -> bool:
    """Whether a node's failed job moves the pass to the next node."""
    if res.outcome != "failed":
        return False
    err = res.error
    if err is None:
        return True
    return err.step in MOVE_STEPS or err.cls in MOVE_CLASSES


def lacks_credential(res: CollectResult) -> bool:
    """Whether a node's failed job failed for lack of a usable credential (configuration, not a
    node failure: no retry time)."""
    return res.outcome == "failed" and res.error is not None and res.error.cls in CREDENTIAL_CLASSES


def reason_of(res: CollectResult) -> str:
    err = res.error
    if err is None:
        return "collection failed"
    return err.message or err.cls


def all_failed(
    cluster: ClusterPlan,
    reasons: list[tuple[int, str]],
    started: str,
    finished: str,
    job_id: str,
    *,
    no_credentials: bool = False,
) -> CollectResult:
    """One failed result for the cluster naming each node's reason. `no_credentials`: every node
    lacked a credential — the single-device failure (`auth` / `no_credentials`)."""
    if reasons:
        text = "; ".join(f"{cluster.names.get(d, str(d))}: {r}" for d, r in reasons)
    else:
        text = "no member node to collect through"
    msg = f"No node could collect the cluster ({text})"
    if len(msg) > FAILURE_MESSAGE_MAX:
        msg = msg[: FAILURE_MESSAGE_MAX - 1] + "…"
    return CollectResult(
        job_id,
        "winrm",
        cluster.device_id,
        started,
        finished,
        "failed",
        error=CollectError("auth", "no_credentials", msg)
        if no_credentials and reasons
        else CollectError("connect", "all_nodes_failed", msg),
    )


def merge(
    cluster: ClusterPlan,
    serving: CollectResult | None,
    serving_node: int | None,
    node_results: Mapping[int, CollectResult],
    each_node: Iterable[str],
    *,
    started: str,
    finished: str,
    reasons: list[tuple[int, str]] | None = None,
    no_credentials: bool = False,
) -> CollectResult:
    """The cluster's result of one pass: the ordinary query results of the serving node's job,
    and per `each_node` query one result with every node's rows (`node` added; `ok` when at
    least one node answered it; truncated when one was), plus each node's cursor as an empty
    `ok` result `<query id>@<node>`. `node_results` holds every node job of the pass, the
    serving node's included."""
    each = list(dict.fromkeys(each_node))
    each_set = set(each)
    results: list[QueryResult] = []
    incomplete = False  # a node's each_node query failed while others answered it
    if serving is not None:
        results.extend(r for r in serving.results if r.query_id not in each_set)
    for qid in each:
        parts: list[tuple[int, QueryResult]] = []
        for nid in cluster.nodes:
            nres = node_results.get(nid)
            if nres is None:
                continue
            r = next((x for x in nres.results if x.query_id == qid), None)
            if r is not None:
                parts.append((nid, r))
        if not parts:
            continue
        ok = [(nid, r) for nid, r in parts if r.status == "ok"]
        incomplete = incomplete or len(ok) < len(parts)
        name = {nid: cluster.names.get(nid, str(nid)) for nid, _ in parts}
        if ok:
            rows = [{**row, EACH_NODE_FIELD: name[nid]} for nid, r in ok for row in r.rows]
            failed = [
                f"{name[nid]}: {r.message or r.status}" for nid, r in parts if r.status != "ok"
            ]
            results.append(
                QueryResult(
                    qid,
                    cluster.binding_id,
                    "ok",
                    rows=rows,
                    truncated=any(r.truncated for _, r in ok),
                    message="; ".join(failed) or None,
                    duration_ms=max(r.duration_ms for _, r in ok),
                    skipped=sum(r.skipped for _, r in ok),
                )
            )
        else:
            first = parts[0][1]
            msg = "; ".join(f"{name[nid]}: {r.message or r.status}" for nid, r in parts)
            results.append(
                QueryResult(
                    qid, cluster.binding_id, first.status, message=msg[:FAILURE_MESSAGE_MAX]
                )
            )
        for nid, r in ok:
            if r.cursor is not None and not r.truncated:
                results.append(
                    QueryResult(node_cursor_id(qid, nid), cluster.binding_id, "ok", cursor=r.cursor)
                )
    if serving is None:  # every node unusable for the ordinary queries
        base = all_failed(
            cluster, reasons or [], started, finished, "", no_credentials=no_credentials
        )
        return replace(base, results=results)
    outcome = serving.outcome
    if outcome == "ok" and (incomplete or any(r.status != "ok" for r in results)):
        outcome = "partial"
    return CollectResult(
        serving.job_id,
        "winrm",
        cluster.device_id,
        started,
        finished,
        outcome,
        error=serving.error,
        auth_failed=False,  # a node's authentication counts on the node, never the cluster
        results=results,
        facts=None,  # the node's privilege report belongs to the node
    )


def strip_cursor_ids(results: Iterable[QueryResult]) -> list[QueryResult]:
    """The merged results without the per-node cursor carriers (for the query status)."""
    return [r for r in results if "@" not in r.query_id]


def node_problem(
    node: int,
    *,
    retry_until: float | None,
    now: float,
    blocked: str | None,
    has_credential: bool,
) -> str | None:
    """Why a node cannot serve now (None: usable)."""
    if not has_credential:
        return NO_CREDENTIALS
    if blocked:
        return blocked
    if retry_until is not None and now < retry_until:
        return "failed recently; tried again later"
    return None
