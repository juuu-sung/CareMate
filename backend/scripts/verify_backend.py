"""Run all backend checks against a new, short-lived PostgreSQL instance."""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

BACKEND = Path(__file__).resolve().parents[1]
COMPOSE = BACKEND.parent / "compose.test.yml"
EXPECTED_TABLES = {
    "guardian_sessions", "elder_sessions", "privacy_consents", "privacy_access_events",
    "privacy_pending_files", "schedule_graph_threads", "schedule_graph_sessions",
    "schedule_graph_requests", "schedule_graph_executions", "schedule_graph_outbox",
}
GRAPH = "0013_schedule_graph"
AUTH = "0015_elder_sessions"


def module(env, *args):
    subprocess.run([sys.executable, "-m", *args], check=True, cwd=BACKEND, env=env)


def check_migration(env, start):
    engine = create_engine(env["DATABASE_URL"])
    try:
        with engine.connect() as db:
            if db.scalar(text("SELECT current_database()")) != engine.url.database:
                raise RuntimeError("Unexpected PostgreSQL database")
            if inspect(db).get_table_names(schema="public"):
                raise RuntimeError("Migration checks require an empty database")
        if start:
            module(env, "alembic", "upgrade", start)
            with engine.begin() as db:
                db.execute(text("""INSERT INTO users (id, role, name, phone)
                    VALUES ('fixture', 'elder', '테스트', 'fixture')"""))
                db.execute(text("""INSERT INTO medications (senior_user_id, name, scheduled_time)
                    VALUES ('fixture', '혈압약', '08:00'), ('fixture', '혈압약', '19:00')"""))
                db.execute(text("""INSERT INTO medication_logs (senior_user_id, medication_name, time_scope)
                    VALUES ('fixture', '혈압약', '08:00'), ('fixture', '혈압약', '오늘')"""))
                if start == GRAPH:
                    db.execute(text("""INSERT INTO schedule_graph_sessions
                        (session_id, owner_key, elder_user_id, requester_role, thread_id)
                        VALUES ('session', 'owner', 'fixture', 'parent', 'thread')"""))
                elif start == AUTH:
                    db.execute(text("UPDATE users SET password_hash = 'fixture' WHERE id = 'fixture'"))
        module(env, "alembic", "upgrade", "head")
        head = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini"))).get_current_head()
        with engine.connect() as db:
            if db.execute(text("SELECT version_num FROM alembic_version")).scalar_one() != head:
                raise RuntimeError("Alembic did not reach the single expected head")
            missing = EXPECTED_TABLES - set(inspect(db).get_table_names(schema="public"))
            if missing:
                raise RuntimeError(f"Missing tables: {sorted(missing)}")
            if start:
                linked = db.execute(text("""
                    SELECT l.time_scope, to_char(m.scheduled_time, 'HH24:MI')
                    FROM medication_logs l LEFT JOIN medications m ON m.id = l.medication_id
                    WHERE l.senior_user_id = 'fixture'
                """)).all()
                if set(linked) != {("08:00", "08:00"), ("오늘", None)}:
                    raise RuntimeError("Incorrect legacy dose mapping")
            if start == GRAPH and db.scalar(text(
                "SELECT session_id FROM schedule_graph_threads WHERE thread_id = 'thread'"
            )) != "session":
                raise RuntimeError("Existing thread was not backfilled")
            if start == AUTH and db.scalar(text(
                "SELECT password_hash FROM users WHERE id = 'fixture'"
            )) != "fixture":
                raise RuntimeError("Existing account was not preserved")
        print(f"Verified {start or 'empty database'} -> {head}", flush=True)
    finally:
        engine.dispose()


def check_results(report):
    cases = ElementTree.parse(report).findall(".//testcase")
    postgres = [case for case in cases if case.get("classname", "").split(".")[-1] == "test_schedule_graph_postgres"]
    if len(cases) < 129 or len(postgres) < 20 or any(
        case.find(tag) is not None for case in cases for tag in ("skipped", "error", "failure")
    ):
        raise RuntimeError(f"Expected 129+ passes including 20+ PostgreSQL tests, no skips. "
                           f"Collected {len(cases)} total, {len(postgres)} PostgreSQL.")


def main():
    # Never derive a test target from the developer's .env or an existing DB URL.
    if not shutil.which("docker") or subprocess.run(
        ["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ).returncode:
        raise SystemExit("Docker is unavailable. Start Docker Desktop or Docker Engine and retry.")
    project = "caremate-ci-" + secrets.token_hex(6)
    password = secrets.token_hex(24)
    compose = ["docker", "compose", "--env-file", os.devnull, "-f", str(COMPOSE), "-p", project]
    config = dict(os.environ, CAREMATE_CI_PASSWORD=password)
    subprocess.run([*compose, "config", "--quiet"], check=True, env=config)
    print(f"Disposable Compose project: {project}", flush=True)
    try:
        subprocess.run([*compose, "up", "-d", "--wait", "--wait-timeout", "90"], check=True, env=config)
        address = subprocess.check_output([*compose, "port", "postgres", "5432"], env=config, text=True).strip()
        host, port = address.rsplit(":", 1)
        if host != "127.0.0.1" or not port.isdigit():
            raise RuntimeError("Expected PostgreSQL on a local ephemeral port")
        for database, start in (("auth_test", AUTH), ("graph_test", GRAPH), ("caremate_test", None)):
            if start:
                subprocess.run([*compose, "exec", "-T", "postgres", "createdb", "-U", "caremate_ci", database],
                               check=True, env=config)
            url = f"postgresql+psycopg://caremate_ci:{password}@{address}/{database}"
            env = dict(os.environ, DATABASE_URL=url, CAREMATE_TEST_DATABASE_URL=url,
                       LLM_PROVIDER="stub", STT_PROVIDER="stub", TTS_PROVIDER="stub",
                       OPENAI_API_KEY="", GEMINI_API_KEY="", STT_API_KEY="", TTS_API_KEY="",
                       MAP_API_KEY="", PUBLIC_DATA_API_KEY="", LANGGRAPH_SCHEDULE_ENABLED="false",
                       LANGGRAPH_SCHEDULE_ACCEPT_NEW="true", LANGGRAPH_MEDICATION_ENABLED="false",
                       PYTEST_ADDOPTS="")
            check_migration(env, start)
            if start is None:
                module(env, "scripts.setup_schedule_graph")
                with TemporaryDirectory() as temp:
                    report = Path(temp) / "results.xml"
                    module(env, "pytest", "-q", "--strict-markers", "-ra", f"--junitxml={report}")
                    check_results(report)
    finally:
        # Only remove this run's randomly named Compose project.
        cleanup = subprocess.run([*compose, "down", "--volumes"], env=config)
        if cleanup.returncode:
            print(f"Cleanup failed for {project}", file=sys.stderr)
            if sys.exc_info()[0] is None:
                cleanup.check_returncode()


if __name__ == "__main__":
    main()
