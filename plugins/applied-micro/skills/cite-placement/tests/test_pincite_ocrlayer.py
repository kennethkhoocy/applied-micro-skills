"""ocr_layer injection geometry: body text is readable but positionally
inert for page_map; band rows at true folio positions verify a map. Plus
the body-dir/source-PDF binding (coverage + provenance manifest) that keeps
a reused OCR dir from injecting another document's text."""
import json
import sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite.ocr_layer import (  # noqa: E402
    _sha256_file, inject, load_body_dir, sanitize)
from pincite.page_map import _band_candidates, build_page_map  # noqa: E402


def _blank_pdf(path, n=4, w=503, h=792):
    doc = fitz.open()
    for _ in range(n):
        doc.new_page(width=w, height=h)
    doc.save(str(path))
    doc.close()


def test_inject_body_and_folios(tmp_path):
    src = tmp_path / "src.pdf"
    out = tmp_path / "out.pdf"
    _blank_pdf(src)
    h = 792.0
    body = {i: "The quick brown fox counted 999 sheep.\nSecond line here."
            for i in range(4)}
    rows = {i: [(60.0, 0.05 * h, str(427 + i) + " W. EDWARDS DEMING")]
            for i in range(4)}
    inject(str(src), str(out), body_md=body, rows=rows)

    doc = fitz.open(str(out))
    for i in range(4):
        text = doc[i].get_text()
        # body layer is extractable (locator food)
        assert "quick brown fox counted 999" in text
        # folio row is extractable
        assert str(427 + i) in text
        cands, _letter, _pageof, _deep = _band_candidates(doc[i])
        # true folio in band
        assert (427 + i) in cands
        # body number positionally fenced out of the bands
        assert 999 not in cands
    doc.close()

    pm = build_page_map(str(out), 427, None)
    assert pm["verified"], pm.get("reason")
    printed = [p["printed_page"] for p in pm["pages"]]
    assert printed == [427, 428, 429, 430]


def test_inject_refuses_inplace(tmp_path):
    src = tmp_path / "src.pdf"
    _blank_pdf(src)
    with pytest.raises(ValueError):
        inject(str(src), str(src))


def _body_dir(path, pages, text="page {n} text"):
    """A body dir covering `pages` (1-based) with correctly padded names."""
    path.mkdir(parents=True, exist_ok=True)
    for n in pages:
        (path / f"page_{n:04d}.md").write_text(
            text.format(n=n), encoding="utf-8")
    return path


def test_body_dir_roundtrip_and_sanitize(tmp_path):
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=3)
    d = _body_dir(tmp_path / "md", [1, 2])
    (d / "page_0003.md").write_text("en–dash “q”", encoding="utf-8")
    body = load_body_dir(str(d), str(src))
    assert list(body) == [0, 1, 2]
    assert sanitize(body[2]) == 'en-dash "q"'


def test_body_dir_ignores_non_page_files(tmp_path):
    # names that do not start with "page_" are none of our business
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=2)
    d = tmp_path / "md"
    d.mkdir()
    (d / "page_0001.md").write_text("one", encoding="utf-8")
    (d / "page_0002.md").write_text("two", encoding="utf-8")
    (d / "README.md").write_text("notes", encoding="utf-8")
    body = load_body_dir(str(d), str(src))
    assert body == {0: "one", 1: "two"}


def test_body_dir_rejects_stray_page_file(tmp_path):
    # a reused/interrupted OCR dir: page_0001_old.md previously parsed as
    # page 1 and OVERWROTE page_0001.md, injecting another document's text
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=1)
    d = tmp_path / "md"
    d.mkdir()
    (d / "page_0001.md").write_text("real page one", encoding="utf-8")
    (d / "page_0001_old.md").write_text("STALE TEXT", encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_body_dir(str(d), str(src))
    assert "page_0001_old.md" in str(exc.value)


def test_body_dir_rejects_unpadded_page_name(tmp_path):
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=1)
    d = tmp_path / "md"
    d.mkdir()
    (d / "page_0001.md").write_text("real page one", encoding="utf-8")
    (d / "page_1.md").write_text("STALE TEXT", encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_body_dir(str(d), str(src))
    assert "page_1.md" in str(exc.value)


def test_body_dir_rejects_backup_suffix(tmp_path):
    # not silently ignored: a .bak beside the live file means a dirty dir
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=1)
    d = tmp_path / "md"
    d.mkdir()
    (d / "page_0001.md").write_text("real page one", encoding="utf-8")
    (d / "page_0001.md.bak").write_text("STALE TEXT", encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_body_dir(str(d), str(src))
    assert "page_0001.md.bak" in str(exc.value)


def test_body_dir_rejects_page_zero(tmp_path):
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=1)
    d = tmp_path / "md"
    d.mkdir()
    (d / "page_0000.md").write_text("zero", encoding="utf-8")
    with pytest.raises(ValueError):
        load_body_dir(str(d), str(src))


