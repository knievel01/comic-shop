"""S3 as the only state store (no comic database).

Layout per copy ("Exemplar", id = UUID from the scan upload):

    eingang/<id>.pdf     scan, status in object tags (status=neu|in-arbeit|offen|bestaetigt|fehler)
    eingang/<id>.json    sidecar: AI proposal, review decision, Shopify ids (mutable working state)
    aktiv/<id>.pdf       confirmed + in Shopify; final metadata on the object. Stays here when
                         sold: sales live in Shopify only (ADR-0025)
    papierkorb/<id>.pdf  deleted in the review UI, restorable (ADR-0004)
    bilder/<id>-1.jpg    cover / bilder/<id>-2.jpg back (for review UI and Shopify media)
    skunummern/<n>       one object per assigned SKU number (8 digits), body = copy id; created with
                         If-None-Match, so a number is never given twice (ADR-0012)

Object tags are mutable and cheap, user metadata is not (only via CopyObject with
MetadataDirective=REPLACE), so metadata is written once when the copy moves to aktiv/.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Iterator
from urllib.parse import quote, unquote

from botocore.exceptions import ClientError

EINGANG, AKTIV, BILDER = "eingang", "aktiv", "bilder"
PAPIERKORB = "papierkorb"
SKU_PREFIX, SKU_HINT = "skunummern/", "skunummern/_naechste"
ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
METADATA_LIMIT = 2048  # bytes, S3 user-defined metadata (keys + values)
SAFE_CHARS = " -_.,:;/()+&'!?#@"


class NotFound(Exception):
    pass


def is_copy_id(value: str) -> bool:
    return bool(ID_RE.match(value))


def short_id(copy_id: str) -> str:
    """12 hex chars, used as SKU suffix. 2^48 space -> collisions negligible at 40k copies."""
    return copy_id.replace("-", "")[:12]


def encode_metadata(meta: dict[str, object]) -> dict[str, str]:
    """S3 metadata must be ASCII: URL-encode everything else. Enforces the 2 KB limit."""
    out = {}
    for k, v in meta.items():
        if v is None or v == "":
            continue
        out[k.lower()] = quote(str(v), safe=SAFE_CHARS)
    size = sum(len(k) + len(v) for k, v in out.items())
    if size > METADATA_LIMIT:
        raise ValueError(f"metadata too large ({size} > {METADATA_LIMIT} bytes)")
    return out


def decode_metadata(meta: dict[str, str]) -> dict[str, str]:
    return {k: unquote(v) for k, v in meta.items()}


@dataclass
class ScanObject:
    copy_id: str
    prefix: str
    key: str
    last_modified: datetime


class Store:
    def __init__(self, s3, bucket: str):
        self.s3 = s3
        self.bucket = bucket

    # --- keys ---------------------------------------------------------------
    @staticmethod
    def pdf_key(prefix: str, copy_id: str) -> str:
        return f"{prefix}/{copy_id}.pdf"

    @staticmethod
    def sidecar_key(prefix: str, copy_id: str) -> str:
        return f"{prefix}/{copy_id}.json"

    @staticmethod
    def image_key(copy_id: str, page: int) -> str:
        return f"{BILDER}/{copy_id}-{page}.jpg"

    # --- basic operations -----------------------------------------------------
    def exists(self, key: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                return False
            raise

    def head(self, key: str) -> dict:
        try:
            return self.s3.head_object(Bucket=self.bucket, Key=key)
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                raise NotFound(key) from e
            raise

    def get_bytes(self, key: str) -> bytes:
        try:
            return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey"):
                raise NotFound(key) from e
            raise

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def put_new_scan(self, copy_id: str, pdf: bytes, anzahl: int = 1) -> str:
        """Same contract as comics-scan-sync: never overwrite, tagged status=neu in one call.
        anzahl > 1 (lot, ADR-0012) is kept as tag until the review takes it over."""
        key = self.pdf_key(EINGANG, copy_id)
        tagging = "status=neu" + (f"&anzahl={anzahl}" if anzahl > 1 else "")
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=pdf, ContentType="application/pdf",
                           Tagging=tagging, IfNoneMatch="*")
        return key

    def claim_sku_number(self, copy_id: str, start: int) -> int:
        """Next free SKU number >= start for this copy. The conditional put makes it atomic without a database:
        whoever creates skunummern/<n> first owns n. The hint object only saves counting from the start
        (it may lag behind or be lost; the loop then simply counts up)."""
        try:
            n = max(start, int(self.get_bytes(SKU_HINT)))
        except (NotFound, ValueError):
            n = start
        while True:
            try:
                self.s3.put_object(Bucket=self.bucket, Key=f"{SKU_PREFIX}{n:08d}", Body=copy_id.encode(),
                                   ContentType="text/plain", IfNoneMatch="*")
            except ClientError as e:
                code = e.response["Error"]["Code"]
                if code in ("PreconditionFailed", "412"):
                    n += 1                                   # taken
                    continue
                if code in ("ConditionalRequestConflict", "409"):
                    continue                                 # concurrent write on this key: ask again
                raise
            self.put_bytes(SKU_HINT, str(n + 1).encode(), "text/plain")
            return n

    def get_tags(self, key: str) -> dict[str, str]:
        resp = self.s3.get_object_tagging(Bucket=self.bucket, Key=key)
        return {t["Key"]: t["Value"] for t in resp["TagSet"]}

    def put_tags(self, key: str, tags: dict[str, str]) -> None:
        self.s3.put_object_tagging(
            Bucket=self.bucket,
            Key=key,
            Tagging={"TagSet": [{"Key": k, "Value": str(v)} for k, v in sorted(tags.items())]},
        )

    def update_tags(self, key: str, **changes: str) -> dict[str, str]:
        tags = self.get_tags(key)
        for k, v in changes.items():
            if v is None:
                tags.pop(k, None)
            else:
                tags[k] = str(v)
        self.put_tags(key, tags)
        return tags

    def read_json(self, key: str) -> dict:
        return json.loads(self.get_bytes(key))

    def write_json(self, key: str, data: dict) -> None:
        self.put_bytes(key, json.dumps(data, ensure_ascii=False, indent=1).encode(), "application/json")

    def presigned_url(self, key: str, expires: int = 3600) -> str:
        return self.s3.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=expires
        )

    # --- listing --------------------------------------------------------------
    def list_scans(self, prefix: str, key_prefix: str = "") -> Iterator[ScanObject]:
        paginator = self.s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=f"{prefix}/{key_prefix}"):
            for obj in page.get("Contents", []):
                name = obj["Key"][len(prefix) + 1 :]
                if "/" in name or not name.endswith(".pdf"):
                    continue  # e.g. eingang/_verify/..., sidecars
                copy_id = name[:-4]
                if is_copy_id(copy_id):
                    yield ScanObject(copy_id, prefix, obj["Key"], obj["LastModified"])

    def locate(self, copy_id: str) -> str:
        """Prefix where the copy currently lives."""
        for prefix in (EINGANG, AKTIV):
            if self.exists(self.pdf_key(prefix, copy_id)):
                return prefix
        raise NotFound(copy_id)

    # --- workflow state -------------------------------------------------------
    def claim_new(self, limit: int, now: float | None = None) -> list[str]:
        """Mark up to `limit` new scans as in-arbeit. Scans stuck in-arbeit are not re-claimed here:
        expire_stuck turns them into fehler, and the reviewer starts them again."""
        now = now or time.time()
        claimed = []
        for obj in self.list_scans(EINGANG):
            if len(claimed) >= limit:
                break
            if self.get_tags(obj.key).get("status", "neu") == "neu":
                self.update_tags(obj.key, status="in-arbeit", claimed=str(int(now)))
                claimed.append(obj.copy_id)
        return claimed

    def expire_stuck(self, timeout_s: float, now: float | None = None) -> list[str]:
        """Scans in-arbeit for longer than `timeout_s` (crash, n8n restart, a run that never reported back)
        become fehler, with the reason in the sidecar. A late result still wins: recognize sets offen."""
        now = now or time.time()
        expired = []
        for obj in self.list_scans(EINGANG):
            tags = self.get_tags(obj.key)
            seit = tags.get("claimed", "")
            if tags.get("status") != "in-arbeit" or not seit.isdigit() or now - int(seit) <= timeout_s:
                continue
            side_key = self.sidecar_key(EINGANG, obj.copy_id)
            side = self.read_json(side_key) if self.exists(side_key) else {"id": obj.copy_id}
            schritt = f", Schritt {tags['schritt']}" if tags.get("schritt") else ""
            side.setdefault("fehler", []).append({
                "am": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                "fehler": f"Zeitüberschreitung: Workflow lief länger als {round(timeout_s / 60)} min{schritt}"})
            self.write_json(side_key, side)
            self.update_tags(obj.key, status="fehler", claimed=None, schritt=None, lauf=None)
            expired.append(obj.copy_id)
        return expired

    def move(
        self,
        copy_id: str,
        src: str,
        dst: str,
        metadata: dict[str, str] | None = None,
        tags: dict[str, str] | None = None,
    ) -> bool:
        """Copy <src>/<id>.pdf (+ sidecar) to <dst>/ and delete the source.

        metadata=None keeps the existing metadata (MetadataDirective=COPY), otherwise REPLACE.
        Idempotent: returns False if the copy is already at dst and gone from src.
        """
        src_key, dst_key = self.pdf_key(src, copy_id), self.pdf_key(dst, copy_id)
        src_side, dst_side = self.sidecar_key(src, copy_id), self.sidecar_key(dst, copy_id)
        if not self.exists(src_key):
            if self.exists(dst_key):
                if self.exists(src_side):                 # leftover of a move cut off before its last delete
                    self.s3.delete_object(Bucket=self.bucket, Key=src_side)
                return False
            raise NotFound(src_key)
        current_tags = self.get_tags(src_key)
        new_tags = {**current_tags, **(tags or {})}
        args = dict(
            Bucket=self.bucket,
            Key=dst_key,
            CopySource={"Bucket": self.bucket, "Key": src_key},
            TaggingDirective="REPLACE",
            Tagging="&".join(f"{quote(k)}={quote(str(v))}" for k, v in sorted(new_tags.items())),
        )
        if metadata is None:
            args["MetadataDirective"] = "COPY"
        else:
            head = self.head(src_key)
            args.update(
                MetadataDirective="REPLACE",
                Metadata=encode_metadata(metadata),
                ContentType=head.get("ContentType", "application/pdf"),
            )
        self.s3.copy_object(**args)
        has_side = self.exists(src_side)
        if has_side:
            self.s3.copy_object(Bucket=self.bucket, Key=dst_side, CopySource={"Bucket": self.bucket, "Key": src_side})
        # PDF first: a source PDF must never be left without its sidecar (a retry then finishes the move)
        self.s3.delete_object(Bucket=self.bucket, Key=src_key)
        if has_side:
            self.s3.delete_object(Bucket=self.bucket, Key=src_side)
        return True
