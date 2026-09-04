"""Acquisition cascade: cache -> manual folder -> OA -> LibKey -> HeinOnline.

Routed by `work["type"]` (v2): articles run the full cascade; books/chapters
swap LibKey/HeinOnline (low yield on monographs) for an Exa search that looks
for the book on an entitled platform, then fall back to a manual PDF drop;
cases skip the cascade entirely for a generic search for a public copy of the
judgment (any jurisdiction).

The cache is global but keyed by cite_key alone, which is unique only within
one project, so every hit is checked against the meta.json written beside it
(title, DOI; case opinions carry their own case_cite) before it is trusted.

Proxied routes are serialized by the caller with a 4 s gap (AUP posture).
Publisher-PDF quirks are handled minimally: Wiley epdf viewer URLs are
rewritten to pdfdirect. Anything else that lands on an HTML page is
recorded needs-manual with the final URL so the RA can fetch it by hand.
ponytail: per-publisher rules grow here one at a time, as they bite.
"""
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

from pincite.proxy_session import (CACHE_ROOT_DEFAULT, LIBKEY_LIBRARY,  # noqa: F401
                                   PROXY_HOST, PROXY_PREFIX, MfaRequired,
                                   get_user_env, proxy_credential)

LIBKEY_URL = "https://libkey.io/libraries/%s/{doi}" % LIBKEY_LIBRARY
# The proxy user name doubles as the Unpaywall/CrossRef polite-pool contact
# address unless CITE_PLACEMENT_CONTACT_EMAIL says otherwise; both are read
# through get_user_env because a long-lived shell may predate the setx.
DEFAULT_EMAIL = "unknown@example.invalid"
CONTACT_EMAIL = (get_user_env("CITE_PLACEMENT_CONTACT_EMAIL")
                 or proxy_credential("USER") or DEFAULT_EMAIL)
_UA = {"User-Agent": "cite-placement-pincite/1.0 (mailto:%s)" % CONTACT_EMAIL}


# A cite key is ONE path component and nothing else. These are the shapes
# that stop being one: a separator (either slash — Windows accepts both), a
# drive or UNC prefix, a relative-parent component, and the empty or
# whitespace name that resolves to the root itself.
_UNSAFE_KEY = re.compile(r"[\\/]|^[A-Za-z]:|^\s*$|\x00")
# Characters Win32 will not store in a name at all, plus the colon it reads as
# an alternate-data-stream separator ("safe:name" writes the stream "name" on
# the file "safe") and the control range no filesystem here accepts.
_WIN32_INVALID = re.compile(r'[<>:"|?*\x00-\x1f]')
# Names Win32 resolves to a DOS device wherever they appear and whatever
# extension follows them: "NUL" is not a directory, it is the null device.
_DOS_DEVICE = re.compile(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)")


def unsafe_cite_key(key: str) -> str | None:
    """Why `key` cannot be a cache directory name, or None when it can.

    cite keys come out of citations.json and are used verbatim as path
    components, so what a malformed or hostile one addresses is decided
    here rather than at each of the call sites. Live, adopt took the
    valid-looking key "..\\..\\escaped-work" and wrote article.pdf two
    levels above the configured cache root (r1-M3); acquire and extract
    would have read and written it there too.

    Being a path component is necessary and not sufficient: Windows does not
    store the name it is handed. It strips trailing dots and spaces, so
    "paper." and "paper" are one directory and one work's cached PDF stands
    in for another's with the meta.json identity check none the wiser; it
    resolves a reserved DOS basename to a device with or without an
    extension; and it refuses a set of characters outright, which turns a key
    the guard admitted into a failure at the filesystem instead. Each of
    those is refused here, at the one place every caller passes through
    (r2-M4). What stays admitted is every shape ingest actually writes —
    dots, dashes, underscores, digits and non-ASCII letters.
    """
    if not isinstance(key, str):
        return f"cite key is {type(key).__name__}, not a string"
    if _UNSAFE_KEY.search(key):
        return (f"cite key {key!r} is a path, not a directory name (it carries "
                "a separator, a drive, or is empty)")
    if key.strip(". ") == "" or os.path.isabs(key):
        return f"cite key {key!r} does not name a directory of its own"
    if _WIN32_INVALID.search(key):
        return (f"cite key {key!r} carries a character Windows will not store "
                "in a name (or the ':' it reads as a data-stream separator)")
    if key != key.rstrip(". ") or key != key.lstrip() or key != key.strip():
        return (f"cite key {key!r} ends or begins in what Win32 strips off a "
                "name, so it addresses the same directory as its trimmed form")
    if _DOS_DEVICE.match(key):
        return (f"cite key {key!r} is a reserved DOS device name, which names "
                "a device rather than a directory whatever follows it")
    return None


