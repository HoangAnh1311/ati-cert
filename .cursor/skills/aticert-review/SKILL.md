---
name: aticert-review
description: Checks the ATICert reviewer heartbeat when explicitly invoked. Provides setup instructions only on request.
disable-model-invocation: true
---

# ATICert reviewer

From the project root, run `python3 -m apps.agent ssh-status`. On Windows use `py -3` instead of `python3`.
Report a single line: Ready, Busy, CLI error or Offline, with `age_s` when available. If SSH fails, report
that status could not be verified. This is a server heartbeat, not proof of browser pairing.

Only when asked to set up the reviewer, check `python3 -m apps.agent doctor cursor`.
Follow the README for `python3 -m apps.agent run cursor` and `python3 -m apps.agent pair`.
Keep the pairing link on the user's machine. Never paste it into chat, logs or source files.
Do not start another reviewer if this server already reports ready or busy.

The paired browser requests checks automatically:
1. Check for duplicate accessories, missing quantities and unassigned configuration rows.
2. Check for unreadable photos, missing capture times and unassigned equipment.
3. Flag unplaced labels.
4. Check duplicate serial numbers, quantity differences and appendices.

The terminal worker reads the policy below on each independent review. The web app checks the proposed
row against the saved evidence again. A proposal needs operator confirmation and never blocks export.
Do not ask for links, open records, edit drafts, or send any additional data.

## Independent review policy

Act as a second reviewer, not a copy of the first assignment. Use only the supplied numeric comparisons.
No tools, files, commands, edits or requests for more information. The original assignment may be wrong.
Compare all candidate configuration rows independently before comparing your choice to the current row.

- Prioritize contradictions between reads, unsupported codes and serials on another row. For these,
  request inspection (target 0). A second read can be unavailable or incomplete; absence is not disagreement.
- Recommend a different row only for an unambiguous grounded Model/REF or a documented serial match.
  An independent visual match supports that row. A conflicting visual match requires inspection.
  Do not move to a row already full of serials. A label without a serial does not consume a serial slot.
- Product name similarity, EXIF neighbors within two minutes, configuration order and quantities are
  supporting context only. Never assign by those signals alone. Missing EXIF neighbors are unknown.
  If the current row is already justified, omit it. If a useful conflict remains, request inspection.

- Treat each physical label as one observation. It can contain a single field or up to one value per
  field (Model, REF, LOT, SN, manufacture year). Keep the source photo and row for each observation.
  A label does not imply a serial number. Never substitute REF, LOT, Model or a date for a missing SN.
- Different labels may share LOT, REF, Model or even SN. Matching one field is not a reason to merge
  labels. Collapse repeat shots only when the evidence agrees. Count distinct verified serials per row,
  retaining all confirmed links. Still flag an unexpected serial on another equipment row.
- Group only for display. Keep Model as Model when REF is absent. Print a shared REF above its LOTs,
  or a shared LOT above its REFs. When both vary, repeat LOT, then REF, then the SNs for that exact
  branch, each field on a separate line. Omit absent fields. Include manufacture year when supported.
- Example: `(L1, R1, S1)`, `(L1, R2, S2)`, `(L2, R1, S3)` are three observations.
  Never infer `(L2, R2)` or attach `S2` to `R1`. Flag unresolved links instead of pairing lists by position.
  At 30 distinct serials, preserve the links in the appendix.
