"""Verify restored document objects through the canonical storage adapter.

This verifier does not create backups, restore vendor storage, or mutate recovery
configuration. It verifies an operator-supplied manifest only after the restore
has been performed into the configured recovery target.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.services.document_storage import document_storage_client, now_utc, sha256_hex, validate_storage_key


SCHEMA = "aios-document-storage-recovery-manifest-v1"


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field in recovery manifest")
        result[key] = value
    return result


def _validate_manifest(payload: dict[str, Any]) -> None:
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise ValueError(f"Unsupported recovery manifest schema; expected {SCHEMA}")
    backend = payload.get("storage_provider")
    configured = settings.document_storage_backend.strip().lower()
    if backend not in ("minio", "oci") or backend != configured:
        raise ValueError("Recovery manifest storage provider does not match configured backend")
    if not isinstance(payload.get("manifest_id"), str) or not payload["manifest_id"].strip():
        raise ValueError("A non-empty manifest_id is required")
    objects = payload.get("objects")
    if not isinstance(objects, list) or not objects:
        raise ValueError("Recovery manifest must contain at least one object")
    seen: set[str] = set()
    for item in objects:
        if not isinstance(item, dict):
            raise ValueError("Recovery manifest object entries must be mappings")
        key = validate_storage_key(item.get("storage_key"))
        if key != item["storage_key"] or any(part in {"", "."} for part in key.split("/")):
            raise ValueError("Non-canonical recovery storage key")
        digest = item.get("sha256")
        size = item.get("size_bytes")
        if key in seen:
            raise ValueError("Recovery manifest contains a duplicate storage key")
        seen.add(key)
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Recovery manifest sha256 values must be lowercase hex digests")
        if type(size) is not int or size < 0:
            raise ValueError("Recovery manifest size_bytes must be a non-negative integer")


def load_manifest(path: Path, *, expected_sha256: str | None = None) -> dict[str, Any]:
    raw = path.read_bytes()
    if expected_sha256 is not None and sha256_hex(raw) != expected_sha256:
        raise ValueError("Recovery manifest differs from the pre-backup SHA-256")
    payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    _validate_manifest(payload)
    return payload


def verify_recovered_objects(manifest: dict[str, Any]) -> dict[str, Any]:
    """Compare object bytes only. The CLI additionally binds the operator's drill inputs."""
    _validate_manifest(manifest)
    client = document_storage_client()
    checks: list[dict[str, Any]] = []
    for item in manifest["objects"]:
        key = item["storage_key"]
        content = client.get_document(key)
        actual_hash = sha256_hex(content)
        actual_size = len(content)
        passed = actual_hash == item["sha256"] and actual_size == item["size_bytes"]
        checks.append({
            "storage_key": key,
            "expected_sha256": item["sha256"],
            "actual_sha256": actual_hash,
            "expected_size_bytes": item["size_bytes"],
            "actual_size_bytes": actual_size,
            "passed": passed,
        })
    return {
        "schema": "aios-document-storage-recovery-verification-v1",
        "storage_provider": manifest["storage_provider"],
        "manifest_id": manifest["manifest_id"],
        "object_count": len(checks),
        "checks": checks,
        "passed": all(item["passed"] for item in checks),
        "backup_created_by_this_verifier": False,
        "restore_performed_by_this_verifier": False,
        "production_recovery_claimed": False,
    }


def verify_recovery(
    path: Path, *, manifest_sha256: str, source_bucket: str, recovery_bucket: str,
) -> dict[str, Any]:
    """Check the frozen manifest and the expected recovery bucket before any store reads."""
    if not isinstance(manifest_sha256, str) or not re.fullmatch("[a-f0-9]{64}", manifest_sha256):
        raise ValueError("Expected the pre-backup manifest SHA-256")
    manifest = load_manifest(path, expected_sha256=manifest_sha256)
    configured = (settings.oci_bucket_documents if manifest["storage_provider"] == "oci"
                  else settings.minio_bucket_documents)
    if any(not isinstance(name, str) or not name or name.strip() != name or "/" in name
           for name in (source_bucket, recovery_bucket)):
        raise ValueError("Supply the source and recovery bucket names")
    if source_bucket.casefold() == recovery_bucket.casefold() or recovery_bucket != configured:
        raise ValueError("Expected a separate recovery bucket matching the configured target")
    return {
        **verify_recovered_objects(manifest),
        "manifest_sha256": manifest_sha256,
        "source_bucket": source_bucket,
        "recovery_bucket": recovery_bucket,
        "verified_at": now_utc().isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--source-bucket", required=True)
    parser.add_argument("--recovery-bucket", required=True)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    try:
        result = verify_recovery(
            args.manifest, manifest_sha256=args.manifest_sha256,
            source_bucket=args.source_bucket, recovery_bucket=args.recovery_bucket,
        )
        output = json.dumps(result, sort_keys=True, indent=2)
        if args.receipt:
            args.receipt.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Never replace a manifest, an earlier receipt or a symlink.
            fd = os.open(args.receipt, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(output + "\n")
    except Exception as exc:
        # Provider exceptions can contain private paths, URLs or request metadata.
        print(f"Recovery verification failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(output)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
