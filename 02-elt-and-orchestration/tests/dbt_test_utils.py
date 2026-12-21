"""In-process `dbtRunner` test helper with isolated `--target-path` and `--log-path` for xdist safety."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from dbt.adapters.duckdb.connections import DuckDBConnectionManager
from dbt.cli.main import dbtRunner


def run_dbt(
    args: list[str],
    *,
    dbt_dir: Path,
    work_dir: Path,
    env_vars: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    r"""Execute a real dbt command in-process via `dbtRunner`, isolating target/log dirs inside `work_dir`."""
    captured: list[str] = []

    def _cb(event: object) -> None:
        info = getattr(event, "info", None)
        msg = getattr(info, "msg", None)
        if msg:
            captured.append(str(msg))

    target_dir = work_dir / "dbt_target"
    log_dir = work_dir / "dbt_logs"
    target_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    full_args = [*args, "--project-dir", str(dbt_dir)]
    if args and args[0] != "deps" and "--profiles-dir" not in args:
        full_args.extend(["--profiles-dir", str(dbt_dir)])
    if args and args[0] != "deps":
        full_args.extend(["--target-path", str(target_dir), "--log-path", str(log_dir)])
    else:
        full_args.extend(["--log-path", str(log_dir)])

    prev_env: dict[str, str | None] = {}
    for k, v in (env_vars or {}).items():
        prev_env[k] = os.environ.get(k)
        os.environ[k] = v
    try:
        res = dbtRunner(callbacks=[_cb]).invoke(full_args)
    finally:
        DuckDBConnectionManager.close_all_connections()
        for k, old in prev_env.items():
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old

    if not res.success and getattr(res, "exception", None) is not None:
        captured.append(str(res.exception))
    return bool(res.success), "\n".join(captured)
