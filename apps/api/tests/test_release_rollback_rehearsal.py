"""Disposable CI rehearsal. No host configuration, deployment run or live gate receipts."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.script import ScriptDirectory

from app.services import document_storage_recovery as documents
from app.services.document_storage import sha256_hex
from scripts import phase22_target_host_acceptance as host
from scripts import postgres_backup_restore as recovery
from scripts import production_release_identity as release


ROOT = Path(__file__).resolve().parents[3]
APPS = ("api", "web", "worker", "beat")
MINIO_IMAGE = "aios-rehearsal-minio:local"
SOURCE = "rehearsal-original"
TARGET = "rehearsal-recovered"
SEED = """
BEGIN;
INSERT INTO leads (id, full_name, source, intent, status, created_at, updated_at)
VALUES ('00000000-0000-4000-8000-000000000001', 'Synthetic recovery', 'fixture', 'visa', 'new', now(), now());
INSERT INTO documents (id, lead_id, document_type, filename, status, storage_provider, storage_key,
                       file_hash, file_size_bytes, created_at, updated_at)
SELECT '00000000-0000-4000-8000-000000000002', id, 'fixture', 'synthetic.txt', 'received', 'minio',
       :'doc_key', :'doc_hash', :'doc_size', now(), now() FROM leads;
INSERT INTO agent_runs (id, lead_id, agent_name, task, status, output_json, created_at)
SELECT '00000000-0000-4000-8000-000000000003', id, 'fixture', 'recovery', 'completed', '{}', now() FROM leads;
COMMIT;
"""
SNAPSHOT = """
SELECT json_build_array(
    (SELECT json_agg(l ORDER BY id) FROM leads l),
    (SELECT json_agg(d ORDER BY id) FROM documents d),
    (SELECT json_agg(a ORDER BY id) FROM agent_runs a)
);
"""


def _read(*command: str, **kwargs) -> str:
    return subprocess.check_output(command, text=True, timeout=180, **kwargs).strip()


@contextmanager
def _isolated_store(api_image: str, bucket: str):
    """Run the release's storage adapter on the disposable server's loopback only."""
    user, secret = secrets.token_hex(8), secrets.token_hex(24)
    server = _read(
        "docker", "run", "-d", "--pull", "never", "--network", "none", "-e", "MINIO_ROOT_USER", "-e", "MINIO_ROOT_PASSWORD",
        MINIO_IMAGE, "server", "/data",
        env={**os.environ, "MINIO_ROOT_USER": user, "MINIO_ROOT_PASSWORD": secret},
    )

    def run(*args, input="", stderr=None):
        return _read(
            "docker", "run", "--rm", "-i", "--pull", "never", "--network", f"container:{server}",
            "-e", "APP_ENV=test", "-e", "DOCUMENT_STORAGE_BACKEND=minio", "-e", "MINIO_ENDPOINT=127.0.0.1:9000",
            "-e", "MINIO_ACCESS_KEY", "-e", "MINIO_SECRET_KEY", "-e", f"MINIO_BUCKET_DOCUMENTS={bucket}",
            "-e", "MINIO_SERVER_SIDE_ENCRYPTION=false", "-e", "MINIO_AUTO_CREATE_BUCKET=false",
            api_image, *args, input=input, stderr=stderr,
            env={**os.environ, "MINIO_ACCESS_KEY": user, "MINIO_SECRET_KEY": secret},
        )

    try:
        assert _read("docker", "inspect", "-f", "{{.HostConfig.NetworkMode}}", server) == "none"
        run("python", "-c", """
import time, urllib.request
from app.services.document_storage import _minio_client, settings
for attempt in range(60):
    try:
        with urllib.request.urlopen("http://127.0.0.1:9000/minio/health/ready", timeout=1):
            break
    except OSError:
        time.sleep(0.5)
else:
    raise RuntimeError("Isolated object store did not start")
