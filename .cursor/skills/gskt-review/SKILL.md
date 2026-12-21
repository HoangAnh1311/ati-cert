---
name: gskt-review
description: Check ATICert (GSKT) Astra availability or help start the optional terminal reviewer on macOS, Linux or Windows.
disable-model-invocation: true
---

# ATICert · Astra

From the project root, run `python3 apps/agent/worker.py status`. On Windows use `py -3` instead of `python3`.
Report a single line: Ready, Busy, CLI error or Offline, with `age_s` when available. If SSH fails, report
that status could not be verified. This is a server heartbeat, not proof of browser pairing.

Only when asked to set up the reviewer, check `doctor` and follow the README for `run` and `pair`.
Keep the pairing link on the user's machine. Never paste it into chat, logs or source files.
Do not start another reviewer if this server already reports ready or busy.

The paired browser requests checks automatically:
1. Check for duplicate accessories, missing quantities and unassigned configuration rows.
2. Check for unreadable photos, missing capture times and unassigned equipment.
3. Flag unplaced labels.
4. Check duplicate serial numbers, quantity differences and appendices.

Only eligible photos are ranked by the model. Do not ask for certificate links, open records, edit drafts,
send additional data or block export.