def cache_root() -> Path:
    """The fulltext cache root, read from the environment at CALL time.

    A long-lived process (pytest, a stage loop) can have the variable set
    after this module was imported, so the root is never bound at import.
    """
    return Path(os.environ.get(
        "CITE_PLACEMENT_CACHE_ROOT", str(CACHE_ROOT_DEFAULT))) / "fulltext"


def cache_dir(key: str) -> Path:
    """The cache directory for one cite key, always inside the cache root."""
    root = cache_root()
    why = unsafe_cite_key(key)
    if why:
        raise ValueError(why)
    d = root / key
    # the syntactic test above is the rule; this is the check that the rule
    # held, run against the paths themselves so a key the rule somehow admits
    # still cannot address anything outside the root
    resolved, rroot = d.resolve(), root.resolve()
    if resolved == rroot or not resolved.is_relative_to(rroot):
        raise ValueError(f"cite key {key!r} resolves outside the cache root")
    return d


def http_json(url: str) -> dict | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=30) as r:
            return json.load(r)
    except Exception:
        return None


def download_pdf(url: str) -> bytes | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=120) as r:
            body = r.read()
        return body if body[:5] == b"%PDF-" else None
    except Exception:
        return None


def http_get(url: str) -> bytes | None:
    """Raw body of a public page; None on any HTTP or transport failure."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_UA),
                                    timeout=60) as r:
            return r.read()
    except Exception:
        return None


def resolve_oa(doi: str, email: str) -> str | None:
    j = http_json(f"https://api.unpaywall.org/v2/{doi}?email={urllib.parse.quote(email)}")
    loc = (j or {}).get("best_oa_location") or {}
    if loc.get("url_for_pdf"):
        return loc["url_for_pdf"]
    j = http_json(f"https://api.openalex.org/works/doi:{doi}")
    return ((j or {}).get("open_access") or {}).get("oa_url")


def crossref_pages(doi: str) -> tuple[int | None, int | None]:
    j = http_json(f"https://api.crossref.org/works/{urllib.parse.quote(doi)}")
    page = ((j or {}).get("message") or {}).get("page") or ""
    m = re.match(r"^(\d+)(?:\s*[-\u2013]\s*(\d+))?$", page.strip())
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2)) if m.group(2) else None


def _norm(s: str | None) -> str:
    """The collect pass's title normalization, kept local: acquire must not
    import pincite_pass (which imports acquire)."""
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def _norm_doi(s: str | None) -> str:
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", (s or "").strip().lower())


def _url_path(u: str) -> str:
    """A URL's PATH alone, unquoted and stripped of a trailing slash. Only the
    path is comparable across the proxy: EZproxy rewrites the host and rewrites
    or appends to the query, so anything else is noise.

    Case is KEPT: paths are case-sensitive on most origins, and casefolding
    collapsed distinct ones — a requested /Report.pdf accepted a landing on
    /report.pdf and filed its bytes under this key, and /Straße.pdf collided
    with /strasse.pdf (r4-F1). A proxy that genuinely rewrites the case of a
    path now misses and is recorded needs-manual, which is the accepted trade:
    a loud decline costs a hand fetch, wrong bytes cost a wrong pincite."""
    return urllib.parse.unquote(urllib.parse.urlparse(u).path).rstrip("/")


def _has_word(text: str, tok: str) -> bool:
    """Whether an already-casefolded alphabetic token appears as a WHOLE word.
    Substring matching let "Controllers and Fraudulence" satisfy "Control Fraud
    Doctrine" (r3-M3): a shared prefix is not a shared word."""
    return bool(tok) and re.search(rf"\b{re.escape(tok)}\b", text) is not None


def _has_number(text: str, num: str) -> bool:
    """Whether a citation's number appears as a WHOLE number: a requested 22
    must not be satisfied by the 22 inside 1225 (r3-M3). Only DIGIT boundaries
    are demanded rather than \\b, because PDF extraction routinely loses the
    space in "AC 22" — a folio glued to a letter still counts, one spliced into
    a longer number never does."""
    return re.search(rf"(?<!\d){re.escape(num)}(?!\d)", text) is not None