_minio_client().make_bucket(settings.minio_bucket_documents)
""")
        yield run
    finally:
        _read("docker", "rm", "-f", "-v", server)


def _backup_document(image: str, directory: Path) -> tuple[dict, str]:
    with _isolated_store(image, SOURCE) as run:
        item = json.loads(run("python", "-c", """
import json, secrets
from app.services.document_storage import document_storage_client
record = document_storage_client().put_document(
    content=secrets.token_hex(64).encode(), lead_id="00000000-0000-4000-8000-000000000001",
    document_type="fixture", filename="synthetic.txt", mime_type="text/plain")
print(json.dumps(dict(storage_key=record.storage_key, sha256=record.file_hash, size_bytes=record.file_size_bytes)))
"""))
        manifest = json.dumps({"schema": documents.SCHEMA, "manifest_id": uuid4().hex,
                               "storage_provider": "minio", "objects": [item]}).encode()
        (directory / "manifest.json").write_bytes(manifest)
        digest = sha256_hex(manifest)
        encoded = run("python", "-c", """
import base64, sys
from app.services.document_storage import document_storage_client
print(base64.b64encode(document_storage_client().get_document(sys.argv[1])).decode())
""", item["storage_key"])
        backup = base64.b64decode(encoded, validate=True)
        assert sha256_hex(backup) == item["sha256"]
        (directory / "object.backup").write_bytes(backup)
    return item, digest


def _restore_document(image: str, directory: Path, digest: str, row: dict) -> None:
    # The source has been removed. Restore only the saved bytes using the recovered PostgreSQL key.
    with _isolated_store(image, TARGET) as run:
        def verify(*, stderr=None):
            return run(
                "sh", "-ec", 'cat > /tmp/manifest.json && exec python -m app.services.document_storage_recovery '
                '--manifest /tmp/manifest.json "$@"', "verify", "--manifest-sha256", digest,
                "--source-bucket", SOURCE, "--recovery-bucket", TARGET,
                input=(directory / "manifest.json").read_text(), stderr=stderr,
            )

        with pytest.raises(subprocess.CalledProcessError) as missing:
            verify(stderr=subprocess.PIPE)
        assert missing.value.returncode == 1
        assert "Recovery verification failed (S3Error)" in missing.value.stderr
        run("python", "-c", """
