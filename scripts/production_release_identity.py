#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping


ROOT = Path(__file__).resolve().parents[1]
RELEASE_IDENTITY_CONTRACT = "phase22.release-identity.v1"
RELEASE_REVISION_LABEL = "org.opencontainers.image.revision"
RELEASE_CONFIGURATION_LABEL = "com.global-mobility-aios.release-configuration-fingerprint"
RELEASE_CONTRACT_LABEL = "com.global-mobility-aios.release-identity-contract"
RELEASE_CONFIGURATION_PATHS: tuple[str, ...] = (
    "docker-compose.prod.yml",
    "apps/api/Dockerfile",
    "apps/api/.dockerignore",
    "apps/api/requirements.txt",
    "apps/api/constraints.txt",
    "apps/web/Dockerfile",
    "apps/web/.dockerignore",
    "apps/web/package.json",
    "apps/web/package-lock.json",
    "infrastructure/deployment/Caddyfile",
    "infrastructure/deployment/check-ingress-env.sh",
)
PRODUCTION_BUILD_SERVICES: tuple[str, ...] = (
    "api",
    "web",
)
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class ProductionReleaseIdentity:
    commit_sha: str
    configuration_fingerprint: str
    contract: str = RELEASE_IDENTITY_CONTRACT


@dataclass(frozen=True)
class ReleaseImageIds:
    api: str
    web: str

    def __post_init__(self) -> None:
        for value in (self.api, self.web):
            if (not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value)
                    or value == "sha256:" + "0" * 64):
                raise ValueError("release_image:invalid_id")
        if self.api == self.web:
            raise ValueError("release_image:shared_api_web_id")

    def services(self) -> dict[str, str]:
        return {"api": self.api, "worker": self.api, "beat": self.api, "web": self.web}


def release_image_tags(identity: ProductionReleaseIdentity) -> tuple[str, ...]:
    if not _HEX40.fullmatch(identity.commit_sha) or not _HEX64.fullmatch(identity.configuration_fingerprint):
        raise ValueError("release_image:invalid_identity")
    return tuple(
        f"global-mobility-aios-{service}:{identity.commit_sha}-{identity.configuration_fingerprint}"
        for service in PRODUCTION_BUILD_SERVICES
    )


def verify_release_images(
    *, commit_sha: str, configuration_fingerprint: str, expected: ReleaseImageIds | None = None,
) -> ReleaseImageIds:
    """Read each tag's ID and labels in the same Docker observation. Never pull."""
    identity = ProductionReleaseIdentity(commit_sha, configuration_fingerprint)
    ids = []
    for tag in release_image_tags(identity):
        try:
            result = subprocess.run(
                ["docker", "image", "inspect", "--format", "{{.Id}} {{json .Config.Labels}}", tag],
                capture_output=True, text=True, timeout=30, check=True,
            )
            image_id, attributes = result.stdout.strip().split(" ", 1)
            labels = json.loads(attributes)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise RuntimeError("release_image:inspect_failed") from exc
        if not isinstance(labels, dict):
            raise RuntimeError("release_image:labels_missing")
        if labels.get(RELEASE_REVISION_LABEL) != commit_sha:
            raise RuntimeError("release_image:commit_mismatch")
        if labels.get(RELEASE_CONFIGURATION_LABEL) != configuration_fingerprint:
            raise RuntimeError("release_image:configuration_mismatch")
        if labels.get(RELEASE_CONTRACT_LABEL) != RELEASE_IDENTITY_CONTRACT:
            raise RuntimeError("release_image:contract_mismatch")
        ids.append(image_id)
    observed = ReleaseImageIds(*ids)
    if expected is not None and observed != expected:
        raise RuntimeError("release_image:retained_id_mismatch")
    return observed