def _reset_cache_dir(d: Path, keep: str) -> None:
    """Drop everything a NEW artifact in this dir invalidates.

    pages.json is DERIVED from the artifact, and extract skips rebuilding a map
    that already exists (resume-safe), so a replacement PDF would otherwise
    inherit its predecessor's folios and pincite the wrong pages. The other
    artifact goes too: extract routes on which of article.pdf / opinion.json is
    present, so a leftover would keep sending the work down the old route.

    Order matters, so the deletions run in stages: the obsolete ARTIFACT first,
    then the meta.json that says whose artifact it was, then the derived map.
    Deleting metadata first meant a Windows lock on the PDF raised only after
    meta.json was already gone, and the surviving identity-less PDF was
    grandfathered into whatever project asked for the key next (r4-m1). A stage
    that leaves a survivor stops the rest: nothing that identifies an artifact
    may be removed while the artifact itself is still there.
    """
    order = ([["opinion.json"], ["pages.json"]] if keep == "article.pdf"
             else [["article.pdf"], ["meta.json"], ["pages.json"]])
    for group in order:
        for name in group:
            try:
                (d / name).unlink(missing_ok=True)
            except OSError:
                pass  # the survivor check below is what decides, not the errno
        if any((d / name).exists() for name in group):
            break  # a later stage would strip the survivor of its identity
    # a swallowed deletion (Windows sharing violation: a viewer still has the
    # PDF open) left the old map beside the new artifact and silently pincited
    # the wrong folios again, so verify rather than assume. The stage loop
    # checkpoints each work, so raising here keeps every earlier success.
    survivors = [str(d / name) for group in order for name in group
                 if (d / name).exists()]
    if survivors:
        raise RuntimeError(
            "cache reset failed: " + ", ".join(survivors)
            + " still in the cache dir — a stale artifact beside the new one "
              "pincites the wrong pages; close whatever holds the file and "
              "rerun acquire")


def _save(key: str, body: bytes, work: dict | None = None) -> str:
    d = cache_dir(key)
    d.mkdir(parents=True, exist_ok=True)
    _reset_cache_dir(d, keep="article.pdf")
    p = d / "article.pdf"
    p.write_bytes(body)
    # the cache is global but keyed by cite_key alone, which is only unique
    # within one project; meta.json records whose PDF this is
    (d / "meta.json").write_text(
        json.dumps({"title": (work or {}).get("title") or "",
                    "doi": (work or {}).get("doi")}), encoding="utf-8")
    return str(p)


def _cache_is_this_work(key: str, work: dict) -> bool:
    """Whether a cached article.pdf belongs to THIS work.

    A PDF standing here WITHOUT a meta.json is a torn dir, not a pre-meta
    legacy run: every acquisition writes the meta beside the artifact, and the
    one way to end up with one and not the other is a reset a file lock stopped
    part-way. That shape used to be grandfathered, so a later project resumed a
    PDF whose identity nothing could check (r4-m1); re-acquiring is the only
    verifiable answer. A dir with neither file is still trusted — there is no
    artifact to be wrong about — and so is an unreadable meta, which is
    genuinely uncheckable rather than merely absent.
    """
    d = cache_dir(key)
    p = d / "meta.json"
    if not p.exists():
        return not (d / "article.pdf").exists()
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        meta = None
    if not isinstance(meta, dict):
        return True  # unreadable meta: trust the dir rather than thrash
    if _norm(meta.get("title")) != _norm(work.get("title")):
        return False
    a, b = meta.get("doi"), work.get("doi")
    return not (a and b) or _norm_doi(a) == _norm_doi(b)


def _proxied_fetch(session, url: str) -> bytes | None:
    """The bookmarklet move: run a publisher URL through EZproxy, driving the
    login if it appears, then fetch the PDF with the session's cookies.
    Navigates an HTML variant where one is known (Wiley epdf) so goto never
    aborts on a direct PDF response."""
    nav = url.split("?")[0]
    if "/doi/pdfdirect/" in nav:
        nav = nav.replace("/doi/pdfdirect/", "/doi/epdf/")
    try:
        session.goto_and_settle(PROXY_PREFIX + nav, wait_s=6.0)
    except MfaRequired:
        raise  # an MFA prompt is not a route failure; the operator must act
    except Exception:
        pass  # direct-PDF navigations abort; the login may still have run
    # the page is SHARED across works: a navigation that never landed leaves
    # the previous work's URL, and fetching that files its PDF under this key.
    # EZproxy rewrites the HOST and leaves the path alone, so the whole PATH is
    # the identity, compared against the final PATH at a segment boundary.
    # Three weaker tests each let a wrong page through: a basename test took
    # the previous work's page because publishers name downloads generically
    # ("/a/article.pdf", "/download") (r2-M2), and testing the wanted path for
    # containment anywhere in the final URL took both a prefix collision, where
    # /download/123 accepted the stale /download/1234, and a landing whose path
    # never matched but whose QUERY carried the wanted path — an EZproxy login
    # URL always does (r3-M2). The proxy may APPEND segments to the path it was
    # given; it never splices digits onto one.
    # Trade accepted: a publisher redirect that REWRITES the path now misses
    # (recorded needs-manual) instead of fetching whatever the page holds.
    # Residual: nav drops the query, so two downloads separated only by a query
    # parameter still look alike; publisher redirects rewrite queries too often
    # to make them identity.
    want = _url_path(nav)
    final = session.page.url
    final_path = _url_path(final)
    # host case is insignificant (DNS), so the proxy-host check casefolds the
    # NETLOC alone — paths stay case-exact (r4-M1), and matching the host
    # against the whole URL would let a path segment impersonate it (r5)
    final_host = urllib.parse.urlparse(final).netloc.casefold()
    if not want or PROXY_HOST not in final_host \
            or not (final_path == want or final_path.startswith(want + "/")):
        try:
            session.page.goto("about:blank")  # no later caller inherits it
        except Exception:
            pass
        return None
    if "/doi/epdf/" in final:
        final = final.replace("/doi/epdf/", "/doi/pdfdirect/") + "?download=true"
    return session.fetch_pdf(final)


