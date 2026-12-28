"""Amazon S3 mock (ListObjectsV2, GetObject) for the 1.10.0 VPC Flow Logs tests
(docs/architecture.md § 15.2.16). Mounted on the shared Starlette app of the Bedrock mock
(`tests/sim/bedrock/mock_bedrock.py`), path-style addressing (`/<bucket>/<key>`, as an `s3`
endpoint override gives).

Every request is SigV4-verified with botocore's **S3** signer (path not normalised,
`x-amz-content-sha256` checked). Model per bucket (`MockS3.bucket(...)` / `configure`):

    {"owner": "123456789010", "region": "eu-west-1",
     "principals": None | [role ARN],      # bucket policy: who may read (None: everyone)
     "objects": {key: {"body": bytes, "etag": str, "kms_denied": bool}}}

Answers: `AccessDenied` (policy, KMS, wrong expected owner), `NoSuchBucket`, 301
`PermanentRedirect` with `x-amz-bucket-region` for a request signed for another region,
injected `throttle` (503 SlowDown) / `error` (500) / `get_error` (500 on GetObject) / `truncate` (half the body) modes. A request
that is neither ListObjectsV2 nor GetObject is answered 405 and recorded `forbidden: true` —
the flow-log client's allowlist must never let one through (tests assert none arrived)."""

from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import parse_qs, quote_plus

from starlette.requests import Request
from starlette.responses import Response

NS = "http://s3.amazonaws.com/doc/2006-03-01/"
LIST_KEYS = {"list-type", "prefix", "delimiter", "start-after", "continuation-token", "max-keys",
             "encoding-type"}


def default_config() -> dict[str, Any]:
    return {"buckets": {}, "modes": {}, "page_size": 1000}


def _err(status: int, code: str, message: str, headers: dict[str, str] | None = None) -> Response:
    body = (f'<?xml version="1.0" encoding="UTF-8"?><Error><Code>{code}</Code>'
            f"<Message>{message}</Message></Error>")
    return Response(body, status_code=status, media_type="application/xml", headers=headers or {})


def etag_of(body: bytes) -> str:
    return '"' + hashlib.md5(body).hexdigest() + '"'  # noqa: S324 - S3's ETag


def put_object(state: Any, bucket: str, key: str, body: bytes, **kw: Any) -> None:
    b = state.s3["buckets"][bucket]
    b["objects"][key] = {"body": body, "etag": kw.get("etag") or etag_of(body),
                         "kms_denied": bool(kw.get("kms_denied"))}


def take(state: Any, name: str) -> bool:
    with state.lock:
        n = state.s3["modes"].get(name, 0)
        if n:
            state.s3["modes"][name] = n - 1
            return True
    return False


