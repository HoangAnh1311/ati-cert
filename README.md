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

## Optional ATICert reviewer

### One command, no checkout

Use Node.js 18+ (including `npx`), Git, Python 3.9+ and **one** signed-in CLI (`codex login` or `claude auth login`). No SSH, server credentials or local API installation are required for personal reviewers.

On the ATICert **Chứng thư** page, choose **Kết nối AI cá nhân**, select your CLI and copy the command into Terminal or PowerShell. The command includes the current site address. Alternatively, run one of these from anywhere and paste the web address when prompted:

```sh
npx -y github:HoangAnh1311/ati-cert codex
# or
npx -y github:HoangAnh1311/ati-cert claude
```

The command installs the selected skill and opens your HTTPS site. Log in if requested, compare the eight characters in your terminal and browser, then confirm within five minutes. Only approve your own request. Never share the pairing link. After startup you can close the terminal and chat. The web app requests reviews automatically while the browser is open. The CLI uses your provider account and quota.

Each paired browser has its own queue, budget and findings, even on a shared draft. Pairing is not a separate ATICert account or a document access control. The device key stays in memory; the browser uses a separate secure cookie. To change providers, stop first. After a reboot, a site address change or 30 days, run the connection command again.

```sh
npx -y github:HoangAnh1311/ati-cert status
npx -y github:HoangAnh1311/ati-cert stop
```

You can also disconnect from the web sidebar. To set the site explicitly, append `--url https://your-host` or set `ATICERT_URL`. Use only a trusted deployment. For shared deployments, enable application authentication and HTTPS. Never put the site password in the command.

Running `npx -y github:HoangAnh1311/ati-cert` without arguments installs both user skills without connecting. In a new session use `$aticert-review` in Codex or `/aticert-review` in Claude Code to check the local heartbeat.

### Project-only setup

From the checkout root, install both project skills with Python 3.9+ (Windows: replace `python3` with `py -3`):

```sh
python3 -m apps.agent install
```

From the checkout use `python3 -m apps.agent run codex` or `python3 -m apps.agent run claude` to connect. Use `python3 -m apps.agent status` or `python3 -m apps.agent stop` to manage the local process.

The installer writes only to `.agents/skills/aticert-review/` and `.claude/skills/aticert-review/`. It needs no network, pip packages or Cursor installation. Re-run after pulling changes. It preserves local edits and does not install model CLIs, sign in, pair a browser or start a process by default.

### Legacy shared Astra reviewer (optional, administrators only)

Only one shared reviewer should run per server. Personal reviewers run independently. The shared option requires Cursor (`agent login`, GPT-6.3 Astra High), OpenSSH and a POSIX server with the API environment at `.venv/bin/python` and the same data directory as the web service.

Configure these variables in each terminal you use:

- `GSKT_SSH_HOST`: SSH alias or `user@host` (default: `gskt`). Verify the host and configure non-interactive SSH access first.
- `GSKT_REMOTE_DIR`: absolute or home-relative server project path (default: `~/codes/GSKT`).
- `GSKT_PUBLIC_URL`: the HTTPS origin of the web app, required for pairing.

Use `export NAME=value` in a POSIX shell or `$env:NAME = 'value'` in PowerShell. For WSL install all tools in the same environment.

Use `python3 -m apps.agent ssh-status` to check this shared reviewer. `python3 -m apps.agent run cursor` starts it in the foreground if offline. Keep that terminal open and press Ctrl+C to stop.

For a new browser, run this in a second terminal:

```sh
python3 -m apps.agent pair
```

Open the one-time link in the browser you use for ATICert. The link expires in 10 minutes; the browser pairing lasts 30 days. Never share the link. Pair again when the web origin changes. A paired browser requests checks automatically. No per-certificate command is needed. If the reviewer is offline, the normal workflow remains available.

For Cursor on macOS or Linux with `screen`, `bash scripts/astra.sh start` runs Astra in the background. Use `bash scripts/astra.sh follow` to attach, then press `Ctrl+A`, `D` to detach or `Ctrl+C` to stop. This survives closing the terminal, not a reboot. On macOS, `scripts/pair-astra.command` starts Astra and opens the pairing link.

### What is reviewed

The reviewer checks quantities, possible duplicates, photo processing, unplaced labels and serial discrepancies. After OCR settles it independently compares up to 12 uncertain or conflicting label placements with configuration rows. The server can re-read up to three images using the existing vision endpoint without supplying the previous answer. It uses thumbnails when the full image is no longer stored, and continues without a second reading if unavailable.

The reviewer uses the independent review policy from `.cursor/skills/aticert-review/SKILL.md`. The selected CLI receives only numeric comparisons (code matches, serial counts, nearby EXIF placements and agreement between reads), never photos, Word files, actual identifiers or OCR text. Reviews may use your provider quota. The legacy priority list remains available for other eligible photos when there is no independent review batch.

Steps 3 and 4 show up to five findings in the certificate rows. Only a unique supported match can preselect a destination. Conflicts require inspection. Check the photo and confirm in step 3 to apply a change, or cancel to keep the draft. Suggestions expire when the draft changes; accepted edits support Undo. Review is optional and never delays export.

## Repository layout

- `apps/api/` — FastAPI service, Word import and export, OCR checks and photo assignment.
- `apps/web/` — browser UI, served by the API at `/static/`.
- `apps/agent/` — optional terminal reviewer and its tests.
- `scripts/` — process controls, staged deployments, rollback and backups.
- `tests/` — automated checks and synthetic fixtures.
- `bench/` — offline replay tools. Real inspection datasets are not distributed.

Local workspaces may also contain `fixtures/local/` for original inspection files, `artifacts/shots/` for screenshots and `backups/` for operational backups. Keep these paths private and out of release packages.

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