def _libkey_fetch(session, doi: str) -> bytes | None:
    page = session.goto_and_settle(LIBKEY_URL.format(doi=doi), wait_s=5.0)
    hrefs = []
    for _ in range(4):  # SPA renders late headless; eval can race a navigation
        try:
            hrefs = page.eval_on_selector_all("a", "els => els.map(e => e.href)")
        except Exception:
            hrefs = []
        if any("/full-text-file" in h or "pdfdirect" in h or h.endswith(".pdf")
               for h in hrefs):
            break
        time.sleep(3)
    target = next((h for h in hrefs if "/full-text-file" in h), None) \
        or next((h for h in hrefs if "pdfdirect" in h or h.endswith(".pdf")), None)
    if not target:
        return None
    if "/full-text-file" in target:
        # the hop must be CLICKED: the URL alone serves an SPA shell and the
        # access token is minted client-side (goto never leaves libkey.io)
        try:
            landed = session.follow_link('a[href*="full-text-file"]')
        except MfaRequired:
            raise
        except Exception:
            return None
        if landed.is_closed():
            return None
        final = landed.url
        if "/epdf/" in final:  # Wiley viewer -> raw PDF endpoint (spike-verified)
            final = final.replace("/epdf/", "/pdfdirect/") + "?download=true"
        return session.fetch_pdf(final) or _proxied_fetch(session, final)
    return session.fetch_pdf(target) or download_pdf(target) or _proxied_fetch(session, target)


def _heinonline_fetch(session, legal_cite: str) -> bytes | None:
    url = PROXY_PREFIX + "https://heinonline.org/HOL/OneBoxCitation?cit_string=" \
        + urllib.parse.quote(legal_cite)
    page = session.goto_and_settle(url, wait_s=5.0)
    try:  # OneBoxCitation resolves through several redirects before the reader
        page.wait_for_url("**/HOL/*", timeout=30000)
    except Exception:
        pass
    if "heinonline" not in page.url:
        return None
    handle = div = None
    for _ in range(4):  # evaluate races the final navigation
        try:
            handle = session.evaluate("() => window.handle || null")
            div = session.evaluate("() => window.div || null")
            break
        except Exception:
            time.sleep(2)
    if not (handle and div):
        return None
    base = page.url.split("/HOL/")[0]
    pdf_url = (f"{base}/HOL/PDFsearchable?handle={handle}&collection=journals"
               f"&section={div}&print=section&sectioncount=1&ext=.pdf&nocover=&display=0")
    return session.fetch_pdf(pdf_url)


# --- search-discovered publisher route (books) --------------------------------
# Best effort by design (the author, 2026-08-30): many books simply are not online,
# so this is a generic link scan with honest reasons, never per-publisher
# scraping. Exa live-pinned 2026-08-30: POST api.exa.ai/search with
# {"query", "numResults"} and an x-api-key header returns {"requestId",
# "resolvedSearchType", "results", "searchTime", "costDollars"}; each result is
# {"id", "title", "url", "publishedDate"} (~$0.007 a neural search).
EXA_SEARCH_URL = "https://api.exa.ai/search"
# Entitled platforms only; grows one publisher at a time (ponytail) because an
# off-list hit is a guess, and guesses cost a proxied navigation.
BOOK_HOSTS = ("academic.oup.com", "www.cambridge.org", "www.jstor.org")
# "pdf" is the catch-all covering OUP's chapter-pdf and plain .pdf hrefs;
# core-reader is CUP's full-text viewer.
BOOK_PDF_HINTS = ("pdf", "core-reader")
MAX_BOOK_PDFS = 30
BOOK_TITLE_TOKENS = 3  # longest title words weighed
BOOK_TITLE_HITS = 2    # how many of them the merged PDF must actually show
BOOK_HEAD_PAGES = 5    # a front-matter-only merge carries little text