def retain_release_images(*, root: Path, archive: Path) -> dict[str, str]:
    """Publish a private, complete Docker archive without replacing a previous export."""
    if any(archive.resolve().is_relative_to(checkout.resolve()) for checkout in (root, ROOT)):
        raise ValueError("release_image:archive_inside_checkout")
    identity = resolve_production_release_identity(root)
    args = dict(commit_sha=identity.commit_sha, configuration_fingerprint=identity.configuration_fingerprint)
    images = verify_release_images(**args)
    with tempfile.NamedTemporaryFile(dir=archive.parent) as output:
        try:
            subprocess.run(
                ["docker", "image", "save", *release_image_tags(identity)],
                stdout=output, stderr=subprocess.PIPE, timeout=900, check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("release_image:export_failed") from exc
        output.flush()
        if not os.fstat(output.fileno()).st_size:
            raise RuntimeError("release_image:empty_export")
        os.fsync(output.fileno())
        output.seek(0)
        digest = hashlib.file_digest(output, "sha256").hexdigest()
        verify_release_images(**args, expected=images)
        os.link(output.name, archive)
    return {**args, "api_image_id": images.api, "web_image_id": images.web, "archive_sha256": digest}


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def release_configuration_manifest(
    root: Path = ROOT,
    *,
    paths: Iterable[str] = RELEASE_CONFIGURATION_PATHS,
) -> tuple[dict[str, str], ...]:
    entries: list[dict[str, str]] = []
    for relative in sorted(set(paths)):
        path = root / relative
        if not path.is_file():
            raise RuntimeError(f"Release configuration input is missing: {relative}")
        entries.append(
            {
                "path": relative,
                "sha256": _sha256_bytes(path.read_bytes()),
            }
        )
    if not entries:
        raise RuntimeError("Release configuration input set is empty")
    return tuple(entries)


def compute_release_configuration_fingerprint(
    root: Path = ROOT,
    *,
    paths: Iterable[str] = RELEASE_CONFIGURATION_PATHS,
) -> str:
    payload = {
        "contract": RELEASE_IDENTITY_CONTRACT,
        "files": list(release_configuration_manifest(root, paths=paths)),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return _sha256_bytes(encoded)


def _git_output(args: tuple[str, ...], *, root: Path) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip() or "git command failed"
        raise RuntimeError(detail[:2000])
    return completed.stdout.strip()


def resolve_production_release_identity(
    root: Path = ROOT,
) -> ProductionReleaseIdentity:
    dirty = _git_output(("status", "--porcelain", "--untracked-files=all"), root=root)
    if dirty:
        raise RuntimeError("Production release identity requires a clean Git working tree")

    commit_sha = _git_output(("rev-parse", "HEAD"), root=root).lower()
    if _HEX40.fullmatch(commit_sha) is None:
        raise RuntimeError("Git HEAD did not resolve to an exact lowercase 40-character commit SHA")

    configuration_fingerprint = compute_release_configuration_fingerprint(root)
    if _HEX64.fullmatch(configuration_fingerprint) is None:
        raise RuntimeError("Release configuration fingerprint is invalid")

    return ProductionReleaseIdentity(
        commit_sha=commit_sha,
        configuration_fingerprint=configuration_fingerprint,
    )


def production_build_command(
    *,
    root: Path = ROOT,
    env_file: Path,
    pull: bool = False,
) -> tuple[str, ...]:
    command: list[str] = [
        "docker",
        "compose",
        "--env-file",
        str(env_file),
        "-f",
        str(root / "docker-compose.prod.yml"),
        "build",
    ]
    if pull:
        command.append("--pull")
    command.extend(PRODUCTION_BUILD_SERVICES)
    return tuple(command)


def production_build_environment(
    identity: ProductionReleaseIdentity,
    *,
    base_environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = dict(base_environment if base_environment is not None else os.environ)
    env["AIOS_RELEASE_COMMIT_SHA"] = identity.commit_sha
    env["AIOS_RELEASE_CONFIGURATION_FINGERPRINT"] = identity.configuration_fingerprint
    return env


def build_production_release_images(
    *,
    root: Path = ROOT,
    env_file: Path,
    pull: bool = False,
) -> ProductionReleaseIdentity:
    if not env_file.is_file():
        raise RuntimeError(f"Production environment file was not found: {env_file}")

    identity = resolve_production_release_identity(root)
    completed = subprocess.run(
        production_build_command(root=root, env_file=env_file, pull=pull),
        cwd=root,
        env=production_build_environment(identity),
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"Production release image build failed with exit code {completed.returncode}")
    return identity


def _identity_payload(identity: ProductionReleaseIdentity) -> dict[str, object]:
    return {
        "contract": identity.contract,
        "commit_sha": identity.commit_sha,
        "configuration_fingerprint": identity.configuration_fingerprint,
        "tracked_configuration_inputs": list(RELEASE_CONFIGURATION_PATHS),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Derive exact Phase 22 release identity from a clean checkout and optionally build "
            "the production application images with immutable OCI release labels."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    show_parser = subparsers.add_parser("show", help="Print the exact release identity for this checkout")
    show_parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")

    retain = subparsers.add_parser("retain", help="Export both local release images and print JSON for private review")
    retain.add_argument("--archive", required=True, type=Path)
    verify = subparsers.add_parser("verify-images", help="Check local tags and labels against retained image IDs")
    verify.add_argument("--api-image-id", required=True)
    verify.add_argument("--web-image-id", required=True)
    for action in (retain, verify):
        action.add_argument("--release-root", type=Path, default=ROOT, help="Clean release checkout to inspect")

    build_parser = subparsers.add_parser(
        "build",
        help="Build production application images with exact release identity labels",
    )
    build_parser.add_argument(
        "--env-file",
        type=Path,
        default=ROOT / ".env.production",
        help="Production Compose environment file",
    )
    build_parser.add_argument(
        "--pull",
        action="store_true",
        help="Ask Docker Compose to pull newer base images before building",
    )

    args = parser.parse_args()
    try:
        if args.command == "retain":
            print(json.dumps(retain_release_images(root=args.release_root, archive=args.archive), sort_keys=True))
            return 0
        if args.command == "verify-images":
            identity = resolve_production_release_identity(args.release_root)
            verify_release_images(
                commit_sha=identity.commit_sha, configuration_fingerprint=identity.configuration_fingerprint,
                expected=ReleaseImageIds(args.api_image_id, args.web_image_id),
            )
            print(f"Verified both local application images for {identity.commit_sha}")
            return 0
        if args.command == "show":
            identity = resolve_production_release_identity(ROOT)
        else:
            identity = build_production_release_images(
                root=ROOT,
                env_file=args.env_file.resolve(),
                pull=bool(args.pull),
            )
        payload = _identity_payload(identity)
        if getattr(args, "json", False):
            print(json.dumps(payload, sort_keys=True))
        else:
            print(f"contract={payload['contract']}")
            print(f"commit_sha={payload['commit_sha']}")
            print(f"configuration_fingerprint={payload['configuration_fingerprint']}")
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Production release identity failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
