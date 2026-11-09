"""Shared contract: a certificate draft built from configuration files, filled from labels, written to .docx.

Producers / consumers:
  app.config_import.parse(files, stts)      -> CertDraft   (configuration .docx files -> machines in STT order)
  app.fill.row_fields(...)                   -> LabelFields (labels of one row -> the fields to print)
  app.cert_writer.build(draft, template)     -> bytes       (.docx, the certificate template layout)
  app.cert_writer.preview_html(draft)        -> str         (the same document as HTML, for the web preview)
  app.cert_writer.read_final(docx_bytes)     -> CertDraft   (a finished certificate read back, for tests/benchmarks)

Text is kept verbatim: a line's notes ("(integrated into the main unit)", "(purchased directly from Volk)") stay in `text` / `lines`;
only the quantity is moved to `qty`. Nothing in the source section may be dropped: every source line ends up in some node
or in `CertDraft.unplaced` (shown as a warning).
"""
from typing import List, Optional, TypedDict


class Source(TypedDict, total=False):
    file: str        # configuration file name
    table: int       # table index in the document body
    row: int         # row index in that table
    para: int        # paragraph index inside the cell (when one cell holds several lines)
    text: str        # the raw source text, for the side-by-side view


class Qty(TypedDict, total=False):
    n: Optional[float]   # per-certificate quantity (already multiplied by the machine count), None when unknown
    unit: str            # "unit", "set", "roll"…, as written
    raw: str             # as printed in the certificate, e.g. "02 unit"
    per_machine: str     # as written in the configuration line, e.g. "01 unit"


class LabelFields(TypedDict, total=False):
    model: str
    ref: str
    lot: List[str]
    sn: List[str]
    year: str            # year of manufacture, "2026"
    flags: List[str]     # human-readable doubts ("two photos show different serials: …"); a flagged value is shown red, never silently printed


class Node(TypedDict, total=False):
    id: str              # stable id, e.g. "m70/3/1"
    text: str            # the line as printed (verbatim name + inline notes), without the quantity
    lines: List[str]     # further lines of the same row as printed ("Model: Virid", "Manufacturer: Volk", "(purchased directly from Volk)")
    qty: Qty
    level: int           # 1 = supplied of the machine, 2 = part of a level-1 item, 3 = …
    intro: bool          # the row introduces children ("… Included equipment:", "… includes at least:")
    children: List["Node"]
    label: LabelFields   # filled from labels later (empty from the parser)
    source: Source


class Machine(TypedDict, total=False):
    id: str              # "m70"
    stt: str             # STT of the machine in the configuration / contract ("70"); certificates are sorted by it
    stt_hd: str          # "contract item number" when the certificate template has that column
    title: str           # bold first line ("YAG laser (ophthalmic YAG laser system)")
    lines: List[str]     # the header lines after the title, verbatim and in order ("Model/Product code: YC-200", "Brand: NIDEK", …)
    qty: Qty             # machine count
    intro: str           # closing italic line, "Included equipment:" (or the wording of the source, e.g. "Supplied with:")
    children: List[Node] # first child is always the "Main unit" row (added by the parser when the source has none)
    label: LabelFields
    source: Source


class CertDraft(TypedDict, total=False):
    machines: List[Machine]     # sorted by numeric STT
    unplaced: List[Source]      # source lines the parser could not place (a warning, never silently dropped)
    warnings: List[str]
    files: List[str]            # configuration files used