def _exa_search(query: str, n: int = 10) -> list[str]:
    """Result URLs for a query, [] on a missing key or any failure."""
    key = get_user_env("EXA_API_KEY")
    if not key:
        return []
    body = json.dumps({"query": query, "numResults": n}).encode()
    try:
        req = urllib.request.Request(EXA_SEARCH_URL, data=body, headers=dict(
            _UA, **{"x-api-key": key, "Content-Type": "application/json"}))
        with urllib.request.urlopen(req, timeout=60) as r:
            j = json.load(r)
        return [x["url"] for x in (j.get("results") or []) if x.get("url")]
    except Exception:
        return []


def _pdf_links(hrefs) -> list[str]:
    """PDF-ish hrefs in document order (which is chapter order), deduped."""
    seen, out = set(), []
    for h in hrefs or []:
        if isinstance(h, str) and h not in seen \
                and any(hint in h.lower() for hint in BOOK_PDF_HINTS):
            seen.add(h)
            out.append(h)
    return out


def _chapter_links(hrefs) -> list[str]:
    """OUP-style chapter PAGES, in document order, deduped and capped.
    Live-probed 2026-08-30: an OUP book landing page carries no chapter-PDF
    href at all, only /book/<id>/chapter/<id> links; each chapter page then
    carries its own .../chapter-ag-pdf/... link (which BOOK_PDF_HINTS match)."""
    seen, out = set(), []
    for h in hrefs or []:
        if isinstance(h, str) and h not in seen and re.search(r"/chapter/\d+$", h):
            seen.add(h)
            out.append(h)
    return out[:MAX_BOOK_PDFS]


def _merge_pdfs(bodies: list[bytes]) -> bytes | None:
    """Concatenate chapter PDFs in link order. The book page-mapper infers a
    folio segment per chapter, so a concatenation maps as well as one file."""
    if len(bodies) == 1:
        return bodies[0]
    try:
        import fitz
        out = fitz.open()
        for b in bodies:
            with fitz.open(stream=b, filetype="pdf") as src:
                out.insert_pdf(src)
        data = out.tobytes()
        out.close()
        return data
    except Exception:
        return None


def _title_tokens(title: str, n: int = BOOK_TITLE_TOKENS) -> list[str]:
    """The n longest alphabetic tokens (4+ chars) of a title, casefolded and
    deduped; equal lengths keep document order."""
    seen, toks = set(), []
    for t in re.findall(r"[^\W\d_]{4,}", title or ""):
        t = t.casefold()
        if t not in seen:
            seen.add(t)
            toks.append(t)
    return sorted(toks, key=len, reverse=True)[:n]


def _book_identity(body: bytes, work: dict) -> bool:
    """Wrong-book guard: the case route's identity check, applied to a merged
    book PDF. The search route otherwise fetched whatever the first allowlisted
    result linked, and an unrelated monograph was acquired as the cited book
    (r2-M3). A title with no distinctive token fails closed — a hand fetch
    beats a silently wrong pincite.

    Tokens must match as WHOLE WORDS: as substrings, "Controllers and
    Fraudulence" cleared "Control Fraud Doctrine" on two shared prefixes and
    the wrong monograph was acquired anyway (r3-M3)."""
    toks = _title_tokens(work.get("title") or "")
    if not toks:
        return False
    head = _pdf_head_text(body, BOOK_HEAD_PAGES).casefold()
    return sum(_has_word(head, t) for t in toks) >= min(BOOK_TITLE_HITS, len(toks))


