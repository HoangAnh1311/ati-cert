# ATICert

An inspection workspace for checking equipment requests and photos before issuing a certificate.

## Local onboarding

Install Python 3.9 or newer, then create an isolated environment:

```sh
git clone https://github.com/HoangAnh1311/ati-cert.git
cd ati-cert
python3 -m venv .venv
```

Use `py -3` instead of `python3` on Windows. Keep inspection files and credentials outside the repository.

Install dependencies with `.venv/bin/python -m pip install -r apps/api/requirements.txt`.

Start the local web server with `.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8850`.

## Source history

This repository was assembled from saved source snapshots, not an original Git log. Commit dates represent reconstructed milestones. The `Assembled-at` trailer records when the history was built.
