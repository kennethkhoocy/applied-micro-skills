"""Re-layer a scanned/junk-layer PDF with invisible OCR text so the pincite
pipeline can read it (cmd_extract's fitz get_text and page_map's
_band_candidates both consume the PDF text layer directly — Markdown OCR
output alone feeds neither).

Two independent invisible layers (render_mode=3):

- BODY: per-page Markdown from the pdf skill's LightOnOCR runner
  (lightonocr_run.py --per-page-dir — GPU, quality text for the locator),
  wrapped and laid into the safe mid-page span y in [0.20h, 0.68h]. That
  span is outside both page-map bands (top: block entirely above 0.16h;
  bottom: block entirely below 0.82h) and the deep-relief zone (last block,
  y0 > 0.70h), so an injected body line can never read as a folio anchor by
  position.
- BANDS: easyocr rows (GPU, word boxes) from the top/bottom margin strips,
  inserted at their TRUE positions so printed folios land inside the bands
  page_map scans. Junk rows are expected and left in: page_map's
  repeated-offset, one-candidate-per-page and segment rules absorb them (a
  stray can only shrink the mapped region, never shift a printed number).
  Low-confidence fragments (< conf_min) are dropped — real folios read at
  0.9+ on live scans while degraded-italic noise reads under 0.3.

The source PDF is never modified; output goes to a new path. Existing text
layers (repository watermarks, hybrid OCR layers) are left in place — the
same absorption rules cover them, and identical watermark digits on every
page propose non-constant offsets that can never verify.

CLI:
    python -m pincite.ocr_layer in.pdf out.pdf [--body-dir DIR] [--no-bands]

--body-dir holds page_NNNN.md files (NNNN = true 1-based page number, four
digits, no other page_* names — a stray is fatal, see load_body_dir); omit
it for hybrids that only need folio anchors (existing body layer kept).

A body dir is BOUND TO ONE SOURCE PDF by two gates, both enforced at
injection time (inject(..., body_dir=...) -> load_body_dir), because a
reused or interrupted OCR directory whose files happen to be named
correctly would otherwise inject another document's text and have it read
back as a verbatim quote — manufactured evidence that passes every later
check:

- COVERAGE: the dir's page set must equal exactly 1..page_count of pdf_in
  (checked BEFORE --drop-pages, which runs after injection). Missing pages
  (an interrupted run) or extra pages (a longer document's dir) are fatal
  and named. A deliberately partial dir (lightonocr_run.py --pages) is
  operator-explicit only: --allow-partial-body / allow_partial=True, which
  still rejects extra pages and still enforces the digest below.
- PROVENANCE: manifest.json in the dir carries {"pdf_sha256": ...}; it is
  verified against sha256(pdf_in) and a mismatch is fatal, naming both
  digests. A dir with no manifest (a legacy dir, or a fresh OCR run)
  bootstraps one keyed to pdf_in on first use, ONLY once coverage passes,
  and says so — so the first use is guarded by coverage and every later
  use of that dir against a different PDF dies on the digest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import textwrap
import time
from pathlib import Path

import fitz

# geometry mirrors page_map._band_candidates (top y1<0.16h; bottom y0>0.82h;
# deep relief y0>0.70h) — body stays strictly inside these fences
TOP_FRAC = 0.16
BOT_FRAC = 0.70
BODY_Y0 = 0.20
BODY_Y1 = 0.68
WRAP = 100
DPI = 300
CONF_MIN = 0.4

# body-dir filenames: exactly page_NNNN.md, nothing else (see load_body_dir)
_PAGE_MD_RE = re.compile(r"^page_(\d{4})\.md$")

# provenance file binding a body dir to the PDF it was OCR'd from
MANIFEST_NAME = "manifest.json"


class _BoundBody(dict):
    """{0-based page: text} carrying the sha256 of the PDF it was bound to.

    A plain dict everywhere it matters (equality, iteration, json); the
    stamp only lets inject() catch a body dir loaded against one PDF and
    injected into another.
    """

    pdf_sha256 = ""

# helv is latin-1 only: map the typographic characters OCR text carries to
# latin-1 survivors; everything else falls to '?' (the locator draws quotes
# FROM the extracted text and matches against the same text, so the mapping
# only has to be consistent, not lossless)
_TRANS = {
    0x2013: "-", 0x2014: "-", 0x2012: "-", 0x2010: "-", 0x2011: "-",
    0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"',
    0x2026: "...", 0xFB01: "fi", 0xFB02: "fl", 0x00A0: " ",
    0x2032: "'", 0x2212: "-",
}


def sanitize(s: str) -> str:
    s = s.translate(_TRANS)
    return s.encode("latin-1", "replace").decode("latin-1")


def band_rows(pdf_path: str, conf_min: float = CONF_MIN, dpi: int = DPI,
              pages: "list[int] | None" = None) -> "dict[int, list[tuple[float, float, str]]]":
    """easyocr the top/bottom margin strips of every page.

    Returns {0-based page: [(x_pt, y_center_pt, row_text), ...]} in PDF
    points. Fragments are grouped into visual rows (cluster by center-y,
    join left-to-right) so a folio line inserts as ONE line — the deep
    relief in page_map only believes single-line pure-folio blocks.
    """
    import numpy as np
    import easyocr

    reader = easyocr.Reader(["en"], gpu=True, verbose=False)
    zoom = dpi / 72.0
    out: dict[int, list[tuple[float, float, str]]] = {}
    doc = fitz.open(pdf_path)
    try:
        idxs = range(doc.page_count) if pages is None else pages
        for pno in idxs:
            page = doc[pno]
            r = page.rect
            h = r.height
            rows: list[tuple[float, float, str]] = []
            for clip in (fitz.Rect(0, 0, r.width, TOP_FRAC * h),
                         fitz.Rect(0, BOT_FRAC * h, r.width, h)):
                pix = page.get_pixmap(clip=clip, dpi=dpi)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                    pix.height, pix.width, pix.n)[:, :, :3]
                frags = []
                for box, text, conf in reader.readtext(img):
                    if conf < conf_min or not text.strip():
                        continue
                    xs = [p[0] for p in box]
                    ys = [p[1] for p in box]
                    frags.append((min(xs), (min(ys) + max(ys)) / 2.0,
                                  max(ys) - min(ys), text.strip()))
                if not frags:
                    continue
                med_h = sorted(f[2] for f in frags)[len(frags) // 2]
                frags.sort(key=lambda f: f[1])
                cluster: list = []
                clusters: list[list] = []
                for f in frags:
                    if cluster and f[1] - cluster[-1][1] > 0.7 * med_h:
                        clusters.append(cluster)
                        cluster = []
                    cluster.append(f)
                if cluster:
                    clusters.append(cluster)
                for cl in clusters:
                    cl.sort(key=lambda f: f[0])
                    x_pt = cl[0][0] / zoom + clip.x0
                    y_pt = (sum(f[1] for f in cl) / len(cl)) / zoom + clip.y0
                    rows.append((x_pt, y_pt, " ".join(f[3] for f in cl)))
            if rows:
                out[pno] = rows
    finally:
        doc.close()
    return out


def inject(pdf_in: str, pdf_out: str,
           body_md: "dict[int, str] | None" = None,
           rows: "dict[int, list[tuple[float, float, str]]] | None" = None,
           drop_pages: "list[int] | None" = None,
           body_dir: "str | None" = None,
           allow_partial_body: bool = False) -> "dict[str, int]":
    """Write pdf_out = pdf_in + invisible body/band text layers.

    body_dir is the gated route for a directory of page_NNNN.md files: the
    dir is loaded and BOUND TO pdf_in here (coverage + provenance manifest,
    see load_body_dir), so a reused or interrupted OCR dir cannot inject
    another document's text into this PDF. Pass body_dir or body_md, never
    both; body_md stays the raw route for callers that build the mapping
    themselves (synthetic tests, in-memory OCR).

    drop_pages (0-based, into the ORIGINAL page order) physically omits
    repository-added sheets — e.g. a trailing publisher copyright page —
    from the derived PDF. That is the sanctioned answer when such a sheet
    carries text (so no trailing-marker rule can drop it) and breaks the
    span check: page_map's audited span gates stay untouched, and the
    derived artifact simply matches the published pagination. body_md and
    rows stay keyed by the ORIGINAL page indices; injection happens first,
    deletion last."""
    if Path(pdf_in).resolve() == Path(pdf_out).resolve():
        raise ValueError("refusing to overwrite the source PDF in place")
    if body_dir is not None:
        if body_md is not None:
            raise ValueError(
                "inject: pass body_dir or body_md, not both (body_dir is "
                "the gated route; a body_md built from that dir would skip "
                "the coverage/provenance binding)")
        body_md = load_body_dir(body_dir, pdf_in,
                                allow_partial=allow_partial_body)
    elif isinstance(body_md, _BoundBody):
        # loaded from a body dir by an earlier call: re-check that the dir
        # was bound to THIS pdf, not to some other one the caller had open
        digest = _sha256_file(pdf_in)
        if body_md.pdf_sha256 != digest:
            raise ValueError(
                f"inject: body_md was loaded for a body dir bound to "
                f"pdf_sha256={body_md.pdf_sha256}, but pdf_in {pdf_in} is "
                f"sha256={digest} -- injecting it would put another "
                "document's text into this PDF")
    doc = fitz.open(pdf_in)
    try:
        for pno in range(doc.page_count):
            page = doc[pno]
            h = page.rect.height
            md = (body_md or {}).get(pno, "")
            if md.strip():
                lines: list[str] = []
                for raw in md.splitlines():
                    raw = raw.rstrip()
                    if not raw:
                        continue
                    lines.extend(textwrap.wrap(raw, WRAP) or [raw])
                if lines:
                    span = (BODY_Y1 - BODY_Y0) * h
                    step = span / max(len(lines), 1)
                    fs = max(1.0, min(4.0, step * 0.8))
                    y = BODY_Y0 * h + fs
                    for ln in lines:
                        page.insert_text((36, y), sanitize(ln), fontsize=fs,
                                         fontname="helv", render_mode=3)
                        y += step
            for x_pt, y_pt, text in (rows or {}).get(pno, []):
                t = sanitize(text)
                if not t:
                    continue
                fs = 6.0
                # baseline sits a hair under the row's visual center; keep
                # the whole glyph box inside its band
                y = min(max(y_pt + fs * 0.35, fs), h - 2)
                page.insert_text((max(x_pt, 2), y), t, fontsize=fs,
                                 fontname="helv", render_mode=3)
        for pno in sorted(set(drop_pages or []), reverse=True):
            if not 0 <= pno < doc.page_count:
                raise ValueError(f"drop_pages: page {pno} out of range")
            doc.delete_page(pno)
        doc.save(pdf_out, garbage=3, deflate=True)
        return {"body_pages": len(body_md or {}),
                "band_rows": sum(len(v) for v in (rows or {}).values())}
    finally:
        doc.close()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pdf_page_count(pdf_path: str) -> int:
    doc = fitz.open(pdf_path)
    try:
        return doc.page_count
    finally:
        doc.close()


def _fmt_pages(nums: "list[int]", cap: int = 12) -> str:
    head = ", ".join(str(n) for n in nums[:cap])
    return head if len(nums) <= cap else f"{head}, ... (+{len(nums) - cap} more)"


def _write_text_retry(path: Path, text: str, attempts: int = 4) -> None:
    """Dropbox/AV briefly lock just-created files; retry PermissionError."""
    for i in range(attempts):
        try:
            path.write_text(text, encoding="utf-8")
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.25 * (i + 1))


def _bind_manifest(d: Path, pdf_in: str, *, partial: bool, pages: int) -> str:
    """Verify (or bootstrap) d/manifest.json against sha256(pdf_in).

    Returns the source PDF's digest. Called only after the coverage gate
    passes, so a bootstrapped manifest can never certify an interrupted or
    foreign dir.
    """
    mf = d / MANIFEST_NAME
    digest = _sha256_file(pdf_in)
    if mf.exists():
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise ValueError(
                f"load_body_dir: unreadable provenance manifest {mf}: {exc} "
                "-- the body dir cannot be bound to a source PDF; re-run the "
                "OCR into an empty dir, or delete the manifest to re-bind")
        recorded = data.get("pdf_sha256") if isinstance(data, dict) else None
        if not isinstance(recorded, str) or not recorded.strip():
            raise ValueError(
                f"load_body_dir: provenance manifest {mf} carries no "
                "'pdf_sha256' -- the body dir cannot be bound to a source "
                "PDF; delete the manifest to re-bind it to this PDF")
        if recorded.strip().lower() != digest:
            raise ValueError(
                f"load_body_dir: body dir {d} belongs to a DIFFERENT PDF: "
                f"manifest pdf_sha256={recorded.strip().lower()} but "
                f"{pdf_in} is sha256={digest}. Injecting it would put "
                "another document's text into this PDF and it would read "
                "back as a verbatim quote; re-run the OCR for this PDF into "
                "an empty dir")
        return digest
    payload = {
        "pdf_sha256": digest,
        "pdf_path": str(Path(pdf_in).resolve()),
        "pdf_page_count": pages,
        "body_pages": len([p for p in d.iterdir()
                           if _PAGE_MD_RE.match(p.name)]),
        "partial": bool(partial),
        "written_by": "pincite.ocr_layer",
        "written_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    try:
        _write_text_retry(mf, json.dumps(payload, indent=2) + "\n")
    except OSError as exc:
        raise ValueError(
            f"load_body_dir: cannot write provenance manifest {mf}: {exc} "
            "-- refusing to inject an unbound body dir; make the dir "
            "writable or supply a manifest.json with the PDF's sha256")
    print(f"ocr_layer: bound body dir {d} to {pdf_in} "
          f"(wrote {MANIFEST_NAME}, pdf_sha256={digest})")
    return digest


def load_body_dir(body_dir: str, pdf_in: str,
                  allow_partial: bool = False) -> "dict[int, str]":
    """page_NNNN.md (1-based true page number) -> {0-based page: text}.

    Only the exact name page_NNNN.md (four digits) is accepted. Any other
    entry whose name begins with "page_" is FATAL rather than ignored,
    because a reused or interrupted OCR directory is the hazard: under a
    loose glob, page_0001_old.md and page_1.md both parsed as page 1 and
    the later one overwrote page_0001.md, so another document's text got
    injected into the derived PDF and then read back as a verbatim
    artifact — false evidence that looks exactly like real evidence.
    Names not starting with "page_" (README.md) are ignored; manifest.json
    is read as provenance, below. The prefix test is case-insensitive so a
    Page_0001.md that this loader would otherwise skip cannot silently
    drop a page on a case-insensitive filesystem.

    Correct names alone do not make a dir this PDF's, so the dir is bound
    to pdf_in by two further gates (both fatal, see the module docstring):

    1. COVERAGE — the page set must equal exactly 1..page_count(pdf_in),
       counted BEFORE any --drop-pages. A gap (interrupted run) or an
       out-of-range page (another document's dir) is named and fatal.
       allow_partial=True is the operator-explicit escape for a deliberate
       partial OCR (lightonocr_run.py --pages); it still rejects pages
       outside the PDF's range and still enforces gate 2.
    2. PROVENANCE — manifest.json's "pdf_sha256" must equal sha256(pdf_in).
       A dir with no manifest gets one written (keyed to pdf_in) on first
       use once gate 1 has passed, so legacy dirs bootstrap once while any
       later reuse against a different PDF dies on the digest.

    The returned mapping is a dict stamped with that digest (_BoundBody),
    so inject() also catches a dir loaded for one PDF and then injected
    into another.
    """
    d = Path(body_dir)
    if not d.is_dir():
        raise ValueError(f"load_body_dir: not a directory: {body_dir}")
    out: dict[int, str] = {}
    seen: dict[int, str] = {}
    for f in sorted(d.iterdir()):
        if not f.name.lower().startswith("page_"):
            continue
        m = _PAGE_MD_RE.match(f.name)
        if m is None or not f.is_file():
            raise ValueError(
                f"load_body_dir: stray page entry {f.name!r} in {body_dir} "
                "(expected exactly page_NNNN.md, four digits, a regular "
                "file) -- a reused or interrupted OCR directory can inject "
                "another document's text; re-run the OCR into an empty dir "
                "or delete the stray")
        n = int(m.group(1))
        if n < 1:
            raise ValueError(
                f"load_body_dir: page number 0 in {f.name!r} in {body_dir} "
                "(page_NNNN.md is 1-based)")
        if n in seen:  # unreachable under the exact regex; guard the parse
            raise ValueError(
                f"load_body_dir: duplicate page {n} in {body_dir}: "
                f"{seen[n]!r} and {f.name!r}")
        seen[n] = f.name
        out[n - 1] = f.read_text(encoding="utf-8")
    if not out:
        raise ValueError(
            f"load_body_dir: no page_NNNN.md files in {body_dir}")

    n_pages = _pdf_page_count(pdf_in)
    present = set(seen)
    extra = sorted(present - set(range(1, n_pages + 1)))
    missing = sorted(set(range(1, n_pages + 1)) - present)
    if extra:
        raise ValueError(
            f"load_body_dir: body dir {body_dir} covers page(s) "
            f"{_fmt_pages(extra)} that do not exist in {pdf_in} "
            f"({n_pages} pages) -- the dir belongs to another document; "
            "re-run the OCR for this PDF into an empty dir")
    if missing and not allow_partial:
        raise ValueError(
            f"load_body_dir: body dir {body_dir} is missing page(s) "
            f"{_fmt_pages(missing)} of {pdf_in} ({n_pages} pages) -- an "
            "interrupted or reused OCR dir; re-run the OCR into an empty "
            "dir, or pass --allow-partial-body if the gap is deliberate")
    bound = _BoundBody(out)
    bound.pdf_sha256 = _bind_manifest(d, pdf_in, partial=bool(missing),
                                      pages=n_pages)
    return bound


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pdf_in")
    ap.add_argument("pdf_out")
    ap.add_argument("--body-dir", default=None,
                    help="dir of page_NNNN.md files from lightonocr_run.py --per-page-dir")
    ap.add_argument("--no-bands", action="store_true",
                    help="skip easyocr band strips (body layer only)")
    ap.add_argument("--conf-min", type=float, default=CONF_MIN)
    ap.add_argument("--drop-pages", default=None,
                    help="comma list of 1-based ORIGINAL page numbers to omit "
                         "(repository-added sheets, e.g. a trailing copyright page)")
    ap.add_argument("--allow-partial-body", action="store_true",
                    help="accept a body dir that covers only some of the PDF's "
                         "pages (deliberate lightonocr --pages run); the "
                         "provenance manifest is still enforced")
    args = ap.parse_args()

    rows = None if args.no_bands else band_rows(args.pdf_in, conf_min=args.conf_min)
    drops = ([int(x) - 1 for x in args.drop_pages.split(",") if x.strip()]
             if args.drop_pages else None)
    stats = inject(args.pdf_in, args.pdf_out, rows=rows, drop_pages=drops,
                   body_dir=args.body_dir,
                   allow_partial_body=args.allow_partial_body)
    print(f"ocr_layer: wrote {args.pdf_out} "
          f"(body pages: {stats['body_pages']}, band rows: {stats['band_rows']})")


if __name__ == "__main__":
    main()
