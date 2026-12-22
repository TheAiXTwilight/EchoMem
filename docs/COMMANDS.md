# Developer commands

Run commands from the repository root unless stated otherwise.

## Setup

```bash
python -m venv .venv
# Activate .venv for your shell
python -m pip install --upgrade pip
pip install -r requirements.txt
npm --prefix frontend ci
python scripts/install_models.py --profile auto
```

## Run

```bash
python -m backend.main
npm --prefix frontend run dev
npm --prefix frontend run tauri dev
```

## Build and verify

```bash
python -m compileall -q backend scripts
npm --prefix frontend run build
python scripts/preflight.py
python scripts/verify_stack.py
```

## Profile installer overrides

```bash
python scripts/install_models.py --profile lite
python scripts/install_models.py --profile balanced
python scripts/install_models.py --profile performance
```

## Repository cleanup

```bash
python scripts/clean_repo.py
python scripts/clean_repo.py --apply
```

The first command is a dry run. `--apply` deletes only reproducible generated files. Read `REPOSITORY_CLEANUP.md` before using `--retire-obsolete`.

## API examples

```bash
curl http://127.0.0.1:8000/api/system/profile
curl http://127.0.0.1:8000/api/system/resources
curl -X PUT http://127.0.0.1:8000/api/system/profile \
  -H 'Content-Type: application/json' \
  -d '{"mode":"auto"}'
```

PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/system/profile
Invoke-RestMethod -Method Put http://127.0.0.1:8000/api/system/profile `
  -ContentType 'application/json' -Body '{"mode":"auto"}'
```