def _verify(state: Any, request: Request, path: str, query: str, body: bytes) -> tuple[bool, str, dict]:
    import datetime as dt

    import sigv4_check  # noqa: PLC0415
    from botocore.auth import S3SigV4Auth
    from botocore.credentials import Credentials

    headers = dict(request.headers)
    a = sigv4_check.parse_auth(headers.get("authorization"))
    if not a or a["service"] != "s3":
        return False, "missing or wrong SigV4 scope", {}
    info = {"region": a["region"], "access_key_id": a["key"]}
    sec = state.lookup_secret(a["key"])
    if sec is None:
        return False, "InvalidAccessKeyId", info
    secret, token, expired = sec
    if token is not None and headers.get("x-amz-security-token") != token:
        return False, "InvalidToken", info
    if expired:
        return False, "ExpiredToken", info
    for need in ("host", "x-amz-date", "x-amz-content-sha256", "x-amz-expected-bucket-owner"):
        if need not in a["signed_headers"]:
            return False, f"{need} must be signed", info
    if headers.get("x-amz-content-sha256") != hashlib.sha256(body).hexdigest():
        return False, "XAmzContentSHA256Mismatch", info
    req = sigv4_check._aws_request(request.method, headers.get("host", ""), path, query, headers,
                                   a["signed_headers"], body)
    req.context["timestamp"] = headers.get("x-amz-date", "")
    auth = S3SigV4Auth(Credentials(a["key"], secret, token), "s3", a["region"])
    want = auth.signature(auth.string_to_sign(req, auth.canonical_request(req)), req)
    if want != a["signature"]:
        return False, "SignatureDoesNotMatch", info
    t = dt.datetime.strptime(headers.get("x-amz-date", ""), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
    if abs((state.now() - t).total_seconds()) > 300:
        return False, "RequestTimeTooSkewed", info
    return True, "ok", info


def make_handler(state: Any, finish: Any, base_entry: Any) -> Any:
    from mock_sts import role_of  # noqa: PLC0415

    async def s3(request: Request) -> Response:
        body = await request.body()
        raw = request.scope.get("raw_path", b"/").decode("latin-1")
        path, _, q = raw.partition("?")
        query = request.scope.get("query_string", b"").decode("latin-1") or q
        entry = state.record(base_entry(request, "s3", b""))
        bucket_name = request.path_params["bucket"]
        key = request.path_params.get("key")
        params = {k: v[0] for k, v in parse_qs(query, keep_blank_values=True).items()}
        if request.method == "GET" and key is None and params.get("list-type") == "2" and set(params) <= LIST_KEYS:
            entry["op"] = "s3_list_objects_v2"
        elif request.method == "GET" and key and not query:
            entry["op"] = "s3_get_object"
        else:
            entry["op"] = "s3_forbidden"
            entry["forbidden"] = True
            return finish(entry, _err(405, "MethodNotAllowed", "not an allowed operation"))
        ok, why, info = _verify(state, request, path, query, body)
        entry["sig"] = {"ok": ok, "error": None if ok else why}
        entry["region"] = info.get("region")
        if not ok:
            code = why if why in ("InvalidAccessKeyId", "SignatureDoesNotMatch", "ExpiredToken",
                                  "RequestTimeTooSkewed", "InvalidToken") else "AccessDenied"
            return finish(entry, _err(403, code, why))
        if take(state, "throttle"):
            return finish(entry, _err(503, "SlowDown", "Please reduce your request rate."))
        if take(state, "error"):
            return finish(entry, _err(500, "InternalError", "We encountered an internal error."))
        b = state.s3["buckets"].get(bucket_name)
        if b is None:
            return finish(entry, _err(404, "NoSuchBucket", "The specified bucket does not exist"))
        if info.get("region") != b["region"]:
            return finish(entry, _err(301, "PermanentRedirect", "use the right endpoint",
                                      {"x-amz-bucket-region": b["region"]}))
        if request.headers.get("x-amz-expected-bucket-owner") != b["owner"]:
            return finish(entry, _err(403, "AccessDenied", "Access Denied (expected bucket owner)"))
        caller = role_of(state.identity_of(info.get("access_key_id") or "")["arn"])
        entry["caller"] = caller
        if b.get("principals") is not None and caller not in b["principals"]:
            return finish(entry, _err(403, "AccessDenied", "Access Denied"))
        if entry["op"] == "s3_list_objects_v2":
            return finish(entry, _list(state, b, params))
        obj = b["objects"].get(key)
        if obj is None:
            return finish(entry, _err(404, "NoSuchKey", "The specified key does not exist."))
        if take(state, "get_error"):
            return finish(entry, _err(500, "InternalError", "We encountered an internal error."))
        if obj.get("kms_denied"):
            return finish(entry, _err(403, "AccessDenied",
                                      "User is not authorized to perform: kms:Decrypt"))
        data = obj["body"]
        status = 200
        rng = request.headers.get("range")
        if rng and rng.startswith("bytes="):
            a, _, z = rng[6:].partition("-")
            data = data[int(a): int(z) + 1 if z else None]
            status = 206
            entry["range"] = rng
        if take(state, "truncate"):
            data = data[: max(1, len(data) // 2)]
            entry["truncated"] = True
        return finish(entry, Response(data, status_code=status, media_type="text/plain",
                                      headers={"ETag": obj["etag"]}))

    return s3


def _list(state: Any, b: dict[str, Any], p: dict[str, str]) -> Response:
    prefix = p.get("prefix", "")
    delim = p.get("delimiter")
    after = max(p.get("start-after", ""), p.get("continuation-token", ""))
    max_keys = min(int(p.get("max-keys", "1000")), int(state.s3.get("page_size") or 1000))
    url = p.get("encoding-type") == "url"
    enc = (lambda v: quote_plus(v, safe="/")) if url else (lambda v: v)  # noqa: E731
    contents, prefixes, last = [], [], None
    truncated = False
    for k in sorted(b["objects"]):
        if not k.startswith(prefix) or k <= after:
            continue
        rest = k[len(prefix):]
        if delim and delim in rest:
            cp = prefix + rest.split(delim, 1)[0] + delim
            if cp in prefixes or (after and cp <= after):
                continue
            item = ("p", cp)
        else:
            item = ("k", k)
        if len(contents) + len(prefixes) >= max_keys:
            truncated = True
            break
        if item[0] == "p":
            prefixes.append(item[1])
            last = item[1] if not last or item[1] > last else last
        else:
            contents.append(k)
            last = k
    xml = [f'<ListBucketResult xmlns="{NS}"><Name>x</Name><Prefix>{enc(prefix)}</Prefix>'
           f"<KeyCount>{len(contents) + len(prefixes)}</KeyCount><MaxKeys>{max_keys}</MaxKeys>"
           f"<IsTruncated>{'true' if truncated else 'false'}</IsTruncated>"]
    if url:
        xml.append("<EncodingType>url</EncodingType>")
    if truncated and last:
        xml.append(f"<NextContinuationToken>{last}</NextContinuationToken>")
    for k in contents:
        o = b["objects"][k]
        xml.append(f"<Contents><Key>{enc(k)}</Key><LastModified>2026-12-09T00:00:00.000Z"
                   f"</LastModified><ETag>{o['etag']}</ETag><Size>{len(o['body'])}</Size>"
                   "<StorageClass>STANDARD</StorageClass></Contents>")
    for cp in prefixes:
        xml.append(f"<CommonPrefixes><Prefix>{enc(cp)}</Prefix></CommonPrefixes>")
    xml.append("</ListBucketResult>")
    return Response("".join(xml), media_type="application/xml")
