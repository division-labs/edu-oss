"""Tests for declarative JSON provisioning schema, templates, and CLI parity (#117)."""

from __future__ import annotations

import csv
import json
import runpy
import shutil
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eduoss.contracts.provision import (
    EduossProvisionConfig,
    check_secret_refs_present,
    load_provision_config,
    provision_to_env_overrides,
    resolve_profiles,
    write_campuses_seed,
)


def test_builtin_provision_templates_and_json_schema_in_sync() -> None:
    schema_path = REPO_ROOT / "deploy" / "schemas" / "eduoss.provision.schema.json"
    assert schema_path.is_file()
    on_disk = json.loads(schema_path.read_text(encoding="utf-8"))
    expected = EduossProvisionConfig.model_json_schema()
    expected["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    assert on_disk == expected, "Run export_json_schema() to sync deploy/schemas/eduoss.provision.schema.json"

    demo_cfg = load_provision_config(REPO_ROOT / "deploy" / "provision.demo-32gb.json")
    assert demo_cfg.mode == "demo"
    assert len(demo_cfg.campuses) == 4
    assert "ml" in demo_cfg.runtime.profiles

    campus_cfg = load_provision_config(REPO_ROOT / "deploy" / "provision.campus.example.json")
    assert campus_cfg.source_mode == "campus"
    assert len(campus_cfg.campuses) == 2
    assert len(campus_cfg.systems) == 4
    env_map = provision_to_env_overrides(campus_cfg)
    assert env_map["SOURCE_ERP"] == "banner"
    assert env_map["INGESTION_TARGET"] == "postgres_ods"
    assert env_map["EDUOSS_CALENDAR_SYSTEM"] == "SEMESTER"
    assert env_map["EDUOSS_FISCAL_YEAR_START_MONTH"] == "7"
    assert env_map["EDUOSS_PEAK_BLACKOUT_WINDOWS"] == "08:00-18:00"
    assert env_map["OM_STRICT_SYNC"] == "true"


def test_provision_schema_rejects_plaintext_secrets_and_invalid_topology() -> None:
    with pytest.raises(ValidationError):
        EduossProvisionConfig.model_validate(
            {
                "mode": "production",
                "runtime": {"profiles": ["demo-auth", "admin"]},
            }
        )

    with pytest.raises(ValidationError):
        EduossProvisionConfig.model_validate(
            {
                "source_mode": "campus",
                "campuses": [
                    {
                        "campus_code": "MAIN",
                        "campus_name": "Main",
                        "ipeds_unitid": "100001",
                        "opeid": "00100100",
                        "is_main_campus": True,
                    }
                ],
                "systems": [
                    {
                        "system_id": "banner-sis",
                        "system_role": "sis_erp",
                        "vendor": "banner",
                        "secret_ref": "plaintext_password_123",
                    }
                ],
            }
        )

    with pytest.raises(ValidationError):
        EduossProvisionConfig.model_validate(
            {
                "source_mode": "campus",
                "campuses": [
                    {
                        "campus_code": "DUP",
                        "campus_name": "A",
                        "ipeds_unitid": "100001",
                        "opeid": "00100100",
                    },
                    {
                        "campus_code": "DUP",
                        "campus_name": "B",
                        "ipeds_unitid": "100001",
                        "opeid": "00100101",
                    },
                ],
                "systems": [
                    {
                        "system_id": "banner-sis",
                        "system_role": "sis_erp",
                        "vendor": "banner",
                        "secret_ref": "BANNER_DB_PASSWORD",
                    }
                ],
            }
        )


def test_resolve_profiles_and_secret_ref_preflight(tmp_path: Path) -> None:
    assert resolve_profiles(["demo-auth", "admin"], detected_mem_gib=11.6) == ("demo-auth", "admin", "ml")
    assert resolve_profiles(["demo-auth", "admin"], detected_mem_gib=7.8) == ("demo-auth", "admin")

    cfg = load_provision_config(REPO_ROOT / "deploy" / "provision.campus.example.json")
    missing = check_secret_refs_present(
        cfg,
        env_map={
            "OIDC_CLIENT_SECRET": "present",
            "CANVAS_API_TOKEN": "present",
        },
    )
    assert "OAUTH2_PROXY_COOKIE_SECRET" in missing
    assert "/run/secrets/banner_db_password" in missing
    assert "present" not in missing

    # Multi-campus seed writer produces valid CSV rows
    seeds_dir = tmp_path / "seeds"
    shutil.copytree(REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "seeds", seeds_dir)
    out_csv = write_campuses_seed(cfg.campuses, seeds_dir)
    with out_csv.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["campus_code"] for r in rows] == ["MAIN", "ONLINE"]
    assert rows[0]["is_main_campus"] == "true"
    assert rows[1]["is_online_campus"] == "true"


