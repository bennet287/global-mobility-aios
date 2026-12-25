from __future__ import annotations

import hashlib
import json
import sys

import pytest

from app.core.config import settings
from app.services import document_storage_recovery as recovery


class Store:
    def __init__(self, values: dict[str, bytes]) -> None:
        self.values = values

    def get_document(self, key: str) -> bytes:
        return self.values[key]


@pytest.fixture(autouse=True)
def recovery_target(monkeypatch):
    monkeypatch.setattr(settings, "document_storage_backend", "minio")
    monkeypatch.setattr(settings, "minio_bucket_documents", "recovered")


def entry(key: str, content: bytes) -> dict:
    return {
        "storage_key": key,
        "sha256": hashlib.sha256(content).hexdigest(),
        "size_bytes": len(content),
    }


def test_recovery_verifier_checks_hash_and_size_through_canonical_adapter(monkeypatch):
    content = b"recovered-document"
    manifest = {
        "schema": recovery.SCHEMA,
        "manifest_id": "drill-2026-10-01",
        "storage_provider": "minio",
        "objects": [entry("documents/recovery-proof/one.bin", content)],
    }
    monkeypatch.setattr(recovery, "document_storage_client", lambda: Store({
        "documents/recovery-proof/one.bin": content,
    }))
    result = recovery.verify_recovered_objects(manifest)
    assert result["passed"] is True
    assert result["object_count"] == 1
    assert result["backup_created_by_this_verifier"] is False
    assert result["restore_performed_by_this_verifier"] is False
    assert result["production_recovery_claimed"] is False


def test_recovery_verifier_fails_content_mismatch(monkeypatch):
    expected = b"expected"
    manifest = {
        "schema": recovery.SCHEMA,
        "manifest_id": "mismatch",
        "storage_provider": "minio",
        "objects": [entry("documents/recovery-proof/two.bin", expected)],
    }
    monkeypatch.setattr(recovery, "document_storage_client", lambda: Store({
        "documents/recovery-proof/two.bin": b"wrong",
    }))
    assert recovery.verify_recovered_objects(manifest)["passed"] is False


def test_manifest_rejects_wrong_backend_duplicate_keys_and_invalid_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "document_storage_backend", "oci")
    base = {
        "schema": recovery.SCHEMA,
        "manifest_id": "invalid",
        "storage_provider": "minio",
        "objects": [entry("documents/recovery-proof/one.bin", b"x")],
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(base), encoding="utf-8")
    with pytest.raises(ValueError, match="does not match configured backend"):
        recovery.load_manifest(path)

    monkeypatch.setattr(settings, "document_storage_backend", "minio")
    base["objects"] = [entry("documents/recovery-proof/one.bin", b"x")] * 2
    path.write_text(json.dumps(base), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        recovery.load_manifest(path)

    base["objects"] = [{
        "storage_key": "documents/recovery-proof/one.bin",
        "sha256": "not-a-digest",
        "size_bytes": 1,
    }]
    path.write_text(json.dumps(base), encoding="utf-8")
    with pytest.raises(ValueError, match="sha256"):
        recovery.load_manifest(path)


@pytest.fixture
def drill(tmp_path):
    key = "documents/recovery-proof/check.bin"
    payload = {"schema": recovery.SCHEMA, "manifest_id": "drill", "storage_provider": "minio",
               "objects": [entry(key, b"saved")]}
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path, payload, {"source_bucket": "original", "recovery_bucket": "recovered",
                           "manifest_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def test_recovery_rejects_unbound_or_ambiguous_evidence_before_reads(drill, monkeypatch):
    path, payload, options = drill
    monkeypatch.setattr(recovery, "document_storage_client", lambda: pytest.fail("unexpected store read"))
    for override in ({"source_bucket": "recovered"}, {"recovery_bucket": "other"},
                     {"source_bucket": ""}, {"manifest_sha256": None}):
        with pytest.raises(ValueError):
            recovery.verify_recovery(path, **{**options, **override})
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="pre-backup"):
        recovery.verify_recovery(path, **options)
    path.write_text('{"objects": [], "objects": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate JSON"):
        recovery.load_manifest(path)
    first = payload["objects"][0]
    for change in ({"manifest_id": " "}, {"objects": []}, {"objects": [{**first, "size_bytes": True}]},
                   {"objects": [{**first, "sha256": "A" * 64}]},
                   {"objects": [{**first, "storage_key": "documents//proof"}]}):
        with pytest.raises(ValueError):
            recovery.verify_recovered_objects({**payload, **change})
    monkeypatch.setattr(settings, "document_storage_backend", "local")
    with pytest.raises(ValueError):
        recovery.verify_recovered_objects({**payload, "storage_provider": "local"})


def test_oci_recovery_requires_configured_oci_target(drill, monkeypatch):
    path, payload, options = drill
    monkeypatch.setattr(settings, "document_storage_backend", "oci")
    monkeypatch.setattr(settings, "oci_bucket_documents", "isolated-oci")
    path.write_text(json.dumps({**payload, "storage_provider": "oci"}), encoding="utf-8")
    options["manifest_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    monkeypatch.setattr(recovery, "document_storage_client",
                        lambda: Store({payload["objects"][0]["storage_key"]: b"saved"}))
    with pytest.raises(ValueError, match="configured target"):
        recovery.verify_recovery(path, **options)
    options["recovery_bucket"] = "isolated-oci"
    result = recovery.verify_recovery(path, **options)
    assert result["passed"] and result["storage_provider"] == "oci"
    assert result["production_recovery_claimed"] is False


def test_recovery_cli_does_not_replace_receipts_or_expose_provider_errors(drill, monkeypatch, capsys):
    path, payload, options = drill
    receipt = path.with_name("receipt.json")
    args = ["recovery", "--manifest", str(path), "--receipt", str(receipt),
            "--source-bucket", "original", "--recovery-bucket", "recovered",
            "--manifest-sha256", options["manifest_sha256"]]
    monkeypatch.setattr(sys, "argv", args)

    def unavailable():
        raise RuntimeError("private-provider-details")

    monkeypatch.setattr(recovery, "document_storage_client", unavailable)
    assert recovery.main() == 1 and not receipt.exists()
    captured = capsys.readouterr()
    assert not captured.out and "private-provider-details" not in captured.err
    store = Store({payload["objects"][0]["storage_key"]: b"saved"})
    monkeypatch.setattr(recovery, "document_storage_client", lambda: store)
    assert recovery.main() == 0
    saved = receipt.read_bytes()
    result = json.loads(saved)
    assert result["passed"] and result["verified_at"]
    assert all(result[key] == value for key, value in options.items())
    capsys.readouterr()
    assert recovery.main() == 1 and receipt.read_bytes() == saved
    assert not capsys.readouterr().out
    args[4] = str(path)
    assert recovery.main() == 1
    assert hashlib.sha256(path.read_bytes()).hexdigest() == options["manifest_sha256"]