def _book_search_fetch(session, key: str, work: dict) -> tuple[bytes | None, str]:
    """Exa finds the book's page on an entitled platform, the EZproxy
    bookmarklet move opens it, and every PDF link there is fetched and merged;
    chapter pages listed there (OUP publishes no chapter PDF on the landing
    page) are each opened once for the PDF they carry.
    Returns (pdf bytes or None, reason) — the reason carries the proxied
    landing URL when a page was reached but yielded nothing, so the RA can
    pull it by hand."""
    if not get_user_env("EXA_API_KEY"):
        return None, "no EXA_API_KEY for book search"
    if session is None:
        return None, "no browser session for book search"
    author = re.split(r";| and ", work.get("authors") or "")[0].strip()
    query = " ".join(x for x in (work.get("title"), author, "book") if x)
    hits = [u for u in _exa_search(query) if any(h in u for h in BOOK_HOSTS)]
    if not hits:
        return None, "no entitled book page in search results"
    landing = hits[0]
    try:
        page = session.goto_and_settle(PROXY_PREFIX + landing, wait_s=5.0)
        final = page.url
        if PROXY_HOST not in final:  # EZproxy rewrites the host
            return None, f"book search: {landing} did not proxy (landed {final})"
        hrefs = page.eval_on_selector_all("a", "els => els.map(e => e.href)")
        for _ in range(2):  # CUP-style SPAs render the chapter list late
            if hrefs:
                break
            time.sleep(3)
            hrefs = page.eval_on_selector_all("a", "els => els.map(e => e.href)")
        pdfs, chapters = _pdf_links(hrefs), _chapter_links(hrefs)
        if not pdfs and not chapters:  # one hop into a contents/chapter listing
            nxt = next((h for h in hrefs or []
                        if isinstance(h, str)
                        and re.search(r"/(chapters?|contents|toc)\b", h, re.I)), None)
            if nxt:
                page = session.goto_and_settle(nxt, wait_s=5.0)
                hrefs = page.eval_on_selector_all("a", "els => els.map(e => e.href)")
                pdfs, chapters = _pdf_links(hrefs), _chapter_links(hrefs)
        bodies, fetched = [], set()
        for i, u in enumerate(pdfs[:MAX_BOOK_PDFS]):
            if i:
                time.sleep(4)  # AUP: serialize publisher downloads
            fetched.add(u)
            b = session.fetch_pdf(u)
            if b:
                bodies.append(b)
        for j, cu in enumerate(chapters):  # landing-page PDFs first, then chapters
            if pdfs or j:
                time.sleep(4)
            page = session.goto_and_settle(cu, wait_s=5.0)
            hit = next((h for h in _pdf_links(page.eval_on_selector_all(
                "a", "els => els.map(e => e.href)")) if h not in fetched), None)
            if not hit:
                continue
            fetched.add(hit)
            b = session.fetch_pdf(hit)
            if b:
                bodies.append(b)
    except MfaRequired:
        raise
    except Exception as e:
        return None, f"book search failed on {landing}: {type(e).__name__}"
    if not bodies:
        return None, f"book search: no PDF fetched from {final}"
    merged = _merge_pdfs(bodies)
    if merged is None:
        return None, f"book search: merging {len(bodies)} chapter PDFs failed"
    if not _book_identity(merged, work):
        return None, (f"book search: the PDF from {final} does not show the title "
                      f"'{work.get('title') or ''}'; fetch it by hand")
    return merged, ""


# --- generic case route (every jurisdiction) ---------------------------------
# the author, 2026-08-30: manuscripts cite cases from anywhere, so the case path
# is Exa discovery plus a plain fetch of whatever public copy turns up — never
# a per-site integration. Best effort by design: a miss ends `unacquired`,
# which the report shows the RA. Judgments are public documents, so this route
# uses neither the browser session nor the proxy.
CASE_CANDIDATES = 5
CASE_FIRECRAWL_TRIES = 2
CASE_IDENTITY_HEAD = 4000  # a caption sits at the top; the body may name any case
CASE_MIN_TEXT = 500        # shorter than this is an error or bot-wall page
_SCRIPT_STYLE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.I | re.S)


def _html_text(body: bytes | str) -> str:
    """Visible text from an HTML page, stdlib only.

    Tags become NEWLINES rather than spaces because the paragraph map reads
    markers at line starts, and a judgment's "[14]" is a <p> of its own.
    """
    s = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    s = _SCRIPT_STYLE.sub(" ", s)
    s = html.unescape(re.sub(r"<[^>]+>", "\n", s))
    return re.sub(r"\n\s*\n\s*", "\n\n", re.sub(r"[^\S\n]+", " ", s)).strip()


def _firecrawl_text(url: str) -> str:
    """`firecrawl scrape` as the bot-wall fallback; "" when the CLI is absent
    or the payload carries no text. Never raises: this is a courtesy retry."""
    exe = shutil.which("firecrawl")
    if not exe:
        return ""
    fd, tmp = tempfile.mkstemp(suffix=".json")  # never inside the repo
    os.close(fd)
    try:
        subprocess.run([exe, "scrape", url, "-o", tmp, "--json"],
                       capture_output=True, timeout=180, check=True)
        j = json.loads(Path(tmp).read_text(encoding="utf-8"))
    except Exception:
        return ""
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    payloads = [j] if isinstance(j, dict) else []
    if payloads and isinstance(j.get("data"), dict):
        payloads.insert(0, j["data"])
    for p in payloads:
        for field in ("markdown", "content", "text"):
            if isinstance(p.get(field), str) and p[field].strip():
                return p[field]
        if isinstance(p.get("html"), str) and p["html"].strip():
            return _html_text(p["html"])
    return ""


def _distinctive(part: str) -> str:
    """The longest alphabetic token of a party name, casefolded ("" if none)."""
    toks = re.findall(r"[^\W\d_]{3,}", part or "")
    return max(toks, key=len).casefold() if toks else ""


