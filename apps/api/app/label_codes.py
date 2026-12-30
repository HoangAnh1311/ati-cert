"""Order label identifiers without inferring relationships from parallel lists."""
import re


def _values(value):
    values = value if isinstance(value, (list, tuple)) else [value]
    return [v.strip() for raw in values for v in re.split(r"[;,\n]", raw or "") if v.strip()]


def _key(value):
    return re.sub(r"[-.\s]", "", value.upper())


def _distinct(values):
    out = {}
    for value in values:
        out.setdefault(_key(value), value)
    return out


def code_lines(pairs):
    """Each entry describes one observation, not a positional zip of two lists."""
    return label_lines(pairs)[0]


def label_lines(pairs, totals=None, product="ref"):
    """Group by shared identifiers. The same serial can be a leaf on several observed branches."""
    fields = (product, "lot", "sn")
    name = "Model" if product == "model" else "REF"
    records = [{k: _values(p.get(k)) for k in fields} for p in pairs]
    totals = totals or {}
    refs, lots, serials = [
        _distinct(_values(totals[k]) if k in totals else (v for row in records for v in row[k]))
        for k in fields
    ]
    lines, issues = [], []

    def emit(field, values):
        if values:
            lines.append((field, "; ".join(values)))

    many_refs, many_lots = len(refs) > 1, len(lots) > 1
    if not many_refs:
        emit(name, refs.values())
    if not many_lots:
        emit("LOT", lots.values())
    if not (many_refs or many_lots):
        emit("SN", serials.values())
        return lines, issues

    # Preserve observation order. Never create a Cartesian product of independent lists.
    branches = {}
    assigned = set()
    for row in records:
        r, l, s = ([k for k in _distinct(row[field]) if k in allowed]
                   for field, allowed in zip(fields, (refs, lots, serials)))
        if len(r) > 1 and len(l) > 1:
            continue
        if (many_refs and not r) or (many_lots and not l):
            continue
        for lot in l if many_lots else [None]:
            for ref in r if many_refs else [None]:
                leaves = branches.setdefault((lot, ref), {})
                if len(l) <= 1 and len(r) <= 1:
                    leaves.update({k: serials[k] for k in s})
                    assigned.update(s)
    unlinked = [v for k, v in serials.items() if k not in assigned]
    if unlinked:
        parent = f"LOT/{name}" if many_refs and many_lots else "LOT" if many_lots else name
        issues.append(f"Chưa xác định được {parent} của SN: " + "; ".join(unlinked))
    if not assigned and not (many_refs and many_lots):
        emit("SN", serials.values())
        emit(name if many_refs else "LOT", (refs if many_refs else lots).values())
        return lines, issues

    # Keep unpaired identifiers outside any known batch.
    remaining_refs = [v for k, v in refs.items() if many_refs and not any(r == k for _, r in branches)]
    remaining_lots = [v for k, v in lots.items() if many_lots and not any(l == k for l, _ in branches)]
    if many_refs and many_lots and (remaining_refs or remaining_lots):
        issues.append(f"Chưa đủ thông tin để ghép từng LOT với {name}. Kiểm tra lại ảnh tem.")
    emit("SN", unlinked)
    emit(name, remaining_refs)
    emit("LOT", remaining_lots)
    for (lot, ref), leaves in branches.items():
        if lot is not None:
            emit("LOT", [lots[lot]])
        if ref is not None:
            emit(name, [refs[ref]])
        emit("SN", leaves.values())
    return lines, issues