def test_demo_stack_and_init_campus_config_cli_parity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    demo_mod = runpy.run_path(str(REPO_ROOT / "eduoss" / "ops" / "stack.py"))
    init_mod = runpy.run_path(str(REPO_ROOT / "eduoss" / "ops" / "init_campus.py"))

    (tmp_path / ".env").write_text("EDUOSS_ENV=demo\n", encoding="utf-8")
    plan = demo_mod["demo_up"](
        repo_root=tmp_path,
        scale="full",
        open_browser=False,
        dry_run=True,
        config_path=REPO_ROOT / "deploy" / "provision.demo-32gb.json",
        extra_profiles=("gpu",),
    )
    assert plan["dry_run"] is True
    assert set(plan["profiles"]) >= {"demo-auth", "admin", "ide", "ml", "gpu"}
    assert plan["config_path"] == str(REPO_ROOT / "deploy" / "provision.demo-32gb.json")

    seeds_dir = tmp_path / "seeds"
    shutil.copytree(REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "seeds", seeds_dir)
    env_path = tmp_path / ".env.campus"
    checklist_out = tmp_path / "checklist.json"

    # Dry-run prints plan JSON without mutating .env.campus or checklist.json
    rc_dry = init_mod["main"](
        [
            "--config",
            str(REPO_ROOT / "deploy" / "provision.campus.example.json"),
            "--seeds-dir",
            str(seeds_dir),
            "--env-path",
            str(env_path),
            "--checklist-out",
            str(checklist_out),
            "--dry-run",
        ]
    )
    assert rc_dry == 0
    dry_json = json.loads(capsys.readouterr().out)
    assert dry_json["erp"] == "banner"
    assert dry_json["campuses_count"] == 2
    assert isinstance(dry_json["missing_secret_ref_count"], int)
    assert isinstance(dry_json["secret_preflight_ok"], bool)
    assert not env_path.exists()

    # CLI flags override JSON manifest cleanly
    rc_live = init_mod["main"](
        [
            "--config",
            str(REPO_ROOT / "deploy" / "provision.campus.example.json"),
            "--erp",
            "ethos",
            "--tier",
            "2",
            "--seeds-dir",
            str(seeds_dir),
            "--env-path",
            str(env_path),
            "--checklist-out",
            str(checklist_out),
            "--write-env",
            "--non-interactive",
        ]
    )
    assert rc_live == 0
    env_text = env_path.read_text(encoding="utf-8")
    assert "SOURCE_ERP=ethos" in env_text
    assert "INGESTION_TIER=2" in env_text
    checklist = json.loads(checklist_out.read_text(encoding="utf-8"))
    assert len(checklist["campuses"]) == 2
    assert len(checklist["systems"]) == 4


def test_console_ui_spinner_verbose_and_strict_pull(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import subprocess

    from eduoss.core.console_ui import StepProgress, is_verbose

    assert is_verbose({"EDUOSS_VERBOSE": "1"}) is True
    assert is_verbose({"V": "1"}) is True
    assert is_verbose({"VERBOSE": "true"}) is True
    assert is_verbose({}) is False

    class _FakeTty(io.StringIO):
        encoding = "utf-8"

        def isatty(self) -> bool:
            return True

    tty_stream = _FakeTty()
    log_file = tmp_path / "setup.log"
    with (
        StepProgress("Test Installer", total_steps=1, log_path=log_file, verbose=False, stream=tty_stream) as ui,
        ui.step("Running step", done_label="Step finished"),
    ):
        ui.run([sys.executable, "-c", "print('hello-detail')"])

    rendered = tty_stream.getvalue()
    assert "✓ [1/1] Step finished" in rendered
    assert "hello-detail" in log_file.read_text(encoding="utf-8")

    # Verbose mode prints raw step markers and does not write log file
    v_stream = io.StringIO()
    v_log = tmp_path / "unused.log"
    with (
        StepProgress("Verbose Installer", total_steps=1, log_path=v_log, verbose=True, stream=v_stream) as ui,
        ui.step("Verbose step"),
    ):
        pass
    assert "==> [1/1] Verbose step..." in v_stream.getvalue()
    assert not v_log.exists()

    # Failure captures tail and prints X marker
    err_stream = _FakeTty()
    with (
        pytest.raises(subprocess.CalledProcessError),
        StepProgress("Fail Installer", total_steps=1, log_path=tmp_path / "fail.log", verbose=False, stream=err_stream) as ui,
        ui.step("Failing step"),
    ):
        ui.run([sys.executable, "-c", "print('boom-line'); raise SystemExit(2)"])
    err_out = err_stream.getvalue()
    assert "✗ [1/1] Failing step failed" in err_out
    assert "boom-line" in err_out

    # Strict pull_policy="always" must fail loudly instead of silently booting stale images
    demo_mod = runpy.run_path(str(REPO_ROOT / "eduoss" / "ops" / "stack.py"))

    def _fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "config" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"services": {"eduai": {"image": "ghcr.io/division-labs/eduoss-app:0.4.0"}}}), stderr="")
        if "pull" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="unauthorized", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    with pytest.raises(RuntimeError, match="docker logout ghcr.io"):
        demo_mod["_ensure_demo_images"](
            REPO_ROOT,
            {"EDUOSS_PULL_POLICY": "always"},
            ("demo-auth",),
            build=False,
        )
