---
brief: VSCodium Git guide covering writable folders, local bare origin, campus Git
  remotes, and data hygiene.
owner: Lead Analytics Engineer & Institutional Research Ops
frappe_queue: ir-core-analytics
priority: Medium
review_cycle: semiannual
---

# VSCodium Git Workflow

Use this guide when authoring SQL scripts, Python pipelines, Jupyter notebooks, or documentation inside the browser VSCodium workbench (`/ide/`).

### Where Commits Live

- **Default repo (`/home/eduoss/workspace/scratch/`):** Checkouts and commits happen inside `scratch/` (its own Git repo on a persistent volume, separate from the host `edu-oss` repo). Pushing sends commits to `origin` (`/home/eduoss/git-origin/campus-workspace.git` by default, or `EDUOSS_CAMPUS_GIT_REMOTE` when configured).
- **Cloned campus or office repos:** If you clone a repo into `projects/<repo>/` or `offices/<office_id>/<repo>/`, checkouts and commits happen inside that specific repo folder.
- **Not the workspace root:** `/home/eduoss/workspace/` is a read-only mount root holding those folders, never a Git repo itself.

VSCodium pre-configures Git on startup using your OIDC login (`EDUOSS_WORKSPACE_USER`) and `init.defaultBranch = main`.

## 1. Workspace Folders

| Folder | Access | Purpose |
| :--- | :--- | :--- |
| `scratch/` | Read/Write | Auto-initialized Git repo (`main`), pre-wired to `origin` (`EDUOSS_CAMPUS_GIT_REMOTE` or local bare `/home/eduoss/git-origin/campus-workspace.git`). |
| `projects/` | Read/Write | Single-user mode: shared host `workspace/` mount (notebooks, starter SQL, algorithm plugins). Multi-user mode: private user volume for cloning campus repos. |
| `offices/<office_id>/` | Read/Write | Shared office folder in multi-user mode (for example IR, Financial Aid, or Registrar). Repos cloned or initialized here appear automatically in Source Control. |
| `exports/` | Read/Write | Pseudonymized Zstd Parquet exports from Tabularis (`/exports/ml`). Keep data artifacts here and never commit them to Git. |
| `university_analytics/`, `statutory_reporting/`, `ai_prompts/` | Read-Only | Reference copies of production dbt models, statutory exporters, and EduAI prompt recipes. Inspect freely, then propose changes via a Git PR. |

## 2. Local Team Workflow (No External Git Server)

In zero-egress or local-only deployments, VSCodium provisions a shared bare remote at `/home/eduoss/git-origin/campus-workspace.git`. Both `scratch/` and `campus-workspace.git` are backed up automatically in encrypted `volume-backup` archives.

### Start a New Branch

Always sync `main` before creating a branch so your diff stays clean and conflict-free:

```bash
cd /home/eduoss/workspace/scratch
git fetch origin
git checkout main
git pull --ff-only origin main 2>/dev/null || true
git checkout -b analysis/fall-retention
```

Use short, descriptive branch names such as `analysis/fall-retention`, `sql/gateway-dfw-check`, or `docs/census-notes`.

### Stage, Review, Commit, and Push

You can work either in the **Source Control** sidebar (left Activity Bar) or in the integrated terminal (`Ctrl+\``):

1. Open **Source Control**. `scratch` appears automatically without needing to run `git init`.
2. Click any modified file to inspect the side-by-side diff. Confirm no raw student rows, credentials, or `.parquet` files are included.
3. Click **`+`** next to each file you want to stage, enter a concise commit message (for example `Add Fall retention cohort validation query`), and click **Commit**.
4. Push your branch to `origin`:

   ```bash
   git push -u origin analysis/fall-retention
   ```

### Peer Review and Merge

A teammate or lead analyst pulls your branch, runs local checks against the read-only BI DuckDB snapshot (`/app/data/bi/university_lakehouse_bi.duckdb`), and merges into `main`:

```bash
cd /home/eduoss/workspace/scratch
git fetch origin
git checkout analysis/fall-retention

# Run local code quality checks before merging:
ruff check .
sqlfluff lint --dialect duckdb .

# Merge into main once verified:
git checkout main
git pull --ff-only origin main 2>/dev/null || true
git merge --no-ff analysis/fall-retention
git push origin main

# Clean up the merged feature branch:
git branch -d analysis/fall-retention
git push origin --delete analysis/fall-retention
```

### Resolving a Merge Conflict

If two analysts edit the same lines:

```bash
git fetch origin
git merge origin/main
```

Open each conflicted file in VSCodium (conflict markers `<<<<<<<`, `=======`, `>>>>>>>` highlight with **Accept Current**, **Accept Incoming**, and **Accept Both** actions), save, stage the resolved file, and run `git commit`.

## 3. Campus Git Server (GitLab, Gitea, GitHub Enterprise, Azure DevOps)

When your institution runs an internal Git server:

1. **Default remote for `scratch/`:** Ask your administrator to set `EDUOSS_CAMPUS_GIT_REMOTE` in `.env` (HTTPS or SSH URL). New `scratch/` repositories bind `origin` to that remote automatically.
2. **Cloning campus or office repos (multi-user mode):** Clone institutional blueprint or office repos into `projects/<repo>` or `offices/<office_id>/<repo>`:

   ```bash
   cd /home/eduoss/workspace/projects
   git clone https://git.campus.edu/ir/campus-blueprint.git
   ```

   VSCodium scans subfolders up to depth 2 automatically, so cloned repos appear in **Source Control** immediately.
3. **Pull Request promotion:** Push feature branches to your campus Git server and open a PR/MR. Once CI passes and a reviewer approves, the platform administrator pulls the updated blueprint (`EDUOSS_BLUEPRINT_DIR`) or dbt repo on the host so Dagster materializes production tables through its single-writer pipeline.

## 4. Checks & Troubleshooting

- **Verify Git identity and configured remotes:**

  ```bash
  git config --list --show-origin | grep -E "user\.|remote\."
  git remote -v
  ```

- **`/home/eduoss/workspace/.git: Read-only file system`:**
  `/home/eduoss/workspace` is a read-only mount root holding individual sub-mounts. Move into a writable repository folder before running Git commands:

  ```bash
  cd /home/eduoss/workspace/scratch
  git status
  ```

- **New repo not listed in Source Control:**
  Verify the repo lives within depth 2 of `/home/eduoss/workspace` (for example `projects/<repo>` or `offices/<office_id>/<repo>`), then open the Command Palette (`Ctrl+Shift+P` / `Cmd+Shift+P`) and run **Git: Refresh**.
- **Accidentally staged a data file (`.parquet` or `.csv`):**
  Unstage it before committing (`git reset HEAD path/to/file.parquet`) and move it to `/home/eduoss/workspace/exports/`. If already committed locally (not pushed), run `git reset --soft HEAD~1`, remove the file from staging, and recommit.
- **Wrong author name or email on commits:**
  Check `EDUOSS_WORKSPACE_USER` in your session (`env | grep EDUOSS_WORKSPACE_USER`), or override locally inside your repo with `git config user.name "Your Name"` and `git config user.email "you@campus.edu"`.

## 5. Data Hygiene & Pre-Commit Checklist

- **Commit code only:** Track `.sql`, `.py`, `.ipynb` (clear outputs containing large tables before committing), `.yaml`, and `.md` files. Keep `.parquet`, `.csv`, and model binaries in `exports/` or MinIO (`s3://lakehouse-ml-features`, `s3://lakehouse-ml-models`).
- **Verify against the read-only BI snapshot:** `/ide/` connects strictly to `/app/data/bi/university_lakehouse_bi.duckdb` (`:ro`) and never writes back to campus ERPs or the primary Dagster warehouse.
- **Lint before pushing:** Run `ruff check .` for Python and `sqlfluff lint --dialect duckdb` for SQL right inside VSCodium's terminal so PR checks pass on the first run.
- **Promote production updates via PR:** Copy verified dbt models, prompt recipes, or governance rules from your branch into a PR against the campus blueprint or platform repo rather than editing production containers directly.