def _case_identity(text: str, title: str, cite: str,
                   all_digits: bool = True) -> bool:
    """Wrong-case guard: a search hit is only this judgment when a distinctive
    token from each party and the numbers of the citation both appear in the
    caption region.

    Both halves match on boundaries, not substrings (r3-M3): a party token must
    be a whole word, so "Fraud" is not answered by "Fraudulence", and a cite's
    number must be a whole number, so 22 is not answered by the 22 in 1225."""
    head, body = text[:CASE_IDENTITY_HEAD].casefold(), text.casefold()
    for part in re.split(r"\s+v\.?\s+", title or "", flags=re.I):
        tok = _distinctive(part)
        if tok and not _has_word(head, tok):
            return False
    digits = re.findall(r"\d+", cite or "")
    if not all_digits:
        # a reporter PDF carries its printed folios but not always the
        # volume in extractable text (live 2026-08-30: the Revlon A.2d PDF
        # has pages 173-185 and no "506" anywhere) — the start page is the
        # digit a right-case copy reliably shows, and the text handed in here
        # is already only the PDF's first pages, so the region is the head
        return not digits or _has_number(body, digits[-1])
    # the digits must sit in the CAPTION, not merely somewhere on the page: a
    # LATER judgment discussing this case names the cite in its body and
    # otherwise passed identity (r2-M4). Related litigation that reports the
    # cite in its own caption remains an accepted residual — the case route is
    # best effort by design and every case row is RA-verified.
    return all(_has_number(head, d) for d in digits)


_STAR_TOKEN = re.compile(r"\*\s?\d{1,4}(?!\d)")
_PARA_TOKEN = re.compile(r"^(?:\[\d{1,4}\]|\d{1,4}\.)\s", re.M)


def _pdf_head_text(body: bytes, n_pages: int = 3) -> str:
    """First pages' text of a candidate PDF, for the identity check (books read
    a few more: a merge that starts in front matter is text-sparse)."""
    try:
        import pymupdf
        with pymupdf.open(stream=body, filetype="pdf") as doc:
            return "".join(doc[i].get_text() for i in range(min(n_pages, len(doc))))
    except Exception:
        return ""


def _looks_mappable(text: str) -> bool:
    """Cheap pre-screen for a text extract can map: star-pagination tokens or
    line-start paragraph numbers. extract does the real verification."""
    return len(_STAR_TOKEN.findall(text)) >= 3 or len(_PARA_TOKEN.findall(text)) >= 10


def _case_search_fetch(key: str, work: dict) -> dict:
    """Search for a public copy of the judgment and cache the best candidate
    that is demonstrably the right case. Same return shape as _acquire_case."""
    title = (work.get("title") or "").strip()
    cite = (work.get("case_cite") or work.get("legal_cite")
            or work.get("citation_raw") or "").strip()
    if not (title or cite):
        return {"status": "unacquired", "pdf": None, "opinion": None,
                "reason": "case search: no title or citation to search"}
    query = " ".join(x for x in (f'"{title}"' if title else "", cite) if x)
    urls = _exa_search(query, CASE_CANDIDATES)[:CASE_CANDIDATES]
    if not urls:
        return {"status": "unacquired", "pdf": None, "opinion": None,
                "reason": ("no EXA_API_KEY for case search"
                           if not get_user_env("EXA_API_KEY")
                           else f"case search: no results for {query}")}
    firecrawl_left = CASE_FIRECRAWL_TRIES
    best = None      # (mappable, text_len, url, text) of the best identity match
    best_pdf = None  # first identity-passing PDF, held as a fallback only
    for i, url in enumerate(urls):
        if i:
            time.sleep(4)  # one public fetch at a time
        body = http_get(url)
        if body and body[:5] == b"%PDF-":
            # a typeset judgment, identity-checked like everything else (a
            # search-result PDF can be any document; a scanned one with no
            # text layer is skipped, never trusted blind). Held rather than
            # returned: a mappable TEXT candidate beats a PDF, whose text
            # layer can be scrambled beyond quote re-finding even when its
            # folio map verifies (live 2026-08-30: the Revlon A.2d PDF)
            if best_pdf is None and _case_identity(_pdf_head_text(body), title,
                                                   cite, all_digits=False):
                best_pdf = body
            continue
        text = _html_text(body) if body else ""
        if len(text) < CASE_MIN_TEXT and firecrawl_left:
            firecrawl_left -= 1
            text = _firecrawl_text(url) or text
        if len(text) < CASE_MIN_TEXT or not _case_identity(text, title, cite):
            continue
        # identity alone is not enough to stop on: the top result is often a
        # caption/summary stub (live 2026-08-30: Wikisource's Revlon page),
        # so keep scanning until a candidate looks mappable, falling back to
        # a PDF, then the longest identity-passing text
        mappable = _looks_mappable(text)
        if best is None or (mappable, len(text)) > best[:2]:
            best = (mappable, len(text), url, text)
        if mappable:
            break
    if best and (best[0] or best_pdf is None):
        url, text = best[2], best[3]
        out = cache_dir(key) / "opinion.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        _reset_cache_dir(out.parent, keep="opinion.json")
        out.write_text(json.dumps({"fmt": "text", "content": text,
                                   "case_cite": work.get("case_cite"),
                                   "source_url": url}), encoding="utf-8")
        return {"status": "case-web", "pdf": None, "opinion": str(out), "reason": None}
    if best_pdf is not None:
        return {"status": "case-web", "pdf": _save(key, best_pdf, work),
                "opinion": None, "reason": None}
    return {"status": "unacquired", "pdf": None, "opinion": None,
            "reason": f"case search: {len(urls)} candidates, none matched identity"}