def test_body_dir_rejects_missing_or_empty_dir(tmp_path):
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=1)
    with pytest.raises(ValueError):
        load_body_dir(str(tmp_path / "nope"), str(src))
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError):
        load_body_dir(str(empty), str(src))


# --- body dir bound to its source PDF (R2-11) --------------------------------

def test_body_dir_rejects_interrupted_run_gap(tmp_path):
    # an interrupted OCR run: pages 1-2 written (page_0002.md correctly named
    # but stale from the previous document), 3-4 never produced. Before the
    # coverage gate this loaded clean and injected doc-B text as page 2.
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=4)
    d = _body_dir(tmp_path / "md", [1, 2], text="DOC-B page {n}")
    with pytest.raises(ValueError) as exc:
        load_body_dir(str(d), str(src))
    msg = str(exc.value)
    assert "missing page(s) 3, 4" in msg
    # a failed gate must never leave a manifest that would certify the dir
    assert not (d / "manifest.json").exists()


def test_body_dir_rejects_extra_pages(tmp_path):
    # a longer document's dir: page numbers beyond this PDF's range
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=3)
    d = _body_dir(tmp_path / "md", [1, 2, 3, 4, 5])
    with pytest.raises(ValueError) as exc:
        load_body_dir(str(d), str(src))
    assert "page(s) 4, 5" in str(exc.value)
    assert not (d / "manifest.json").exists()


def test_body_dir_bootstraps_manifest_then_verifies(tmp_path):
    # happy path: full coverage, no manifest -> one is written keyed to the
    # PDF, and the next load verifies against it
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=4)
    d = _body_dir(tmp_path / "md", [1, 2, 3, 4])
    body = load_body_dir(str(d), str(src))
    assert sorted(body) == [0, 1, 2, 3]
    mf = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    assert mf["pdf_sha256"] == _sha256_file(str(src))
    assert mf["pdf_page_count"] == 4 and mf["partial"] is False
    # idempotent: second load verifies, does not rewrite a different digest
    again = load_body_dir(str(d), str(src))
    assert again == body
    assert json.loads((d / "manifest.json").read_text(encoding="utf-8")) == mf


def test_body_dir_rejects_other_pdf_after_bootstrap(tmp_path):
    # THE finding: a reused dir whose files are all correctly named and whose
    # page COUNT matches. Only the digest can tell the documents apart.
    pdf_b = tmp_path / "doc_b.pdf"
    _blank_pdf(pdf_b, n=4, w=503)
    pdf_a = tmp_path / "doc_a.pdf"
    _blank_pdf(pdf_a, n=4, w=540)  # same page count, different document
    assert _sha256_file(str(pdf_a)) != _sha256_file(str(pdf_b))

    d = _body_dir(tmp_path / "md", [1, 2, 3, 4],
                  text="DOC-B page {n}: thrift deregulation caused the crisis.")
    load_body_dir(str(d), str(pdf_b))  # legitimately bound to doc B

    with pytest.raises(ValueError) as exc:
        load_body_dir(str(d), str(pdf_a))
    msg = str(exc.value)
    assert _sha256_file(str(pdf_b)) in msg and _sha256_file(str(pdf_a)) in msg
    assert "DIFFERENT PDF" in msg
    # and the manifest still names doc B
    mf = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    assert mf["pdf_sha256"] == _sha256_file(str(pdf_b))


