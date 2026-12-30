# ATICert

ATICert helps inspectors turn Word requests and equipment photos into inspection certificates. Start with a new certificate or add equipment to an existing draft, review each label alongside its source photo, then export a Word document.

The web interface, inspection documents and recognition rules use Vietnamese. Developer documentation and terminal commands use English.

## Run locally

Use Python 3.9 or newer. From the repository root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r apps/api/requirements.txt
.venv/bin/python -m uvicorn app.main:app --app-dir apps/api --host 127.0.0.1 --port 8850
```

On Windows, use `py -3` to create the environment and `.venv\Scripts\python.exe` for the next two commands. Open [localhost:8850](http://127.0.0.1:8850). Keep the server on localhost for development.

### Configure document processing

Set environment variables in the shell that starts the API or in a local `.env` file. Restart the API after changing them.

- **Word export:** set `GSKT_TEMPLATE` for the standard certificate and `GSKT_CERT_TEMPLATE` for the configuration editor. Use absolute paths to compatible, authorized `.docx` templates. The repository does not include internal templates. Converting legacy `.doc` files requires LibreOffice.
- **Vision:** set `VISION_BASE_URL` to an OpenAI-compatible vision endpoint and `VISION_MODEL` to its served model name. The defaults are `http://127.0.0.1:8811/v1` and `gskt-vl`. Starting the API does not start a model. Set `VISION_API_KEY` if required by your provider.
- **Storage:** `GSKT_DATA_DIR` defaults to `data/`. Keep records, images, backups, credentials and private templates out of version control. Use an approved endpoint for confidential material.
- **Access:** configure `GSKT_PASSWORD` and a persistent `GSKT_SECRET` before sharing a deployment. Use HTTPS.

## Review a certificate

1. Upload a request, a draft or a technical offer. For an offer, select the equipment by its source row number (STT).
2. Add photos. The application uses capture order, model and reference codes to suggest placements.
3. Review labels in their certificate rows. Check uncertain serial numbers against the original photos.
4. Preview the result and export. Rows with at least 30 serial numbers use an appendix.

## Optional Astra reviewer

The reviewer runs in a separate terminal. A paired browser requests checks automatically. No per-certificate command is needed. If the reviewer is offline, the normal workflow remains available.

The client requires Python 3.9+, OpenSSH and a signed-in `agent` CLI with access to GPT-6.3 Astra High. It does not need the API dependencies. Use a POSIX server with the API environment at `.venv/bin/python` and the same data directory as the web service. Only run one reviewer per server.

Configure these variables in each terminal you use:

- `GSKT_SSH_HOST`: SSH alias or `user@host` (default: `gskt`). Verify the host and configure non-interactive SSH access first.
- `GSKT_REMOTE_DIR`: absolute or home-relative server project path (default: `~/codes/GSKT`).
- `GSKT_PUBLIC_URL`: the HTTPS origin of the web app, required for pairing.

Use `export NAME=value` in a POSIX shell or `$env:NAME = 'value'` in PowerShell. On Windows, replace `python3` with `py -3` or use WSL with all tools installed in the same environment.

```sh
python3 apps/agent/worker.py doctor
python3 apps/agent/worker.py run
```

If `doctor` reports `ready` or `busy`, skip `run`. Otherwise, leave `run` open in a terminal outside the IDE. In a second terminal:

```sh
python3 apps/agent/worker.py pair
python3 apps/agent/worker.py status
```

Open the one-time link in the browser you use for ATICert. The link expires in 10 minutes; the browser pairing lasts 30 days. Never share the link. Pair again when the web origin changes. `status` and `/gskt-review` report server availability, not browser pairing.

On macOS or Linux with `screen`, `bash scripts/astra.sh start` runs the reviewer in the background. Use `bash scripts/astra.sh follow` to attach, then press `Ctrl+A`, `D` to detach or `Ctrl+C` to stop. This survives closing the terminal, not a reboot. On macOS, `scripts/pair-astra.command` starts the reviewer and opens the pairing link.

The reviewer checks quantities, possible duplicates, photo processing, unplaced labels and serial discrepancies. It calls the model only to prioritize eligible photos after OCR. The ranking prompt contains numeric evidence, not photos, Word files, serial values or free text. Suggestions never edit a certificate.

## Repository layout

- `apps/api/` — FastAPI service, Word import and export, OCR checks and photo assignment.
- `apps/web/` — browser UI, served by the API at `/static/`.
- `apps/agent/` — optional terminal reviewer and its tests.
- `scripts/` — process controls, staged deployments, rollback and backups.
- `tests/` — automated checks and synthetic fixtures.
- `bench/` — offline replay tools. Real inspection datasets are not distributed.

The root `app` symlink supports older Python commands. Deployment scripts package the API and web assets as `app/`, `templates/` and `static/`. Supply the authorized templates separately. Do not deploy the whole development workspace.

## Tests

From a POSIX shell at the repository root, with the API environment installed:

```sh
export GSKT_DATA_DIR="$(mktemp -d)"
bash scripts/predeploy_tests.sh
.venv/bin/python -m unittest discover -s tests/astra
.venv/bin/python -m unittest discover -s apps/agent
node --test tests/astra/browser.js tests/cfg/test_groups.cjs tests/ui/folder_upload.cjs
```

`tests/ui/review.cjs` additionally requires `jsdom@26` on the Node module search path. Import tests generate synthetic Word files. Private benchmark replay requires the separate `GSKT-testdata` dataset and its helper. Use `bench/web_replay.py --split train` for development and `--split test --step4` for final export evaluation. The benchmark scores table contents, not page layout or appendices.

## Source history

This repository was assembled from saved source snapshots, not an original Git log. Commit dates represent reconstructed milestones. The `Assembled-at` trailer records when the history was built.
