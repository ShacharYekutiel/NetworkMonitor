"""[1.10.0] part 2: Amazon S3 `ListObjectsV2` and `GetObject` (architecture § 15.2.4).

Addressing: virtual-hosted (`https://<bucket>.s3.<region>.amazonaws.com/<key>`) unless the
bucket name contains a dot or an `s3` endpoint override is configured → path style
(`<endpoint>/<bucket>/<key>`). Keys are URL-encoded per segment (never parsed as URLs); every
request carries the signed `x-amz-expected-bucket-owner`."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import quote, unquote_plus

import httpx

from netmon.aws import awsxml, endpoints
from netmon.aws import transport as tp
from netmon.aws.credentials import parse_time
from netmon.aws.flowlogs.client import AwsCaller, map_s3
from netmon.aws.sigv4 import uri_encode

MAX_KEYS = 1000


@dataclass
class S3Object:
    key: str
    etag: str
    size: int
    last_modified: datetime | None


@dataclass
class ListPage:
    objects: list[S3Object] = field(default_factory=list)
    prefixes: list[str] = field(default_factory=list)
    truncated: bool = False
    token: str | None = None


def encode_key(key: str) -> str:
    return "/".join(quote(seg, safe="-_.~") for seg in key.split("/"))


class S3Api:
    def __init__(
        self,
        caller: AwsCaller,
        *,
        bucket: str,
        region: str,
        owner: str,
        overrides: list[dict[str, Any]] | None = None,
    ) -> None:
        self.caller = caller
        self.bucket = bucket
        self.region = region
        self.owner = owner
        override = endpoints.override_for("s3", region, overrides)
        if override or "." in bucket:
            base = override or endpoints.endpoint("s3", region)
            self.base = f"{base.rstrip('/')}/{bucket}"
            self.root = f"/{bucket}"
        else:
            if not endpoints.REGION_RE.match(region):
                raise ValueError("invalid AWS region")
            self.base = f"https://{bucket}.s3.{region}.amazonaws.com"
            self.root = "/"
        self.ext = {tp.S3_ROOT_EXT: self.root}

    def _headers(self) -> dict[str, str]:
        return {"x-amz-expected-bucket-owner": self.owner}

    async def list_page(
        self,
        prefix: str,
        *,
        delimiter: str | None = None,
        start_after: str | None = None,
        token: str | None = None,
        max_keys: int = MAX_KEYS,
    ) -> ListPage:
        params = {
            "list-type": "2",
            "prefix": prefix,
            "encoding-type": "url",
            "max-keys": str(max_keys),
        }
        if delimiter:
            params["delimiter"] = delimiter
        if start_after:
            params["start-after"] = start_after
        if token:
            params["continuation-token"] = token
        query = "&".join(f"{uri_encode(k)}={uri_encode(v)}" for k, v in sorted(params.items()))
        url = f"{self.base}{'/' if self.root == '/' else ''}?{query}"
        _, body = await self.caller.call(
            "GET",
            url,
            service="s3",
            region=self.region,
            headers=self._headers(),
            mapper=map_s3,
            extensions=self.ext,
        )
        return parse_list(body, self.caller.max_page_bytes)

    async def get_object(self, key: str, *, range_end: int | None = None) -> httpx.Response:
        h = self._headers()
        if range_end is not None:
            h["Range"] = f"bytes=0-{range_end}"
        url = f"{self.base}/{encode_key(key)}"
        return await self.caller.stream(url, region=self.region, headers=h, extensions=self.ext)


def parse_list(body: bytes, max_bytes: int) -> ListPage:
    try:
        root = awsxml.parse(body, max_bytes=max_bytes)
    except awsxml.XmlError as exc:
        from netmon.aws.errors import make

        raise make("aws_network", host="s3", aws=f"invalid response ({exc})") from None
    url_enc = (root.findtext("EncodingType") or "").strip() == "url"

    def dec(v: str | None) -> str:
        v = (v or "").strip() if v is not None else ""
        return unquote_plus(v) if url_enc else v

    page = ListPage()
    for c in root.findall("Contents"):
        size = c.findtext("Size") or "0"
        page.objects.append(
            S3Object(
                key=dec(c.findtext("Key")),
                etag=(c.findtext("ETag") or "").strip().strip('"')[:80],
                size=int(size) if size.strip().isdigit() else 0,
                last_modified=parse_time(c.findtext("LastModified")),
            )
        )
    for p in root.findall("CommonPrefixes"):
        page.prefixes.append(dec(p.findtext("Prefix")))
    page.truncated = (root.findtext("IsTruncated") or "").strip().lower() == "true"
    tok = root.findtext("NextContinuationToken")
    page.token = tok.strip() if tok else None
    return page