def test_body_dir_rejects_unusable_manifest(tmp_path):
    src = tmp_path / "src.pdf"
    _blank_pdf(src, n=2)
    d = _body_dir(tmp_path / "md", [1, 2])
    (d / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_body_dir(str(d), str(src))
    assert "pdf_sha256" in str(exc.value)
    (d / "manifest.json").write_text("not json at all", encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_body_dir(str(d), str(src))
    assert "unreadable provenance manifest" in str(exc.value)


def test_allow_partial_body_is_explicit_and_still_digest_bound(tmp_path):
    # a deliberate lightonocr --pages run: the gap is allowed only on the
    # operator flag, and the dir is still nailed to the PDF it came from
    pdf_a = tmp_path / "doc_a.pdf"
    _blank_pdf(pdf_a, n=4, w=503)
    pdf_b = tmp_path / "doc_b.pdf"
    _blank_pdf(pdf_b, n=4, w=540)
    d = _body_dir(tmp_path / "md", [2, 3])
    body = load_body_dir(str(d), str(pdf_a), allow_partial=True)
    assert sorted(body) == [1, 2]
    mf = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    assert mf["partial"] is True
    with pytest.raises(ValueError) as exc:
        load_body_dir(str(d), str(pdf_b), allow_partial=True)
    assert "DIFFERENT PDF" in str(exc.value)


def test_inject_body_dir_route_is_gated(tmp_path):
    # injection-time enforcement: the dir is bound to the PDF being injected
    pdf_b = tmp_path / "doc_b.pdf"
    _blank_pdf(pdf_b, n=4, w=503)
    pdf_a = tmp_path / "doc_a.pdf"
    _blank_pdf(pdf_a, n=4, w=540)
    d = _body_dir(tmp_path / "md", [1, 2, 3, 4],
                  text="DOC-B page {n}: thrift deregulation caused the crisis.")

    good = tmp_path / "b_relayered.pdf"
    stats = inject(str(pdf_b), str(good), body_dir=str(d))
    assert stats["body_pages"] == 4
    doc = fitz.open(str(good))
    assert "DOC-B page 2" in doc[1].get_text()
    doc.close()

    bad = tmp_path / "a_relayered.pdf"
    with pytest.raises(ValueError) as exc:
        inject(str(pdf_a), str(bad), body_dir=str(d))
    assert "DIFFERENT PDF" in str(exc.value)
    assert not bad.exists()  # no manufactured artifact left behind

    with pytest.raises(ValueError) as exc:
        inject(str(pdf_b), str(tmp_path / "both.pdf"),
               body_md={0: "x"}, body_dir=str(d))
    assert "not both" in str(exc.value)


def test_inject_rejects_body_loaded_for_another_pdf(tmp_path):
    # the drift path: a caller loads the dir for doc B, then injects doc A
    pdf_b = tmp_path / "doc_b.pdf"
    _blank_pdf(pdf_b, n=4, w=503)
    pdf_a = tmp_path / "doc_a.pdf"
    _blank_pdf(pdf_a, n=4, w=540)
    d = _body_dir(tmp_path / "md", [1, 2, 3, 4], text="DOC-B page {n}")
    body = load_body_dir(str(d), str(pdf_b))
    assert body == {i: f"DOC-B page {i + 1}" for i in range(4)}  # a plain dict
    out = tmp_path / "a_out.pdf"
    with pytest.raises(ValueError) as exc:
        inject(str(pdf_a), str(out), body_md=body)
    assert "another document's text" in str(exc.value)
    assert not out.exists()
    # a hand-built mapping is still free to go anywhere
    inject(str(pdf_a), str(out), body_md={0: "hand built"})
    assert out.exists()


def test_drop_pages_removes_trailing_sheet(tmp_path):
    # a text-bearing publisher copyright sheet at the end (no marker rule can
    # drop it) is physically omitted; folio map then verifies with exact span
    src = tmp_path / "src.pdf"
    out = tmp_path / "out.pdf"
    _blank_pdf(src, n=5)
    h = 792.0
    rows = {i: [(60.0, 0.05 * h, str(427 + i) + " HEAD")] for i in range(4)}
    body = {4: "Copyright 1988 by the publisher, all rights reserved."}
    inject(str(src), str(out), body_md=body, rows=rows, drop_pages=[4])
    doc = fitz.open(str(out))
    assert doc.page_count == 4
    assert "Copyright 1988" not in "".join(p.get_text() for p in doc)
    doc.close()
    pm = build_page_map(str(out), 427, 430)
    assert pm["verified"], pm.get("reason")

    with pytest.raises(ValueError):
        inject(str(src), str(tmp_path / "bad.pdf"), drop_pages=[99])


def test_dense_body_stays_out_of_deep_zone(tmp_path):
    # 150 wrapped lines must still sit above y0=0.70h so the deep-margin
    # relief can never adopt an injected body line as bot_i folio
    src = tmp_path / "src.pdf"
    out = tmp_path / "out.pdf"
    _blank_pdf(src, n=1)
    body = {0: "\n".join("word " * 30 for _ in range(150))}
    inject(str(src), str(out), body_md=body)
    doc = fitz.open(str(out))
    h = doc[0].rect.height
    ymax = 0.0
    for b in doc[0].get_text("dict")["blocks"]:
        if "lines" in b:
            ymax = max(ymax, b["bbox"][3])
    doc.close()
    assert ymax < 0.70 * h