import base64, io, sys
from app.services.document_storage import _minio_client, settings
data = base64.b64decode(sys.stdin.read(), validate=True)
_minio_client().put_object(settings.minio_bucket_documents, sys.argv[1], io.BytesIO(data), len(data))
""", row["storage_key"], input=base64.b64encode((directory / "object.backup").read_bytes()).decode())
        result = json.loads(verify())
        assert result["passed"] and not result["production_recovery_claimed"]
        assert result["manifest_sha256"] == digest and result["storage_provider"] == row["storage_provider"]
        assert (result["source_bucket"], result["recovery_bucket"]) == (SOURCE, TARGET)
        check, = result["checks"]
        assert check["storage_key"] == row["storage_key"] and check["actual_sha256"] == row["file_hash"]
        assert check["actual_size_bytes"] == row["file_size_bytes"]
        (directory / "document-recovery.json").write_text(json.dumps(result, indent=2) + "\n")
        print(f"Source removed, empty bucket rejected, recovered document matched PostgreSQL, manifest {digest}")


def _build(root: Path, sha: str) -> tuple[dict, release.ReleaseImageIds]:
    env_file = root / ".env.production.example"
    identity = release.resolve_production_release_identity(root)
    assert identity.commit_sha == sha
    print(f"Building {sha} with configuration {identity.configuration_fingerprint}", flush=True)
    assert release.build_production_release_images(root=root, env_file=env_file) == identity
    images = release.verify_release_images(commit_sha=sha, configuration_fingerprint=identity.configuration_fingerprint)
    config = json.loads(_read(
        "docker", "compose", "--env-file", str(env_file), "-f", str(root / "docker-compose.prod.yml"),
        "config", "--format", "json", env=release.production_build_environment(identity),
    ))
    # Carry across only images, commands and health checks. No host mounts, production
    # names, published ports, ingress, runtime credentials or dependency actions.
    services = {
        key: {k: v for k, v in config["services"][key].items() if k in {"image", "command", "healthcheck"}}
        for key in (*APPS, "postgres", "redis", "api-migrate")
    }
    for key in (*APPS, "api-migrate"):
        kind = "web" if key == "web" else "api"
        assert services[key]["image"] == f"global-mobility-aios-{kind}:{sha}-{identity.configuration_fingerprint}"
    return services, images


@contextmanager
def _clean_engine(monkeypatch: pytest.MonkeyPatch):
    """Run the installed engine offline, with a new data directory and private containerd."""
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    builder = _read("docker", "info", "--format", "{{.ID}}")
    unit = "aios-" + uuid4().hex[:12]
    runtime = Path("/run") / unit
    data = f"/var/tmp/{unit}"
    socket = runtime / "docker.sock"
    config = Path(os.environ["RUNNER_TEMP"]) / f"{unit}.json"
    config.write_text(json.dumps({"features": {"containerd-snapshotter": True}}))
    # Mask the system containerd socket. Changing Docker's data root alone can still share layers.
    _read(
        "sudo", "-n", "systemd-run", "--quiet", "--collect", "--service-type=exec", f"--unit={unit}",
        "--property=PrivateNetwork=yes", "--property=PrivateTmp=yes", "--property=Delegate=yes",
        "--property=TemporaryFileSystem=/run/containerd", f"--property=RuntimeDirectory={unit}",
        "--property=RuntimeMaxSec=900", "--property=TimeoutStopSec=45",
        "/usr/bin/dockerd", f"--config-file={config}", f"--host=unix://{socket}",
        f"--pidfile={runtime}/docker.pid", f"--exec-root={runtime}/exec", f"--data-root={data}",
        "--bridge=none", "--iptables=false", "--ip6tables=false", "--ip-masq=false", "--ip-forward=false",
    )
    try:
        with monkeypatch.context() as isolated:
            isolated.delenv("DOCKER_CONTEXT", raising=False)
            isolated.setenv("DOCKER_HOST", f"unix://{socket}")
            for _ in range(60):
                if socket.exists() and subprocess.run(
                    ["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                ).returncode == 0:
                    break
                time.sleep(0.5)
            else:
                log = _read("sudo", "-n", "journalctl", "--no-pager", "-u", unit, "-n", "12")
                raise RuntimeError(f"Clean Docker engine failed to start: {log[-2000:]}")
            engine = _read("docker", "info", "--format", "{{.ID}}")
            assert builder and engine and engine != builder
            assert _read("docker", "info", "--format", "{{.DockerRootDir}}") == data
            assert not _read("docker", "image", "ls", "--all", "--quiet")
            assert not _read("docker", "ps", "--all", "--quiet")
            store = ("sudo", "-n", "ctr", "--address", str(runtime / "exec/containerd/containerd.sock"),
                     "--namespace", "moby", "content", "ls", "--quiet")
            assert not _read(*store), "Recovery engine already contains blobs"
            print("Independent offline Docker engine verified: 0 images, 0 containers, 0 containerd blobs", flush=True)
            yield store
            assert _read("docker", "info", "--format", "{{.ID}}") == engine
            assert not _read("docker", "ps", "--all", "--quiet")
    finally:
        config.unlink(missing_ok=True)
        _read("sudo", "-n", "systemctl", "stop", unit)
    assert not socket.exists() and _read("docker", "info", "--format", "{{.ID}}") == builder
    print("Clean engine stopped and original builder connection restored", flush=True)


def _load_archive(archive: Path, expected_digest: str) -> None:
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected_digest:
            raise RuntimeError("Image archive changed before reload")
    _read("docker", "image", "load", "--input", str(archive))
    archive.unlink()


def _rows(container: str, user: str, db: str) -> list:
    rows = json.loads(_read(
        "docker", "exec", container, "psql", "-XAt", "-v", "ON_ERROR_STOP=1",
        "-U", user, "-d", db, "-c", SNAPSHOT,
    ))
    assert len(rows) == 3 and all(isinstance(table, list) and len(table) == 1 for table in rows), (
        "Expected one linked lead, document and agent run in the rehearsal database"
    )
    assert rows[0][0]["id"] == rows[1][0]["lead_id"] == rows[2][0]["lead_id"]
    return rows


def test_release_rollback_and_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if "AIOS_TEST_ROLLBACK_SHA" not in os.environ:
        pytest.skip("Explicit Docker recovery job only")
    assert os.environ["GITHUB_ACTIONS"] == "true"
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.environ["RUNNER_OS"] == "Linux"
    candidate = os.environ["AIOS_TEST_CANDIDATE_SHA"]
    rollback = os.environ["AIOS_TEST_ROLLBACK_SHA"]
    assert candidate != rollback and re.fullmatch("[0-9a-f]{40}", rollback)
    assert _read("git", "rev-parse", "HEAD", cwd=ROOT) == candidate
    _read("git", "merge-base", "--is-ancestor", rollback, candidate, cwd=ROOT)

    older = tmp_path / "previous"
    archive = tmp_path / "fixture.tar"
    _read("git", "worktree", "add", "--detach", str(older), rollback, cwd=ROOT)
    try:
        previous, rollback_ids = _build(older, rollback)
        current, candidate_ids = _build(ROOT, candidate)
        result = release.retain_release_images(root=older, archive=archive)
        assert result["commit_sha"] == rollback
        assert (result["api_image_id"], result["web_image_id"]) == (rollback_ids.api, rollback_ids.web)
    finally:
        _read("git", "worktree", "remove", str(older), cwd=ROOT)

    # Stage the rest separately. No candidate or dependency layer may help the first restore.
    supporting = tmp_path / "supporting.tar"
    dependencies = [current[key]["image"] for key in ("postgres", "redis")]
    for tag in dependencies:
        _read("docker", "pull", tag)
    _read("docker", "image", "save", "--output", str(supporting), current["api"]["image"],
          current["web"]["image"], MINIO_IMAGE, *dependencies)
    with supporting.open("rb") as stream:
        support_digest = hashlib.file_digest(stream, "sha256").hexdigest()

    monkeypatch.setenv("COMPOSE_PROJECT_NAME", f"rehearsal-{uuid4().hex}")
    with _clean_engine(monkeypatch) as store:
        _load_archive(archive, result["archive_sha256"])
        release.verify_release_images(
            commit_sha=rollback, configuration_fingerprint=result["configuration_fingerprint"], expected=rollback_ids,
        )
        blobs = set(_read(*store).splitlines())
        assert {rollback_ids.api, rollback_ids.web} <= blobs
        assert not {candidate_ids.api, candidate_ids.web} & blobs
        # Exercise each root filesystem before another archive can supply a missing shared layer.
        run = ("docker", "run", "--rm", "--pull", "never", "--network", "none")
        _read(*run, rollback_ids.api, "python", "-c",
              "from pathlib import Path; import celery; assert Path('/app/app/main.py').stat().st_size")
        _read(*run, rollback_ids.web, "node", "--check", "/app/server.js")
        print(f"Rollback archive alone recovered both image IDs before dependencies, {len(blobs)} blobs, "
              f"archive SHA-256 {result['archive_sha256']}", flush=True)
        _load_archive(supporting, support_digest)
        release.verify_release_images(
            commit_sha=candidate, configuration_fingerprint=release.compute_release_configuration_fingerprint(ROOT),
            expected=candidate_ids,
        )
        receipt = _rehearse(tmp_path, candidate, current, previous, candidate_ids, rollback_ids)

    output = Path(os.environ["RUNNER_TEMP"]) / "aios-recovery"
    output.mkdir()
    shutil.copyfile(receipt, output / receipt.name)
    shutil.copyfile(tmp_path / "document-recovery.json", output / "document-recovery.json")


def _rehearse(tmp_path: Path, candidate: str, current: dict, previous: dict,
              candidate_ids: release.ReleaseImageIds, rollback_ids: release.ReleaseImageIds) -> Path:
    compose_file = tmp_path / "compose.json"
    env_file = tmp_path / "empty.env"
    env_file.touch()
    compose = ("docker", "compose", "--env-file", str(env_file), "-f", str(compose_file))
    password = secrets.token_hex(20)
    redis = "redis://redis:6379/0"
    test_env = {
        "APP_ENV": "test", "DATABASE_AUTO_CREATE_TABLES": "false", "REDIS_URL": redis,
        "DATABASE_URL": f"postgresql+psycopg://fixture:{password}@postgres:5432/fixture",
    }
    current["postgres"].update(
        environment={"POSTGRES_USER": "fixture", "POSTGRES_DB": "fixture", "POSTGRES_PASSWORD": password},
        healthcheck={"test": ["CMD", "pg_isready", "-h", "127.0.0.1", "-U", "fixture"], "interval": "2s", "retries": 30},
    )
    current["redis"]["healthcheck"] = {"test": ["CMD", "redis-cli", "ping"], "interval": "2s"}
    for service in ("api", "worker", "api-migrate"):
        current[service]["environment"] = test_env
    current["beat"]["environment"] = {"APP_ENV": "test", "REDIS_URL": redis, "CELERY_BEAT_SCHEDULER_ONLY": "true"}

    def configure(images: dict) -> None:
        services = dict(current)
        for key in APPS:
            services[key] = {**images[key], "environment": current[key].get("environment", {})}
        compose_file.write_text(json.dumps({"services": services, "networks": {"default": {"internal": True}}}))

    def container(service: str) -> str:
        # Compose can report a service without a health check ready before
        # its process finishes importing. Include exited containers here.
        cid = _read(*compose, "ps", "--all", "-q", service)
        assert re.fullmatch("[0-9a-f]{12,64}", cid), f"Expected one {service} container"
        value, state, code = _read(
            "docker", "inspect", "-f", "{{.Id}} {{.State.Status}} {{.State.ExitCode}}", cid,
        ).split()
        assert state == "running", f"{service} is {state} (exit {code})"
        return value

    def retained() -> tuple[str, ...]:
        return host.retained_service_state(
            os.environ["COMPOSE_PROJECT_NAME"], containers=(container("postgres"), container("redis")),
        )

    def switch(images: dict, phase: str, expected_ids: release.ReleaseImageIds) -> dict:
        configure(images)
        _read(*compose, "-f", "-", "up", "-d", "--wait", "--wait-timeout", "120",
              "--no-build", "--pull", "never", "--no-deps", "--force-recreate", *APPS,
              input=host.application_image_override(expected_ids))
        observed = {}
        for key in APPS:
            cid = container(key)
            image = _read("docker", "inspect", "-f", "{{.Image}}", cid)
            assert image == _read("docker", "image", "inspect", "-f", "{{.Id}}", images[key]["image"])
            if key in ("api", "web"):
                assert _read("docker", "inspect", "-f", "{{.State.Health.Status}}", cid) == "healthy"
            observed[key] = image
        assert observed == expected_ids.services()
        assert "pong" in _read(*compose, "exec", "-T", "worker", "celery", "-A", "app.core.celery_app",
                               "inspect", "ping", "--timeout=8")
        versions = _read(
            "docker", "exec", container("worker"), "python", "-c",
            "from importlib.metadata import version; "
            "print(' '.join(name + '==' + version(name) for name in ('celery', 'kombu', 'redis')))",
        )
        pins = _read("docker", "exec", container("worker"), "cat", "/app/constraints.txt")
        assert set(versions.split()) <= set(pins.splitlines())
        print(f"{phase} worker responded with {versions}", flush=True)
        assert "beat" in _read("docker", "exec", container("beat"), "cat", "/proc/1/cmdline").split("\0")
        probe = host._probe_database_in_container(container("api"))
        assert probe.schema_revision == revision and probe.stable_leads_count == 1
        assert retained() == original_services
        assert _read(*compose, "exec", "-T", "redis", "redis-cli", "GET", "rehearsal:sentinel") == candidate
        assert _rows(pg, "fixture", "fixture") == expected
        print(f"{phase} at {revision}, retained services and linked rows verified, images {observed}", flush=True)
        return observed

    def check_restored_data(cid: str, user: str, db: str) -> None:
        assert _read("docker", "inspect", "-f", "{{.HostConfig.NetworkMode}}", cid) == "none"
        recovered = _rows(cid, user, db)
        assert recovered == expected
        _restore_document(current["api"]["image"], tmp_path, manifest_digest, recovered[1][0])

    def report_failure() -> None:
        # Only the disposable project is in scope. Never dump settings or the container environment.
        diagnostics = subprocess.run(
            [*compose, "logs", "--no-color", "--tail", "60", *APPS],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30, check=False,
        )
        print(diagnostics.stdout.replace(password, "[redacted]"), flush=True)

    configure(current)
    try:
        _read(*compose, "up", "-d", "--pull", "never", "--no-build", "--wait", "--wait-timeout", "90",
              "postgres", "redis")
        original_services = retained()
        assert _read(*compose, "exec", "-T", "redis", "redis-cli", "SET", "rehearsal:sentinel", candidate) == "OK"
        pg = container("postgres")
        # Migrate exactly once with the candidate. A switch may never run migrations.
        _read(*compose, "run", "--rm", "--no-deps", "--pull", "never", "api-migrate")
        # psql reads the parameterized seed from stdin. Docker must forward it without a TTY.
        sql = ("docker", "exec", "-i", pg, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", "fixture", "-d", "fixture")
        revision = _read(*sql, "-c", recovery._SINGLE_REVISION_SQL, input="")
        assert revision == ScriptDirectory(str(ROOT / "apps/api/alembic")).get_current_head()
        item, manifest_digest = _backup_document(current["api"]["image"], tmp_path)
        _read(*sql, "-v", f"doc_key={item['storage_key']}", "-v", f"doc_hash={item['sha256']}",
              "-v", f"doc_size={item['size_bytes']}", "-f", "-", input=SEED)
        expected = _rows(pg, "fixture", "fixture")
        document = expected[1][0]
        assert document["storage_provider"] == "minio" and document["storage_key"] == item["storage_key"]
        assert document["file_hash"] == item["sha256"] and document["file_size_bytes"] == item["size_bytes"]
        print("Linked PostgreSQL fixture matches the pre-backup document manifest", flush=True)
        baseline = switch(current, "candidate", candidate_ids)
        dump, _ = recovery.create_backup(compose_file=compose_file, env_file=env_file, output_dir=tmp_path)
        receipt = recovery.verify_restore(backup_path=dump, check_restored_data=check_restored_data)
        restored = json.loads(receipt.read_text())
        assert restored["restore_verified"] and restored["restored_alembic_version"] == revision
        assert restored["sha256"] == recovery._sha256(dump)
        print(f"Isolated restore verified at {revision} with {restored['restored_public_table_count']} public tables, "
              f"dump SHA-256 {restored['sha256']}", flush=True)
        try:
            earlier = switch(previous, "rollback", rollback_ids)
            assert all(earlier[key] != baseline[key] for key in APPS)
        except Exception:
            report_failure()
            raise
        finally:
            assert switch(current, "restored candidate", candidate_ids) == baseline
    except Exception:
        report_failure()
        raise
    finally:
        _read(*compose, "down", "--volumes", "--timeout", "10")

    return receipt
