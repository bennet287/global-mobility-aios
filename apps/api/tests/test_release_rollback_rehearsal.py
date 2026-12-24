"""Disposable CI rehearsal. No host configuration, deployment run or live gate receipts."""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.script import ScriptDirectory

from scripts import phase22_target_host_acceptance as host
from scripts import postgres_backup_restore as recovery
from scripts import production_release_identity as release


ROOT = Path(__file__).resolve().parents[3]
APPS = ("api", "web", "worker", "beat")
SEED = """
BEGIN;
INSERT INTO leads (id, full_name, source, intent, status, created_at, updated_at)
VALUES ('00000000-0000-4000-8000-000000000001', 'Synthetic recovery', 'fixture', 'visa', 'new', now(), now());
INSERT INTO documents (id, lead_id, document_type, filename, status, created_at, updated_at)
SELECT '00000000-0000-4000-8000-000000000002', id, 'fixture', 'synthetic.txt', 'received', now(), now() FROM leads;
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


def _build(root: Path, sha: str) -> dict:
    env_file = root / ".env.production.example"
    identity = release.resolve_production_release_identity(root)
    assert identity.commit_sha == sha
    print(f"Building {sha} with configuration {identity.configuration_fingerprint}", flush=True)
    assert release.build_production_release_images(root=root, env_file=env_file) == identity
    host.verify_release_images(commit_sha=sha, configuration_fingerprint=identity.configuration_fingerprint)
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
    return services


def _rows(container: str, user: str, db: str) -> list:
    rows = json.loads(_read(
        "docker", "exec", container, "psql", "-XAt", "-v", "ON_ERROR_STOP=1",
        "-U", user, "-d", db, "-c", SNAPSHOT,
    ))
    assert all(len(table) == 1 for table in rows)
    assert rows[0][0]["id"] == rows[1][0]["lead_id"] == rows[2][0]["lead_id"]
    return rows


def test_release_rollback_and_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if "AIOS_TEST_ROLLBACK_SHA" not in os.environ:
        pytest.skip("Explicit Docker recovery job only")
    assert os.environ["GITHUB_ACTIONS"] == "true"
    candidate = os.environ["AIOS_TEST_CANDIDATE_SHA"]
    rollback = os.environ["AIOS_TEST_ROLLBACK_SHA"]
    assert candidate != rollback and re.fullmatch("[0-9a-f]{40}", rollback)
    assert _read("git", "rev-parse", "HEAD", cwd=ROOT) == candidate
    _read("git", "merge-base", "--is-ancestor", rollback, candidate, cwd=ROOT)

    older = tmp_path / "previous"
    _read("git", "worktree", "add", "--detach", str(older), rollback, cwd=ROOT)
    try:
        previous = _build(older, rollback)
        current = _build(ROOT, candidate)
    finally:
        _read("git", "worktree", "remove", str(older), cwd=ROOT)

    monkeypatch.setenv("COMPOSE_PROJECT_NAME", f"rehearsal-{uuid4().hex}")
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

    def retained() -> list[str]:
        return [_read("docker", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", container(key))
                for key in ("postgres", "redis")]

    def switch(images: dict, phase: str) -> dict:
        configure(images)
        _read(*compose, "up", "-d", "--wait", "--wait-timeout", "120",
              "--no-build", "--pull", "never", "--no-deps", "--force-recreate", *APPS)
        observed = {}
        for key in APPS:
            cid = container(key)
            image = _read("docker", "inspect", "-f", "{{.Image}}", cid)
            assert image == _read("docker", "image", "inspect", "-f", "{{.Id}}", images[key]["image"])
            if key in ("api", "web"):
                assert _read("docker", "inspect", "-f", "{{.State.Health.Status}}", cid) == "healthy"
            observed[key] = image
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
        assert _rows(cid, user, db) == expected

    def report_failure() -> None:
        # Only the disposable project is in scope. Never dump settings or the container environment.
        diagnostics = subprocess.run(
            [*compose, "logs", "--no-color", "--tail", "60", *APPS],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30, check=False,
        )
        print(diagnostics.stdout.replace(password, "[redacted]"), flush=True)

    configure(current)
    try:
        _read(*compose, "up", "-d", "--wait", "--wait-timeout", "90", "postgres", "redis")
        original_services = retained()
        assert _read(*compose, "exec", "-T", "redis", "redis-cli", "SET", "rehearsal:sentinel", candidate) == "OK"
        pg = container("postgres")
        # Migrate exactly once with the candidate. A switch may never run migrations.
        _read(*compose, "run", "--rm", "--no-deps", "--pull", "never", "api-migrate")
        sql = ("docker", "exec", pg, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", "fixture", "-d", "fixture")
        revision = _read(*sql, "-c", recovery._SINGLE_REVISION_SQL)
        assert revision == ScriptDirectory(str(ROOT / "apps/api/alembic")).get_current_head()
        _read(*sql, "-c", SEED)
        expected = _rows(pg, "fixture", "fixture")
        baseline = switch(current, "candidate")
        dump, _ = recovery.create_backup(compose_file=compose_file, env_file=env_file, output_dir=tmp_path)
        receipt = recovery.verify_restore(backup_path=dump, check_restored_data=check_restored_data)
        restored = json.loads(receipt.read_text())
        assert restored["restore_verified"] and restored["restored_alembic_version"] == revision
        assert restored["sha256"] == recovery._sha256(dump)
        print(f"Isolated restore verified at {revision} with {restored['restored_public_table_count']} public tables, "
              f"dump SHA-256 {restored['sha256']}", flush=True)
        try:
            earlier = switch(previous, "rollback")
            assert all(earlier[key] != baseline[key] for key in APPS)
        except Exception:
            report_failure()
            raise
        finally:
            assert switch(current, "restored candidate") == baseline
    except Exception:
        report_failure()
        raise
    finally:
        _read(*compose, "down", "--volumes", "--timeout", "10")

    output = Path(os.environ["RUNNER_TEMP"]) / "aios-recovery"
    output.mkdir()
    shutil.copyfile(receipt, output / receipt.name)