def _acquire_case(key: str, work: dict) -> dict:
    """Cases need no browser session and no proxy throttle (public sources).
    Case law is jurisdictional, so there is no per-site fast path (the author,
    2026-08-30): every case goes to the generic search for a public copy of
    the judgment."""
    out = cache_dir(key) / "opinion.json"
    cite = work.get("case_cite")
    if out.exists():
        try:  # the cache is keyed by cite_key alone: check whose opinion it is
            cached_cite = json.loads(out.read_text(encoding="utf-8")).get("case_cite")
        except Exception:
            cached_cite = None
        if cached_cite is None or _norm(cached_cite) == _norm(cite):  # legacy: trusted
            return {"status": "cached", "pdf": None, "opinion": str(out), "reason": None}
    found = _case_search_fetch(key, work)
    if found["status"] == "unacquired" and not cite:
        found["reason"] = "no case_cite parsed; " + found["reason"]
    return found


def acquire_work(key: str, work: dict, cfg: dict, session) -> dict:
    wtype = (work.get("type") or "article").lower()
    if wtype == "case":
        return _acquire_case(key, work)
    cached = cache_dir(key) / "article.pdf"
    if cached.exists() and _cache_is_this_work(key, work):
        return {"status": "cached", "pdf": str(cached), "reason": None}
    folder = cfg.get("pdf_folder")
    if folder:
        cand = Path(folder) / f"{key}.pdf"
        if cand.exists():
            return {"status": "manual",
                    "pdf": _save(key, cand.read_bytes(), work), "reason": None}
    doi, reasons = work.get("doi"), []
    if doi:
        oa = resolve_oa(doi, CONTACT_EMAIL)
        if oa and ".ssrn.com" in (urllib.parse.urlparse(oa).netloc or "").casefold():
            # SSRN bot-blocks scripted sessions (the author 2026-08-30): those
            # PDFs come only through the operator's real Claude-in-Chrome
            # browser, dropped into pdf_folder; never fetched from here
            reasons.append("ssrn OA location: fetch via Claude-in-Chrome into pdf_folder")
        elif oa:
            # plain urllib first; then the browser context's request (real
            # TLS/UA); then the proxied bookmarklet route for bot-blockers
            body = download_pdf(oa) or (session.fetch_pdf(oa) if session else None) \
                or (_proxied_fetch(session, oa) if session else None)
            if body:
                return {"status": "oa", "pdf": _save(key, body, work), "reason": None}
            reasons.append(f"OA url not a PDF: {oa}")
        else:
            reasons.append("no OA location")
    else:
        reasons.append("no DOI")
    if wtype in ("book", "chapter"):
        # LibKey/HeinOnline resolve journal cites, never monographs; a search
        # for the book's own page on an entitled platform is the last real try.
        body, note = _book_search_fetch(session, key, work)
        if body:
            time.sleep(4)
            return {"status": "publisher", "pdf": _save(key, body, work), "reason": None}
        if note:
            reasons.append(note)
        return {"status": "unacquired", "pdf": None,
                "reason": "; ".join([f"book: drop {key}.pdf into pdf_folder"] + reasons)}
    if session is not None:
        if doi:
            body = _libkey_fetch(session, doi)
            if body:
                time.sleep(4)
                return {"status": "libkey", "pdf": _save(key, body, work), "reason": None}
            reasons.append("LibKey route failed")
            time.sleep(4)
        if work.get("legal_cite"):
            body = _heinonline_fetch(session, work["legal_cite"])
            if body:
                time.sleep(4)
                return {"status": "heinonline", "pdf": _save(key, body, work),
                        "reason": None}
            reasons.append("HeinOnline route failed")
            time.sleep(4)
    else:
        reasons.append("no browser session")
    return {"status": "unacquired", "pdf": None, "reason": "; ".join(reasons)}
