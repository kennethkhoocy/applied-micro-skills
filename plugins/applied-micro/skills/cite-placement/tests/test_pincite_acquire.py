import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pincite import acquire
from pincite.proxy_session import MfaRequired


def test_crossref_pages_parses_range(monkeypatch):
    monkeypatch.setattr(acquire, "http_json",
                        lambda url: {"message": {"page": "557-629"}})
    assert acquire.crossref_pages("10.1/x") == (557, 629)


def test_crossref_pages_single_and_missing(monkeypatch):
    monkeypatch.setattr(acquire, "http_json", lambda url: {"message": {"page": "557"}})
    assert acquire.crossref_pages("10.1/x") == (557, None)
    monkeypatch.setattr(acquire, "http_json", lambda url: None)
    assert acquire.crossref_pages("10.1/x") == (None, None)


def test_resolve_oa_prefers_unpaywall_pdf(monkeypatch):
    def fake(url):
        if "unpaywall" in url:
            return {"best_oa_location": {"url_for_pdf": "https://x/a.pdf"}}
        return {"open_access": {"oa_url": "https://y/b.pdf"}}
    monkeypatch.setattr(acquire, "http_json", fake)
    assert acquire.resolve_oa("10.1/x", "e@x") == "https://x/a.pdf"


def test_resolve_oa_falls_back_to_openalex(monkeypatch):
    def fake(url):
        if "unpaywall" in url:
            return {"best_oa_location": None}
        return {"open_access": {"oa_url": "https://y/b.pdf"}}
    monkeypatch.setattr(acquire, "http_json", fake)
    assert acquire.resolve_oa("10.1/x", "e@x") == "https://y/b.pdf"


def test_acquire_work_cache_hit_short_circuits(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / key)
    d = tmp_path / "k"; d.mkdir()
    (d / "article.pdf").write_bytes(b"%PDF-1.4 x")
    (d / "meta.json").write_text(json.dumps({"title": "Cached Work", "doi": None}),
                                 encoding="utf-8")
    r = acquire.acquire_work("k", {"doi": None, "legal_cite": None,
                                   "title": "Cached Work"},
                             {"pdf_folder": None}, None)
    assert r["status"] == "cached" and r["pdf"].endswith("article.pdf")


def test_acquire_work_manual_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    man = tmp_path / "manual"; man.mkdir()
    (man / "k.pdf").write_bytes(b"%PDF-1.4 x")
    r = acquire.acquire_work("k", {"doi": None, "legal_cite": None},
                             {"pdf_folder": str(man)}, None)
    assert r["status"] == "manual"
    assert (tmp_path / "cache" / "k" / "article.pdf").exists()


def test_acquire_work_oa(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: "https://x/a.pdf")
    monkeypatch.setattr(acquire, "download_pdf", lambda url: b"%PDF-1.4 oa")
    r = acquire.acquire_work("k", {"doi": "10.1/x", "legal_cite": None},
                             {"pdf_folder": None}, None)
    assert r["status"] == "oa"


def test_acquire_work_unacquired_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: None)
    r = acquire.acquire_work("k", {"doi": None, "legal_cite": None},
                             {"pdf_folder": None}, None)  # no session either
    assert r["status"] == "unacquired" and r["reason"]


# --- cache identity: the cache is global, cite_key is only project-unique ---

def _seed_cache(tmp_path, key, meta=None, body=b"%PDF-1.4 cached"):
    d = tmp_path / "cache" / key
    d.mkdir(parents=True)
    (d / "article.pdf").write_bytes(body)
    if meta is not None:
        (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return d


def _meta_of(tmp_path, key):
    return json.loads((tmp_path / "cache" / key / "meta.json").read_text(encoding="utf-8"))


def _oa_run(tmp_path, monkeypatch, work, key="k", body=b"%PDF-1.4 mine"):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: "https://x/a.pdf")
    monkeypatch.setattr(acquire, "download_pdf", lambda url: body)
    return acquire.acquire_work(key, work, {"pdf_folder": None}, None)


def test_save_records_the_work_identity(tmp_path, monkeypatch):
    r = _oa_run(tmp_path, monkeypatch,
                {"doi": "10.1/X", "title": "Rules Versus Standards"})
    assert r["status"] == "oa"
    assert _meta_of(tmp_path, "k") == {"title": "Rules Versus Standards", "doi": "10.1/X"}


def test_manual_drop_also_records_the_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    man = tmp_path / "manual"; man.mkdir()
    (man / "k.pdf").write_bytes(b"%PDF-1.4 x")
    acquire.acquire_work("k", {"doi": None, "title": "Rules Versus Standards"},
                         {"pdf_folder": str(man)}, None)
    assert _meta_of(tmp_path, "k") == {"title": "Rules Versus Standards", "doi": None}


def test_cache_hit_kept_when_the_meta_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _seed_cache(tmp_path, "k", {"title": "Rules Versus Standards!",
                                "doi": "https://doi.org/10.1/X"})
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: _fail("cache is valid"))
    r = acquire.acquire_work("k", {"doi": "10.1/x", "title": "Rules versus standards"},
                             {"pdf_folder": None}, None)
    # case, punctuation and the resolver prefix all normalize away
    assert r["status"] == "cached"


def test_cache_hit_ignored_when_another_project_minted_the_key(tmp_path, monkeypatch):
    _seed_cache(tmp_path, "smith2020", {"title": "A Wholly Different Paper",
                                        "doi": "10.9/other"}, b"%PDF-1.4 theirs")
    r = _oa_run(tmp_path, monkeypatch,
                {"doi": "10.1/mine", "title": "Rules Versus Standards"}, key="smith2020")
    assert r["status"] == "oa"
    assert Path(r["pdf"]).read_bytes() == b"%PDF-1.4 mine"  # the stale PDF is replaced
    assert _meta_of(tmp_path, "smith2020")["doi"] == "10.1/mine"


def test_cache_hit_ignored_on_a_doi_mismatch(tmp_path, monkeypatch):
    # same title, different DOI: a different edition is still the wrong PDF
    _seed_cache(tmp_path, "k", {"title": "Rules Versus Standards", "doi": "10.9/other"})
    r = _oa_run(tmp_path, monkeypatch,
                {"doi": "10.1/mine", "title": "Rules Versus Standards"})
    assert r["status"] == "oa"


def test_cache_dois_compared_only_when_both_sides_carry_one(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _seed_cache(tmp_path, "k", {"title": "Rules Versus Standards", "doi": "10.9/other"})
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: _fail("title matched"))
    r = acquire.acquire_work("k", {"doi": None, "title": "Rules Versus Standards"},
                             {"pdf_folder": None}, None)
    assert r["status"] == "cached"


def test_a_pdf_without_its_meta_is_a_torn_dir_not_a_legacy_one(tmp_path, monkeypatch):
    # every acquisition writes meta.json beside the artifact, so a PDF standing
    # alone means a reset a file lock stopped part-way (r4-m1). Grandfathering
    # it handed the next project a PDF whose identity nothing could check.
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _seed_cache(tmp_path, "k")
    assert acquire._cache_is_this_work("k", {"title": "Any Title At All"}) is False
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: None)
    r = acquire.acquire_work("k", {"doi": "10.1/x", "title": "Any Title At All",
                                   "legal_cite": None},
                             {"pdf_folder": None}, None)  # no session either
    assert r["status"] == "unacquired"   # loud, not another project's bytes


def test_an_empty_cache_dir_has_no_artifact_to_be_wrong_about(tmp_path, monkeypatch):
    # the "merely gone" grandfather stays: with neither file there is nothing
    # to misidentify, and the acquisition row's own status remains the record
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    (tmp_path / "cache" / "k").mkdir(parents=True)
    assert acquire._cache_is_this_work("k", {"title": "Any Title At All"}) is True
    assert acquire._cache_is_this_work("never-seen", {"title": "x"}) is True


def test_unreadable_meta_is_grandfathered(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    d = _seed_cache(tmp_path, "k", {"title": "x"})
    (d / "meta.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: _fail("no thrashing"))
    r = acquire.acquire_work("k", {"doi": None, "title": "Rules Versus Standards"},
                             {"pdf_folder": None}, None)
    assert r["status"] == "cached"


# --- a new artifact invalidates what was derived from the old one ---
# extract SKIPS rebuilding an existing pages.json (resume-safe), so a cache dir
# that kept work A's map beside work B's PDF pincited B with A's folios.


def _seed_map(tmp_path, key, printed_page=10):
    d = tmp_path / "cache" / key
    d.mkdir(parents=True, exist_ok=True)
    (d / "pages.json").write_text(json.dumps(
        {"verified": True, "reason": "work A's map", "no_text_pages": [],
         "pages": [{"pdf_page": 0, "printed_page": printed_page, "text": "A only"}]}),
        encoding="utf-8")
    return d


def test_save_deletes_the_page_map_derived_from_the_replaced_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    d = _seed_cache(tmp_path, "k", {"title": "Old Work A", "doi": "10.1/a"})
    _seed_map(tmp_path, "k")
    acquire._save("k", b"%PDF-1.4 new-B", {"title": "New Work B", "doi": "10.1/b"})
    assert not (d / "pages.json").exists()
    assert (d / "article.pdf").read_bytes() == b"%PDF-1.4 new-B"
    assert _meta_of(tmp_path, "k")["title"] == "New Work B"


def test_save_removes_a_stale_opinion_so_extract_routes_on_the_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    d = tmp_path / "cache" / "k"
    d.mkdir(parents=True)
    (d / "opinion.json").write_text('{"fmt": "text", "content": "old case"}',
                                    encoding="utf-8")
    _seed_map(tmp_path, "k")
    acquire._save("k", b"%PDF-1.4 new", {"title": "New Work B"})
    assert sorted(p.name for p in d.iterdir()) == ["article.pdf", "meta.json"]


def test_the_oa_route_drops_another_projects_page_map(tmp_path, monkeypatch):
    # the whole shape: one cite_key, two projects, and the map goes with the PDF
    _seed_cache(tmp_path, "smith2020", {"title": "A Wholly Different Paper",
                                        "doi": "10.9/other"}, b"%PDF-1.4 theirs")
    _seed_map(tmp_path, "smith2020")
    r = _oa_run(tmp_path, monkeypatch,
                {"doi": "10.1/mine", "title": "Rules Versus Standards"}, key="smith2020")
    assert r["status"] == "oa"
    assert not (Path(r["pdf"]).parent / "pages.json").exists()


def test_the_manual_drop_drops_a_stale_page_map_too(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _seed_cache(tmp_path, "k", {"title": "Old Work A", "doi": "10.1/a"})
    d = _seed_map(tmp_path, "k")
    man = tmp_path / "manual"
    man.mkdir()
    (man / "k.pdf").write_bytes(b"%PDF-1.4 dropped")
    r = acquire.acquire_work("k", {"doi": None, "title": "New Work B"},
                             {"pdf_folder": str(man)}, None)
    assert r["status"] == "manual" and not (d / "pages.json").exists()


# a deletion that FAILS (Windows sharing violation: a viewer still has the file
# open) used to be swallowed, leaving the stale map beside the new artifact and
# resurrecting the very hazard the reset exists to remove


def _lock_file(monkeypatch, name):
    """Make one cache file undeletable, the way an open handle does."""
    real = Path.unlink

    def guarded(self, missing_ok=False):
        if self.name == name:
            raise PermissionError(32, "The process cannot access the file")
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", guarded)


def test_save_refuses_to_leave_a_page_map_it_could_not_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _seed_cache(tmp_path, "k", {"title": "Old Work A", "doi": "10.1/a"})
    d = _seed_map(tmp_path, "k")
    _lock_file(monkeypatch, "pages.json")
    with pytest.raises(RuntimeError) as e:
        acquire._save("k", b"%PDF-1.4 new-B", {"title": "New Work B"})
    assert "pages.json" in str(e.value)
    # the raise lands BEFORE the write, so the dir stays consistent rather
    # than half-updated: work A's PDF still sits with work A's map
    assert (d / "article.pdf").read_bytes() == b"%PDF-1.4 cached"


def test_a_locked_page_map_stops_the_oa_route_loudly(tmp_path, monkeypatch):
    _seed_cache(tmp_path, "smith2020", {"title": "A Wholly Different Paper",
                                        "doi": "10.9/other"}, b"%PDF-1.4 theirs")
    d = _seed_map(tmp_path, "smith2020")
    _lock_file(monkeypatch, "pages.json")
    with pytest.raises(RuntimeError):
        _oa_run(tmp_path, monkeypatch,
                {"doi": "10.1/mine", "title": "Rules Versus Standards"},
                key="smith2020")
    # the silent alternative was work A's folios applied to work B's PDF
    assert json.loads((d / "pages.json").read_text(encoding="utf-8"))["reason"] \
        == "work A's map"
    assert (d / "article.pdf").read_bytes() == b"%PDF-1.4 theirs"


def test_a_locked_pdf_stops_the_opinion_write_loudly(tmp_path, monkeypatch):
    # extract routes on which artifact is present, so a surviving PDF beside a
    # new opinion.json would keep sending the work down the old route
    d = tmp_path / "cache" / "salomon1897"
    d.mkdir(parents=True)
    (d / "article.pdf").write_bytes(b"%PDF-1.4 another project's")
    _lock_file(monkeypatch, "article.pdf")
    with pytest.raises(RuntimeError) as e:
        _case_run(tmp_path, monkeypatch, [HIT], {HIT: _judgment_html()})
    assert "article.pdf" in str(e.value)
    assert not (d / "opinion.json").exists()


def test_the_reset_names_every_file_it_could_not_delete(tmp_path, monkeypatch):
    d = tmp_path / "k"
    d.mkdir()
    for name in ("pages.json", "article.pdf", "meta.json"):
        (d / name).write_bytes(b"x")
    def locked(self, missing_ok=False):
        raise OSError("locked")

    monkeypatch.setattr(Path, "unlink", locked)
    with pytest.raises(RuntimeError) as e:
        acquire._reset_cache_dir(d, keep="opinion.json")
    msg = str(e.value)
    assert all(n in msg for n in ("pages.json", "article.pdf", "meta.json"))


# the reset deletes in stages — artifact, then identity, then derived map — so
# a lock that stops the artifact can never have already stripped it of the
# meta.json that says whose it is (r4-m1)


def test_a_locked_artifact_keeps_the_metadata_that_identifies_it(tmp_path,
                                                                 monkeypatch):
    d = tmp_path / "k"
    d.mkdir()
    (d / "article.pdf").write_bytes(b"%PDF-1.4 project B")
    (d / "meta.json").write_text(json.dumps({"title": "Project B", "doi": "10.1/b"}),
                                 encoding="utf-8")
    (d / "pages.json").write_text('{"verified": true}', encoding="utf-8")
    _lock_file(monkeypatch, "article.pdf")
    with pytest.raises(RuntimeError) as e:
        acquire._reset_cache_dir(d, keep="opinion.json")
    assert "article.pdf" in str(e.value)
    # the whole dir is left as it was: an identity-less PDF is the one state
    # that cannot be checked later, so no later stage runs
    assert (d / "article.pdf").read_bytes() == b"%PDF-1.4 project B"
    assert json.loads((d / "meta.json").read_text(encoding="utf-8"))["doi"] == "10.1/b"
    assert (d / "pages.json").exists()


def test_a_locked_opinion_stops_before_the_map_derived_from_it(tmp_path, monkeypatch):
    d = tmp_path / "k"
    d.mkdir()
    (d / "opinion.json").write_text('{"case_cite": "410 U.S. 113"}', encoding="utf-8")
    (d / "pages.json").write_text('{"verified": true}', encoding="utf-8")
    _lock_file(monkeypatch, "opinion.json")
    with pytest.raises(RuntimeError) as e:
        acquire._reset_cache_dir(d, keep="article.pdf")
    assert "opinion.json" in str(e.value)
    assert (d / "pages.json").exists()  # nothing half-done to reason about


def test_a_deletable_artifact_still_takes_its_meta_and_map_with_it(tmp_path):
    # the stages only STOP on a survivor; an unlocked reset clears everything
    d = tmp_path / "k"
    d.mkdir()
    for name in ("article.pdf", "meta.json", "pages.json"):
        (d / name).write_bytes(b"x")
    acquire._reset_cache_dir(d, keep="opinion.json")
    assert list(d.iterdir()) == []


def test_a_pdf_that_survived_a_locked_reset_is_not_grandfathered(tmp_path, monkeypatch):
    # the r4 shape end to end: the case route's reset fails on a locked PDF,
    # and the next project asking for this cite_key must NOT resume onto it
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    d = _seed_cache(tmp_path, "shared", {"title": "Project B Article", "doi": "10.1/b"},
                    b"%PDF-1.4 project B")
    _lock_file(monkeypatch, "article.pdf")
    with pytest.raises(RuntimeError):
        acquire._reset_cache_dir(d, keep="opinion.json")
    assert acquire._cache_is_this_work("shared", {"title": "Project C Article",
                                                  "doi": "10.1/c"}) is False


# --- cascade order and proxied routes (no network: the session is a stub) ---

class FakeSession:
    """Stands in for ProxySession; records which routes the cascade tried."""

    instances = []

    def __init__(self):
        self.started = self.closed = False
        self.headed = None
        FakeSession.instances.append(self)

    def start(self, headed: bool = False):
        self.started, self.headed = True, headed
        return self

    def close(self):
        self.closed = True


def test_acquire_work_libkey_before_heinonline(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: None)
    monkeypatch.setattr(acquire, "time", type("T", (), {"sleep": staticmethod(lambda s: None)}))
    tried = []
    monkeypatch.setattr(acquire, "_libkey_fetch",
                        lambda session, doi: tried.append("libkey") or b"%PDF-1.4 lk")
    monkeypatch.setattr(acquire, "_heinonline_fetch",
                        lambda session, cite: tried.append("hein") or b"%PDF-1.4 h")
    r = acquire.acquire_work("k", {"doi": "10.1/x", "legal_cite": "42 Duke L.J. 557"},
                             {"pdf_folder": None}, FakeSession())
    assert r["status"] == "libkey" and tried == ["libkey"]
    assert Path(r["pdf"]).read_bytes() == b"%PDF-1.4 lk"


def test_acquire_work_falls_through_to_heinonline(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: None)
    monkeypatch.setattr(acquire, "time", type("T", (), {"sleep": staticmethod(lambda s: None)}))
    monkeypatch.setattr(acquire, "_libkey_fetch", lambda session, doi: None)
    monkeypatch.setattr(acquire, "_heinonline_fetch", lambda session, cite: b"%PDF-1.4 h")
    r = acquire.acquire_work("k", {"doi": "10.1/x", "legal_cite": "42 Duke L.J. 557"},
                             {"pdf_folder": None}, FakeSession())
    assert r["status"] == "heinonline"


def _fail(msg):
    raise AssertionError(msg)


def test_acquire_work_no_doi_still_tries_heinonline(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    monkeypatch.setattr(acquire, "time", type("T", (), {"sleep": staticmethod(lambda s: None)}))
    monkeypatch.setattr(acquire, "_libkey_fetch",
                        lambda session, doi: _fail("libkey must not run without a DOI"))
    monkeypatch.setattr(acquire, "_heinonline_fetch", lambda session, cite: b"%PDF-1.4 h")
    r = acquire.acquire_work("k", {"doi": None, "legal_cite": "63 Tex. L. Rev. 1"},
                             {"pdf_folder": None}, FakeSession())
    assert r["status"] == "heinonline"


def test_constants_pinned():
    assert acquire.LIBKEY_URL == "https://libkey.io/libraries/0/{doi}"
    assert acquire.PROXY_PREFIX == "https://ezproxy.example.edu/login?url="


class _FakeResponse:
    """urlopen stand-in for the JSON-API tests (Exa)."""

    def __init__(self, payload):
        self._payload = payload

    def read(self, *a):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# --- _proxied_fetch: one page is shared by every work in the run ---

class FakeNavSession:
    """ProxySession stand-in whose single page can be left on a PREVIOUS
    work's URL — what a navigation that timed out really leaves behind."""

    def __init__(self, final_url, body=b"%PDF-1.4 x", raise_on_goto=None):
        self.final_url, self.body = final_url, body
        self.raise_on_goto = raise_on_goto
        self.visited, self.fetched = [], []
        self.page = self

    @property
    def url(self):
        return self.final_url

    def goto_and_settle(self, url, wait_s=4.0):
        self.visited.append(url)
        if self.raise_on_goto:
            raise self.raise_on_goto
        return self

    def goto(self, url, *a, **kw):  # page.goto: the about:blank reset
        self.final_url = url

    def fetch_pdf(self, url):
        self.fetched.append(url)
        return self.body


WILEY = "https://onlinelibrary-wiley-com.ezproxy.example.edu/doi/epdf/10.1111/jofi.12505"
DOI_URL = "https://doi.org/10.1086/261878"
DOI_LANDED = "https://doi-org.ezproxy.example.edu/10.1086/261878"


def test_proxied_fetch_returns_the_pdf_when_the_page_reached_the_target():
    s = FakeNavSession(DOI_LANDED)
    assert acquire._proxied_fetch(s, DOI_URL) == b"%PDF-1.4 x"
    assert s.visited == [acquire.PROXY_PREFIX + DOI_URL]
    assert s.fetched == [DOI_LANDED]


def test_proxied_fetch_rewrites_the_wiley_viewer_url():
    s = FakeNavSession(WILEY)
    acquire._proxied_fetch(
        s, "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1111/jofi.12505")
    assert s.visited[0].endswith("/doi/epdf/10.1111/jofi.12505")  # goto never aborts
    assert s.fetched == [WILEY.replace("/doi/epdf/", "/doi/pdfdirect/") + "?download=true"]


def test_proxied_fetch_tolerates_the_direct_pdf_abort():
    # a raising goto is normal (Chromium aborts on a direct PDF response);
    # only the landed URL decides whether the fetch may run
    s = FakeNavSession(DOI_LANDED, raise_on_goto=RuntimeError("net::ERR_ABORTED"))
    assert acquire._proxied_fetch(s, DOI_URL) == b"%PDF-1.4 x"


def test_proxied_fetch_refuses_a_stale_page_url():
    # work A left the page on its own PDF; work B's navigation timed out
    s = FakeNavSession(WILEY, raise_on_goto=RuntimeError("Timeout 60000ms exceeded"))
    assert acquire._proxied_fetch(s, DOI_URL) is None
    assert s.fetched == []              # never work A's bytes under work B's key
    assert s.page.url == "about:blank"  # nor left for the next caller to inherit


def test_proxied_fetch_refuses_an_unproxied_landing():
    s = FakeNavSession("https://www.jstor.org/stable/pdf/261878.pdf")
    assert acquire._proxied_fetch(s, DOI_URL) is None
    assert s.fetched == [] and s.page.url == "about:blank"


def test_proxied_fetch_matches_the_target_unquoted():
    # %2F is a path separator once decoded; the comparison sees the same path
    s = FakeNavSession("https://doi-org.ezproxy.example.edu/10.1093/jleo/ewi001")
    assert acquire._proxied_fetch(s, "https://doi.org/10.1093%2Fjleo%2Fewi001") \
        == b"%PDF-1.4 x"


# paths are case-SENSITIVE on most origins, so the comparison is too: casefolding
# collapsed distinct files and fetched the wrong one under this key (r4-F1)


def test_proxied_fetch_refuses_a_landing_that_differs_only_in_case():
    s = FakeNavSession("https://publisher-example.ezproxy.example.edu/download/report.pdf")
    assert acquire._proxied_fetch(s, "https://publisher.example/download/Report.pdf") \
        is None
    assert s.fetched == [] and s.page.url == "about:blank"


def test_proxied_fetch_refuses_the_other_direction_of_the_same_case_clash():
    # the wanted path lowercase, the landing capitalized: still two files
    s = FakeNavSession("https://publisher-example.ezproxy.example.edu/download/Report.pdf")
    assert acquire._proxied_fetch(s, "https://publisher.example/download/report.pdf") \
        is None
    assert s.fetched == []


def test_proxied_fetch_refuses_a_unicode_casefold_collision():
    # casefold() maps "ß" to "ss", so /Straße.pdf answered a landing on
    # /strasse.pdf — a different file on any case-sensitive origin
    s = FakeNavSession("https://publisher-example.ezproxy.example.edu/download/strasse.pdf")
    assert acquire._proxied_fetch(
        s, "https://publisher.example/download/Stra%C3%9Fe.pdf") is None
    assert s.fetched == []


def test_proxied_fetch_still_accepts_the_path_matched_exactly():
    # the accepted trade is a loud miss on a case rewrite, never a stricter
    # test than the path itself: an exact path still fetches
    s = FakeNavSession("https://publisher-example.ezproxy.example.edu/download/Report.pdf")
    assert acquire._proxied_fetch(s, "https://publisher.example/download/Report.pdf") \
        == b"%PDF-1.4 x"


# --- login stalls: MFA vs an unproxyable host (live 2026-08-30) -----------

class _StuckPage:
    """A page pinned to one URL with no visible controls."""
    def __init__(self, url):
        self.url = url

    def get_by_role(self, *a, **k):
        class _Never:
            def is_visible(self, timeout=None):
                return False
        return _Never()


def _stalled_session(url, monkeypatch):
    import pincite.proxy_session as ps
    monkeypatch.setattr(ps, "get_user_env", lambda name: "x")
    s = ps.ProxySession()
    s.page = _StuckPage(url)
    return ps, s


def test_a_stall_on_the_proxy_login_page_is_not_mfa(monkeypatch):
    # EZproxy refuses hosts outside its database by never redirecting; that
    # stall used to raise MfaRequired and kill the whole acquisition run
    ps, s = _stalled_session(
        "https://ezproxy.example.edu/login?url=http://infoscience.epfl.ch/record/1", monkeypatch)
    with pytest.raises(ps.ProxyStall):
        s._drive_login(timeout_s=0)


def test_a_stall_on_the_microsoft_page_is_mfa(monkeypatch):
    ps, s = _stalled_session(
        "https://login.microsoftonline.com/common/oauth2/authorize?x=1", monkeypatch)
    with pytest.raises(ps.MfaRequired):
        s._drive_login(timeout_s=0)


def test_proxied_fetch_tolerates_an_uppercase_proxy_host():
    # host case is insignificant (DNS): only the PATH is case-exact (r5).
    # An uppercase landing host with the exact path must still fetch.
    s = FakeNavSession("https://PUBLISHER-EXAMPLE.EZPROXY.EXAMPLE.EDU/download/Report.pdf")
    assert acquire._proxied_fetch(s, "https://publisher.example/download/Report.pdf") \
        == b"%PDF-1.4 x"


def test_proxied_fetch_host_check_reads_the_netloc_not_the_path():
    # the proxy suffix appearing only inside the PATH is not a proxied host
    s = FakeNavSession("https://evil.example/ezproxy.example.edu/download/Report.pdf")
    assert acquire._proxied_fetch(s, "https://publisher.example/download/Report.pdf") \
        is None
    assert s.fetched == []


# the guard compares the WHOLE path, not the last segment: publishers name
# their downloads generically, so a basename test let a timed-out navigation
# fetch the previous work's page and file its bytes under this key

STALE_SAME_BASENAME = "https://old-publisher-com.ezproxy.example.edu/a/article.pdf"
TARGET_PDF = "https://new-publisher.example/b/article.pdf"


def test_proxied_fetch_refuses_a_stale_page_sharing_only_the_basename():
    s = FakeNavSession(STALE_SAME_BASENAME,
                       raise_on_goto=RuntimeError("Timeout 60000ms exceeded"))
    assert acquire._proxied_fetch(s, TARGET_PDF) is None
    assert s.fetched == [] and s.page.url == "about:blank"


def test_proxied_fetch_accepts_the_landing_that_kept_the_whole_path():
    # EZproxy rewrites the HOST and leaves the path alone
    s = FakeNavSession("https://new-publisher-example.ezproxy.example.edu/b/article.pdf")
    assert acquire._proxied_fetch(s, TARGET_PDF) == b"%PDF-1.4 x"


def test_proxied_fetch_ignores_a_trailing_slash_on_the_target():
    s = FakeNavSession("https://academic-oup-com.ezproxy.example.edu/book/3465")
    assert acquire._proxied_fetch(s, "https://academic.oup.com/book/3465/") \
        == b"%PDF-1.4 x"


def test_proxied_fetch_refuses_a_target_with_no_path_to_match():
    # nothing in a bare host identifies the work; needs-manual beats a guess
    s = FakeNavSession("https://publisher-com.ezproxy.example.edu/whatever")
    assert acquire._proxied_fetch(s, "https://publisher.com") is None
    assert s.fetched == []


# the comparison is PATH against PATH at a SEGMENT boundary: testing the wanted
# path for containment anywhere in the final URL accepted a prefix collision
# and a match that lived only in the query (r3-M2)

DOWNLOAD_123 = "https://publisher.example/download/123"
STALE_PREFIX = "https://publisher-example.ezproxy.example.edu/download/1234"


def test_proxied_fetch_refuses_a_stale_page_whose_path_only_shares_a_prefix():
    # /download/123 must not be satisfied by the previous work's /download/1234
    s = FakeNavSession(STALE_PREFIX,
                       raise_on_goto=RuntimeError("Timeout 60000ms exceeded"))
    assert acquire._proxied_fetch(s, DOWNLOAD_123) is None
    assert s.fetched == [] and s.page.url == "about:blank"


def test_proxied_fetch_accepts_a_landing_that_appended_a_segment():
    # the proxy may append to the path it was given; it never splices digits
    s = FakeNavSession("https://publisher-example.ezproxy.example.edu"
                       "/download/123/full.pdf")
    assert acquire._proxied_fetch(s, DOWNLOAD_123) == b"%PDF-1.4 x"


def test_proxied_fetch_refuses_a_landing_that_matches_only_in_its_query():
    # the EZproxy login page carries the wanted URL in ?url= and has landed
    # nowhere; the path is what identifies the work
    s = FakeNavSession("https://ezproxy.example.edu/login?url="
                       + urllib.parse.quote(DOWNLOAD_123, safe=""))
    assert acquire._proxied_fetch(s, DOWNLOAD_123) is None
    assert s.fetched == [] and s.page.url == "about:blank"


def test_proxied_fetch_refuses_a_query_only_match_on_the_same_host():
    s = FakeNavSession("https://publisher-example.ezproxy.example.edu"
                       "/search?ref=/download/123")
    assert acquire._proxied_fetch(s, DOWNLOAD_123) is None
    assert s.fetched == []


# --- MfaRequired is an operator stop, never an ordinary route failure ---

class FakeLibKeySession:
    """LibKey stand-in: the SPA offers a full-text-file hop that must be clicked."""

    def __init__(self, on_follow):
        self.on_follow = on_follow
        self.page = self

    def goto_and_settle(self, url, wait_s=4.0):
        return self

    def eval_on_selector_all(self, selector, js):
        return ["https://libkey.io/libraries/0/10.1/x/full-text-file"]

    def follow_link(self, selector, timeout_s=45.0):
        raise self.on_follow


def test_mfa_propagates_out_of_the_proxied_route():
    s = FakeNavSession(WILEY, raise_on_goto=MfaRequired("rerun acquire with --headed"))
    with pytest.raises(MfaRequired):
        acquire._proxied_fetch(s, DOI_URL)


def test_mfa_propagates_out_of_the_libkey_hop():
    with pytest.raises(MfaRequired):
        acquire._libkey_fetch(FakeLibKeySession(MfaRequired("--headed")), "10.1/x")


def test_libkey_hop_failure_is_still_an_ordinary_route_failure():
    s = FakeLibKeySession(RuntimeError("popup closed"))
    assert acquire._libkey_fetch(s, "10.1/x") is None


def test_mfa_propagates_out_of_the_book_search_route(tmp_path, monkeypatch):
    class MfaSession(FakeBookSession):
        def goto_and_settle(self, url, wait_s=4.0):
            raise MfaRequired("rerun acquire with --headed")

    with pytest.raises(MfaRequired):
        _book_run(tmp_path, monkeypatch, MfaSession())


def test_mfa_propagates_out_of_acquire_work(tmp_path, monkeypatch):
    # the stage loop checkpoints each work, so stopping here keeps the successes
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    _no_sleep(monkeypatch)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: None)

    def mfa(session, doi):
        raise MfaRequired("login did not complete — rerun acquire with --headed")

    monkeypatch.setattr(acquire, "_libkey_fetch", mfa)
    with pytest.raises(MfaRequired):
        acquire.acquire_work("k", {"doi": "10.1/x", "legal_cite": "42 Duke L.J. 557"},
                             {"pdf_folder": None}, FakeSession())


# --- type routing: case ---

class ExplodingSession:
    """Any attribute touch fails: cases must never reach the browser."""

    def __getattr__(self, name):
        raise AssertionError(f"case route touched the session ({name})")


def _no_sleep(monkeypatch):
    monkeypatch.setattr(acquire, "time",
                        type("T", (), {"sleep": staticmethod(lambda s: None)}))


def _no_case_search(monkeypatch):
    """Silence the generic search leg (the real one would hit Exa live)."""
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: [])


def _exa_key(monkeypatch):
    monkeypatch.setattr(acquire, "get_user_env",
                        lambda n: "exa-key" if n == "EXA_API_KEY" else None)


def test_case_cached_opinion_short_circuits(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / key)
    d = tmp_path / "roe1973"; d.mkdir()
    (d / "opinion.json").write_text('{"fmt": "xml_harvard"}', encoding="utf-8")
    monkeypatch.setattr(acquire, "_case_search_fetch",
                        lambda key, work: _fail("cached opinion must not be refetched"))
    r = acquire.acquire_work("roe1973", {"type": "case", "case_cite": "410 U.S. 113"},
                             {"pdf_folder": None}, ExplodingSession())
    assert r["status"] == "cached" and r["pdf"] is None and r["reason"] is None
    assert r["opinion"].endswith("opinion.json")


def test_case_cached_opinion_refetched_when_the_cite_differs(tmp_path, monkeypatch):
    # a US reporter cite has no fast path either: the refetch is the search
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / key)
    _no_sleep(monkeypatch)
    _exa_key(monkeypatch)
    d = tmp_path / "roe1973"; d.mkdir()
    (d / "opinion.json").write_text(json.dumps(
        {"fmt": "plain", "content": "another project's case", "case_cite": "1 U.S. 1"}),
        encoding="utf-8")
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: [HIT])
    monkeypatch.setattr(acquire, "http_get",
                        lambda u: _judgment_html(caption="Roe v. Wade",
                                                 cite="410 U.S. 113"))
    monkeypatch.setattr(acquire.shutil, "which", lambda name: None)
    r = acquire.acquire_work("roe1973", {"type": "case", "title": "Roe v. Wade",
                                         "case_cite": "410 U.S. 113"},
                             {"pdf_folder": None}, ExplodingSession())
    assert r["status"] == "case-web"
    body = json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))
    assert body["case_cite"] == "410 U.S. 113"
    assert "[1] The House" in body["content"]  # the stale content is gone


def test_case_cached_opinion_kept_when_the_cite_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / key)
    d = tmp_path / "roe1973"; d.mkdir()
    (d / "opinion.json").write_text(json.dumps(
        {"fmt": "plain", "content": "Roe", "case_cite": "410 U. S. 113"}), encoding="utf-8")
    monkeypatch.setattr(acquire, "_case_search_fetch",
                        lambda key, work: _fail("the cached opinion is this case"))
    r = acquire.acquire_work("roe1973", {"type": "case", "case_cite": "410 U.S. 113"},
                             {"pdf_folder": None}, ExplodingSession())
    assert r["status"] == "cached"  # reporter spacing normalizes away


def test_case_without_case_cite_unacquired(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: _fail("nothing to search"))
    r = acquire.acquire_work("mystery", {"type": "case", "doi": None},
                             {"pdf_folder": None}, None)
    assert r["status"] == "unacquired"
    assert r["reason"] == \
        "no case_cite parsed; case search: no title or citation to search"
    assert r["pdf"] is None and r["opinion"] is None


def test_case_search_miss_without_a_cite_keeps_both_halves_of_the_reason(
        tmp_path, monkeypatch):
    # the title alone is searchable, so the search still runs; the unparsed
    # cite is the actionable half and comes first
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    _no_sleep(monkeypatch)
    _no_case_search(monkeypatch)
    _exa_key(monkeypatch)
    r = acquire.acquire_work("roe1973", {"type": "case", "title": "Roe v. Wade"},
                             {"pdf_folder": None}, None)
    assert r["status"] == "unacquired"
    assert r["reason"] == \
        'no case_cite parsed; case search: no results for "Roe v. Wade"'


def test_case_never_runs_the_article_cascade(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    _no_sleep(monkeypatch)
    _exa_key(monkeypatch)
    monkeypatch.setattr(acquire, "resolve_oa",
                        lambda doi, email: _fail("no OA lookup for a case"))
    monkeypatch.setattr(acquire, "_libkey_fetch", lambda s, d: _fail("no LibKey for a case"))
    monkeypatch.setattr(acquire, "_heinonline_fetch", lambda s, c: _fail("no Hein for a case"))
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: [HIT])
    monkeypatch.setattr(acquire, "http_get",
                        lambda u: _judgment_html(caption="Roe v. Wade",
                                                 cite="410 U.S. 113"))
    monkeypatch.setattr(acquire.shutil, "which", lambda name: None)
    r = acquire.acquire_work("roe1973",
                             {"type": "case", "title": "Roe v. Wade",
                              "case_cite": "410 U.S. 113",
                              "doi": "10.1/x", "legal_cite": "410 U.S. 113"},
                             {"pdf_folder": None}, ExplodingSession())
    assert r["status"] == "case-web"


# --- generic case route: search, fetch, identity check (any jurisdiction) ---

CASE_WORK = {"type": "case", "title": "Salomon v A Salomon & Co Ltd",
             "case_cite": "[1897] AC 22"}
HIT = "https://commonlii.example/cases/1897/1.html"
MISS = "https://other.example/cases/1843/2.html"
PDF_URL = "https://courts.example/judgments/1897/1.pdf"


def _judgment_html(caption="Salomon v A Salomon & Co Ltd", cite="[1897] AC 22", n=14):
    paras = "".join(f"<p>[{i}] The House considered the submissions of counsel.</p>"
                    for i in range(1, n + 1))
    return (f"<html><head><style>.hd{{color:red}}</style>"
            f"<script>track('Foss v Harbottle');</script></head><body>"
            f"<h1>{caption}</h1><p>{cite} (HL)</p>{paras}</body></html>").encode()


def _judgment_md(caption="Salomon v A Salomon & Co Ltd", cite="[1897] AC 22", n=14):
    return "\n\n".join([f"# {caption}", f"{cite} (HL)"]
                       + [f"[{i}] The House considered the submissions of counsel."
                          for i in range(1, n + 1)])


def _case_run(tmp_path, monkeypatch, urls, pages=None, work=None, key="salomon1897",
              fetched=None, seen=None, slept=None, firecrawl=None, fc_calls=None):
    """Drive acquire_work down the generic search route: no session needed."""
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    monkeypatch.setattr(acquire, "time", type("T", (), {
        "sleep": staticmethod(slept.append if slept is not None else lambda s: None)}))
    monkeypatch.setattr(acquire, "get_user_env",
                        lambda n: "exa-key" if n == "EXA_API_KEY" else None)

    def search(q, n=10):
        if seen is not None:
            seen.append((q, n))
        return urls

    def get(url):
        if fetched is not None:
            fetched.append(url)
        return (pages or {}).get(url)

    monkeypatch.setattr(acquire, "_exa_search", search)
    monkeypatch.setattr(acquire, "http_get", get)
    if firecrawl is None:
        monkeypatch.setattr(acquire.shutil, "which", lambda name: None)
    else:
        monkeypatch.setattr(acquire.shutil, "which", lambda name: r"C:\bin\firecrawl.cmd")

        def run(cmd, **kw):
            if fc_calls is not None:
                fc_calls.append(cmd)
            Path(cmd[cmd.index("-o") + 1]).write_text(json.dumps(firecrawl),
                                                      encoding="utf-8")

        monkeypatch.setattr(acquire.subprocess, "run", run)
    return acquire.acquire_work(key, dict(work or CASE_WORK), {"pdf_folder": None}, None)


def test_html_text_drops_scripts_and_keeps_paragraph_markers_at_line_starts():
    t = acquire._html_text(b"<style>p{color:red}</style>"
                           b"<script>var x = '<p>[9] not a paragraph</p>';</script>"
                           b"<h1>Salomon v Salomon</h1>"
                           b"<p>[1] Their Lordships &amp; the House.</p>"
                           b"<p>[2] The second paragraph.</p>")
    assert "color:red" not in t and "var x" not in t and "[9]" not in t
    assert "Their Lordships & the House." in t
    # the paragraph map reads markers at line starts, so tags must break lines
    assert "\n[1] " in "\n" + t and "\n[2] " in t


def test_case_search_accepts_a_matching_html_candidate(tmp_path, monkeypatch):
    r = _case_run(tmp_path, monkeypatch, [HIT], {HIT: _judgment_html()})
    assert r["status"] == "case-web" and r["pdf"] is None and r["reason"] is None
    op = json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))
    assert op["fmt"] == "text" and op["source_url"] == HIT
    assert op["case_cite"] == "[1897] AC 22"
    assert "<p>" not in op["content"] and "track(" not in op["content"]
    assert "\n[2] The House considered" in op["content"]


def test_scraped_opinion_feeds_the_paragraph_map(tmp_path, monkeypatch):
    # the two halves compose: what the fetch caches is what extract maps
    from pincite.case_pages import build_para_map

    r = _case_run(tmp_path, monkeypatch, [HIT], {HIT: _judgment_html()})
    op = json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))
    pm = build_para_map(op["content"])
    assert pm["verified"] is True and pm["unit"] == "para"
    assert [p["printed_page"] for p in pm["pages"]][-1] == 14


def test_case_search_skips_a_different_case(tmp_path, monkeypatch):
    fetched = []
    r = _case_run(tmp_path, monkeypatch, [MISS, HIT],
                  {MISS: _judgment_html(caption="Foss v Harbottle"),
                   HIT: _judgment_html()}, fetched=fetched)
    assert r["status"] == "case-web" and fetched == [MISS, HIT]
    assert json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))["source_url"] == HIT


def test_case_search_rejects_a_candidate_missing_the_citation_digits(tmp_path, monkeypatch):
    # right parties, wrong year: a later appeal in the same litigation
    r = _case_run(tmp_path, monkeypatch, [MISS], {MISS: _judgment_html(cite="[1998] AC 22")})
    assert r["status"] == "unacquired" and r["opinion"] is None
    assert r["reason"] == "case search: 1 candidates, none matched identity"


def _discussing_html(caption="Salomon v A Salomon & Co Ltd", cite="[1897] AC 22"):
    """A LATER judgment: the right parties in its caption, but the citation
    only turns up deep in the body, where it is merely being discussed."""
    filler = "".join(f"<p>The court reviewed the authorities at length ({i}).</p>"
                     for i in range(1, 120))
    return (f"<html><body><h1>{caption} (No 2)</h1><p>[2023] EWCA Civ 9</p>{filler}"
            f"<p>The appellant relied on {cite} in support.</p></body></html>").encode()


def test_case_identity_wants_the_citation_in_the_caption_not_the_body():
    head = "Salomon v A Salomon & Co Ltd (No 2)\nCourt of Appeal, 2023\n"
    body = "The court reviewed the authorities at length. " * 120
    assert not acquire._case_identity(head + body + "\nciting [1897] AC 22.",
                                      CASE_WORK["title"], CASE_WORK["case_cite"])
    assert acquire._case_identity(head + "[1897] AC 22 (HL)\n" + body,
                                  CASE_WORK["title"], CASE_WORK["case_cite"])


def test_case_search_rejects_an_opinion_that_only_discusses_the_citation(
        tmp_path, monkeypatch):
    # a distinctive token per party plus the digits ANYWHERE accepted a later
    # judgment about this case and mapped its paragraphs as the cited one's
    r = _case_run(tmp_path, monkeypatch, [MISS], {MISS: _discussing_html()})
    assert r["status"] == "unacquired" and r["opinion"] is None
    assert r["reason"] == "case search: 1 candidates, none matched identity"


def test_case_identity_wants_whole_numbers_not_spliced_digits():
    # "[1897] AC 22" must not be answered by a report at page 1225 of 21897
    head = "Salomon v A Salomon & Co Ltd\nReported at 21897 AC 1225\n"
    assert not acquire._case_identity(head + "body " * 200,
                                      CASE_WORK["title"], CASE_WORK["case_cite"])
    assert acquire._case_identity("Salomon v A Salomon & Co Ltd\n[1897] AC 22 (HL)\n"
                                  + "body " * 200,
                                  CASE_WORK["title"], CASE_WORK["case_cite"])


def test_case_identity_still_reads_a_folio_glued_to_a_letter():
    # extraction routinely loses the space, so only DIGIT boundaries are asked
    assert acquire._case_identity("Salomon v A Salomon & Co Ltd\n[1897]AC22 (HL)\n",
                                  CASE_WORK["title"], CASE_WORK["case_cite"])


def test_case_identity_wants_a_whole_party_word():
    # "Fraud v Doe" is not this judgment merely because it discusses fraudulence
    head = "Fraudulence and Doeskin Ltd\n[1897] AC 22 (HL)\n"
    assert not acquire._case_identity(head, "Fraud v Doe", "[1897] AC 22")
    assert acquire._case_identity("Fraud v Doe\n[1897] AC 22 (HL)\n",
                                  "Fraud v Doe", "[1897] AC 22")


def test_case_pdf_identity_relaxation_also_wants_a_whole_number():
    # the all_digits=False branch checks only the last digit; boundaries apply
    body = "Salomon v A Salomon & Co Ltd\nprinted at page 1225\n"
    assert not acquire._case_identity(body, CASE_WORK["title"],
                                      CASE_WORK["case_cite"], all_digits=False)
    assert acquire._case_identity("Salomon v A Salomon & Co Ltd\nat 22\n",
                                  CASE_WORK["title"], CASE_WORK["case_cite"],
                                  all_digits=False)


def test_case_search_rejects_a_report_whose_digits_are_only_spliced(
        tmp_path, monkeypatch):
    # the whole route, not just the predicate
    r = _case_run(tmp_path, monkeypatch, [MISS],
                  {MISS: _judgment_html(cite="[21897] AC 1225")})
    assert r["status"] == "unacquired" and r["opinion"] is None
    assert r["reason"] == "case search: 1 candidates, none matched identity"


def _long_judgment_pdf(caption="Salomon v A Salomon & Co Ltd", cite="[1897] AC 22"):
    """A typeset judgment whose reporter folio shows up well past the caption."""
    import pymupdf
    doc = pymupdf.open()
    line = "The House considered the submissions of counsel at some length."
    for n in range(3):  # each page is written before the next one exists
        page = doc.new_page()
        if not n:
            page.insert_text((72, 72), caption)
        for i in range(40):
            page.insert_text((72, 100 + i * 15), line)
        if n == 2:
            page.insert_text((72, 720), f"Reported at {cite}")
    return doc.tobytes()


def test_case_pdf_identity_still_scans_everything_it_extracted(tmp_path, monkeypatch):
    # the PDF path hands in only the first pages, so its digit check keeps the
    # whole extract — and its last-digit-only relaxation for missing volumes
    body = _long_judgment_pdf()
    assert len(acquire._pdf_head_text(body)) > acquire.CASE_IDENTITY_HEAD
    r = _case_run(tmp_path, monkeypatch, [PDF_URL], {PDF_URL: body})
    assert r["status"] == "case-web" and Path(r["pdf"]).name == "article.pdf"


def test_case_search_rejects_a_page_too_short_to_be_a_judgment(tmp_path, monkeypatch):
    r = _case_run(tmp_path, monkeypatch, [MISS],
                  {MISS: b"<html><body>Access denied [1897] AC 22 Salomon</body></html>"})
    assert r["status"] == "unacquired" and acquire.CASE_MIN_TEXT == 500


def _judgment_pdf(caption="Salomon v A Salomon & Co Ltd", cite="[1897] AC 22"):
    import pymupdf
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), f"{caption}\n{cite} (HL)\nJudgment text.")
    return doc.tobytes()


def test_case_search_saves_a_pdf_candidate(tmp_path, monkeypatch):
    body = _judgment_pdf()
    r = _case_run(tmp_path, monkeypatch, [PDF_URL], {PDF_URL: body})
    assert r["status"] == "case-web" and r["opinion"] is None and r["reason"] is None
    assert Path(r["pdf"]).name == "article.pdf"
    assert Path(r["pdf"]).read_bytes() == body
    meta = json.loads((Path(r["pdf"]).parent / "meta.json").read_text(encoding="utf-8"))
    assert meta["title"] == CASE_WORK["title"]


def test_case_search_rejects_a_pdf_of_a_different_case(tmp_path, monkeypatch):
    r = _case_run(tmp_path, monkeypatch, [PDF_URL, HIT],
                  {PDF_URL: _judgment_pdf(caption="Foss v Harbottle"),
                   HIT: _judgment_html()})
    assert r["status"] == "case-web" and r["pdf"] is None
    assert json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))["source_url"] == HIT


def test_case_search_skips_a_textless_pdf(tmp_path, monkeypatch):
    # no text layer means no identity check: skipped, never trusted blind
    r = _case_run(tmp_path, monkeypatch, [PDF_URL], {PDF_URL: b"%PDF-1.4 judgment"})
    assert r["status"] == "unacquired"


def test_case_search_queries_once_and_caps_the_candidates(tmp_path, monkeypatch):
    seen, fetched = [], []
    urls = [f"https://e{i}.example/j" for i in range(8)]
    r = _case_run(tmp_path, monkeypatch, urls, seen=seen, fetched=fetched)
    assert seen == [('"Salomon v A Salomon & Co Ltd" [1897] AC 22', 5)]
    assert fetched == urls[:5] and acquire.CASE_CANDIDATES == 5
    assert r["reason"] == "case search: 5 candidates, none matched identity"


def test_case_search_throttles_between_candidates(tmp_path, monkeypatch):
    slept = []
    _case_run(tmp_path, monkeypatch, [f"https://e{i}.example/j" for i in range(3)],
              slept=slept)
    assert slept == [4, 4]  # one gap between each of three fetches, none before


def test_case_search_falls_back_to_the_unparsed_citation(tmp_path, monkeypatch):
    seen = []
    work = {"type": "case", "title": "Salomon v A Salomon & Co Ltd",
            "case_cite": None, "legal_cite": "[1897] AC 22"}
    r = _case_run(tmp_path, monkeypatch, [HIT], {HIT: _judgment_html()},
                  work=work, seen=seen)
    assert seen[0][0] == '"Salomon v A Salomon & Co Ltd" [1897] AC 22'
    assert r["status"] == "case-web"


def test_case_search_without_results(tmp_path, monkeypatch):
    r = _case_run(tmp_path, monkeypatch, [])
    assert r["status"] == "unacquired"
    assert r["reason"] == \
        'case search: no results for "Salomon v A Salomon & Co Ltd" [1897] AC 22'


def test_case_search_reports_a_missing_exa_key(tmp_path, monkeypatch):
    _case_run(tmp_path, monkeypatch, [])  # installs the mocks; then the key is gone
    monkeypatch.setattr(acquire, "get_user_env", lambda n: None)
    r = acquire.acquire_work("salomon1897", dict(CASE_WORK), {"pdf_folder": None}, None)
    assert r["status"] == "unacquired"
    assert r["reason"] == "no EXA_API_KEY for case search"  # the actionable half


def test_case_search_firecrawl_rescues_a_failed_get(tmp_path, monkeypatch):
    calls = []
    r = _case_run(tmp_path, monkeypatch, [HIT], {HIT: None},
                  firecrawl={"data": {"markdown": _judgment_md()}}, fc_calls=calls)
    assert r["status"] == "case-web"
    assert calls[0][1:3] == ["scrape", HIT] and "--json" in calls[0]
    op = json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))
    assert op["source_url"] == HIT and "[14] The House" in op["content"]


def test_case_search_firecrawl_reads_a_flat_payload(tmp_path, monkeypatch):
    r = _case_run(tmp_path, monkeypatch, [HIT], {HIT: None},
                  firecrawl={"content": _judgment_md()})
    assert r["status"] == "case-web"


def test_case_search_firecrawl_html_payload_is_stripped(tmp_path, monkeypatch):
    r = _case_run(tmp_path, monkeypatch, [HIT], {HIT: None},
                  firecrawl={"data": {"html": _judgment_html().decode()}})
    op = json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))
    assert r["status"] == "case-web" and "<p>" not in op["content"]


def test_case_search_skips_firecrawl_when_the_cli_is_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire.subprocess, "run",
                        lambda *a, **k: _fail("no CLI: no scrape"))
    r = _case_run(tmp_path, monkeypatch, [HIT], {HIT: None})
    assert r["status"] == "unacquired"


def test_firecrawl_text_swallows_a_broken_cli_and_cleans_up(monkeypatch):
    monkeypatch.setattr(acquire.shutil, "which", lambda name: None)
    assert acquire._firecrawl_text(HIT) == ""
    monkeypatch.setattr(acquire.shutil, "which", lambda name: r"C:\bin\firecrawl.cmd")
    seen = []

    def boom(cmd, **kw):
        seen.append(cmd[cmd.index("-o") + 1])
        raise OSError("firecrawl exploded")

    monkeypatch.setattr(acquire.subprocess, "run", boom)
    assert acquire._firecrawl_text(HIT) == ""
    assert not Path(seen[0]).exists()  # the scratch file never outlives the call

    def empty(cmd, **kw):  # a CLI that exits 0 but writes nothing parseable
        seen.append(cmd[cmd.index("-o") + 1])

    monkeypatch.setattr(acquire.subprocess, "run", empty)
    assert acquire._firecrawl_text(HIT) == "" and not Path(seen[1]).exists()


def test_case_search_retries_at_most_two_candidates_with_firecrawl(tmp_path, monkeypatch):
    calls = []
    urls = [f"https://e{i}.example/j" for i in range(4)]
    r = _case_run(tmp_path, monkeypatch, urls, firecrawl={"markdown": "too short"},
                  fc_calls=calls)
    assert len(calls) == 2 and acquire.CASE_FIRECRAWL_TRIES == 2
    assert [c[2] for c in calls] == urls[:2] and r["status"] == "unacquired"


def test_case_search_does_not_retry_a_page_that_merely_lost_the_identity_check(
        tmp_path, monkeypatch):
    # the fetch worked; the page is simply another case, so scraping it again
    # would buy nothing
    monkeypatch.setattr(acquire.subprocess, "run",
                        lambda *a, **k: _fail("the GET succeeded"))
    r = _case_run(tmp_path, monkeypatch, [MISS],
                  {MISS: _judgment_html(caption="Foss v Harbottle")},
                  firecrawl={"markdown": _judgment_md()})
    assert r["status"] == "unacquired"


def test_case_routing_sends_a_us_reporter_cite_to_the_search(tmp_path, monkeypatch):
    # case law is jurisdictional: no cite shape gets its own fast path
    work = {"type": "case", "title": "Roe v. Wade", "case_cite": "410 U.S. 113"}
    r = _case_run(tmp_path, monkeypatch, [HIT],
                  {HIT: _judgment_html(caption="Roe v. Wade", cite="410 U.S. 113")},
                  work=work, key="roe1973")
    assert r["status"] == "case-web"
    assert json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))["fmt"] == "text"


def test_case_routing_sends_a_neutral_citation_to_the_search(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _no_sleep(monkeypatch)
    _exa_key(monkeypatch)
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: [HIT])
    monkeypatch.setattr(acquire, "http_get", lambda u: _judgment_html())
    monkeypatch.setattr(acquire.shutil, "which", lambda name: None)
    r = acquire.acquire_work("salomon1897", dict(CASE_WORK), {"pdf_folder": None},
                             ExplodingSession())
    assert r["status"] == "case-web"


def test_cached_text_opinion_is_honored(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / k)
    d = tmp_path / "salomon1897"; d.mkdir()
    (d / "opinion.json").write_text(json.dumps(
        {"fmt": "text", "content": "[1] The House ...", "case_cite": "[1897] AC 22",
         "source_url": HIT}), encoding="utf-8")
    monkeypatch.setattr(acquire, "_exa_search",
                        lambda q, n=10: _fail("the cached opinion is this case"))
    r = acquire.acquire_work("salomon1897", dict(CASE_WORK), {"pdf_folder": None},
                             ExplodingSession())
    assert r["status"] == "cached" and r["opinion"].endswith("opinion.json")


def test_cached_text_opinion_refetched_when_the_cite_differs(tmp_path, monkeypatch):
    d = tmp_path / "cache" / "salomon1897"; d.mkdir(parents=True)
    (d / "opinion.json").write_text(json.dumps(
        {"fmt": "text", "content": "another project's case", "case_cite": "[1998] AC 1",
         "source_url": MISS}), encoding="utf-8")
    r = _case_run(tmp_path, monkeypatch, [HIT], {HIT: _judgment_html()})
    assert r["status"] == "case-web"
    op = json.loads((d / "opinion.json").read_text(encoding="utf-8"))
    assert op["source_url"] == HIT and op["case_cite"] == "[1897] AC 22"


def test_opinion_write_drops_a_stale_pdf_and_its_page_map(tmp_path, monkeypatch):
    d = tmp_path / "cache" / "salomon1897"
    d.mkdir(parents=True)
    (d / "article.pdf").write_bytes(b"%PDF-1.4 another project's")
    (d / "meta.json").write_text('{"title": "Other", "doi": null}', encoding="utf-8")
    _seed_map(tmp_path, "salomon1897")
    r = _case_run(tmp_path, monkeypatch, [HIT], {HIT: _judgment_html()})
    assert r["status"] == "case-web"
    # extract routes on which artifact is there, so only the new one may remain
    assert sorted(p.name for p in d.iterdir()) == ["opinion.json"]


def test_a_case_pdf_drops_a_stale_opinion_and_its_page_map(tmp_path, monkeypatch):
    d = tmp_path / "cache" / "salomon1897"
    d.mkdir(parents=True)
    (d / "opinion.json").write_text(json.dumps(
        {"fmt": "text", "content": "another project's case", "case_cite": "[1998] AC 1"}),
        encoding="utf-8")
    _seed_map(tmp_path, "salomon1897")
    r = _case_run(tmp_path, monkeypatch, [PDF_URL], {PDF_URL: _judgment_pdf()})
    assert r["status"] == "case-web" and r["opinion"] is None
    assert sorted(p.name for p in d.iterdir()) == ["article.pdf", "meta.json"]


# --- type routing: book / chapter ---

def _no_paywalled_routes(monkeypatch):
    monkeypatch.setattr(acquire, "_libkey_fetch",
                        lambda s, d: _fail("LibKey must not run for a book"))
    monkeypatch.setattr(acquire, "_heinonline_fetch",
                        lambda s, c: _fail("HeinOnline must not run for a book"))


def _no_book_search(monkeypatch):
    """Silence the search route (the real one would hit Exa live)."""
    monkeypatch.setattr(acquire, "_book_search_fetch", lambda s, k, w: (None, ""))


def test_book_never_uses_libkey_or_heinonline(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    _no_sleep(monkeypatch)
    _no_paywalled_routes(monkeypatch)
    _no_book_search(monkeypatch)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: None)
    r = acquire.acquire_work("berle1932modern",
                             {"type": "book", "doi": "10.1/x",
                              "legal_cite": "42 Duke L.J. 557"},
                             {"pdf_folder": None}, FakeSession())
    assert r["status"] == "unacquired" and r["pdf"] is None
    assert "drop berle1932modern.pdf into pdf_folder" in r["reason"]
    assert "no OA location" in r["reason"]  # accumulated reasons kept


def test_book_without_doi_reports_both_reasons(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    _no_sleep(monkeypatch)
    _no_paywalled_routes(monkeypatch)
    _no_book_search(monkeypatch)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: _fail("no DOI to resolve"))
    r = acquire.acquire_work("berle1932modern", {"type": "book", "doi": None},
                             {"pdf_folder": None}, FakeSession())
    assert r["reason"] == "book: drop berle1932modern.pdf into pdf_folder; no DOI"


def test_chapter_stops_after_the_oa_chain(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    _no_sleep(monkeypatch)
    _no_paywalled_routes(monkeypatch)
    _no_book_search(monkeypatch)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: "https://x/a.pdf")
    monkeypatch.setattr(acquire, "download_pdf", lambda url: None)
    r = acquire.acquire_work("hansmann2000essential",
                             {"type": "chapter", "doi": "10.1/x"},
                             {"pdf_folder": None}, None)
    assert r["status"] == "unacquired"
    assert "drop hansmann2000essential.pdf into pdf_folder" in r["reason"]
    assert "OA url not a PDF" in r["reason"]


def test_book_with_doi_still_takes_the_oa_route(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    _no_paywalled_routes(monkeypatch)
    monkeypatch.setattr(acquire, "_book_search_fetch",
                        lambda s, k, w: _fail("OA hit: the search route must not run"))
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: "https://x/a.pdf")
    monkeypatch.setattr(acquire, "download_pdf", lambda url: b"%PDF-1.4 book")
    r = acquire.acquire_work("nber2001book", {"type": "book", "doi": "10.1/x"},
                             {"pdf_folder": None}, None)
    assert r["status"] == "oa"
    assert Path(r["pdf"]).read_bytes() == b"%PDF-1.4 book"


def test_book_manual_folder_and_cache_still_work(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    _no_paywalled_routes(monkeypatch)
    monkeypatch.setattr(acquire, "_book_search_fetch",
                        lambda s, k, w: _fail("cache/manual hit: no search route"))
    man = tmp_path / "manual"; man.mkdir()
    (man / "berle1932modern.pdf").write_bytes(b"%PDF-1.4 b")
    work = {"type": "book", "doi": None}
    r = acquire.acquire_work("berle1932modern", work, {"pdf_folder": str(man)}, None)
    assert r["status"] == "manual"
    r = acquire.acquire_work("berle1932modern", work, {"pdf_folder": None}, None)
    assert r["status"] == "cached"  # the manual drop is now the cache


# --- search-discovered publisher route (books) ---

# shape pinned from the live 2026-08-30 Exa call (top hit really was OUP)
EXA_BODY = {"requestId": "abc", "resolvedSearchType": "neural", "searchTime": 120.0,
            "costDollars": {"total": 0.007, "search": {"neural": 0.007}},
            "results": [
                {"id": "https://www.amazon.com/dp/0198724314", "title": "Anatomy",
                 "url": "https://www.amazon.com/dp/0198724314", "publishedDate": None},
                {"id": "https://academic.oup.com/book/3465", "title": "The Anatomy",
                 "url": "https://academic.oup.com/book/3465", "publishedDate": None},
                {"id": "https://www.jstor.org/stable/j.ctt1234", "title": "Anatomy",
                 "url": "https://www.jstor.org/stable/j.ctt1234", "publishedDate": None},
            ]}

PROXIED = "https://academic-oup-com.ezproxy.example.edu/book/3465"
BOOK_WORK = {"type": "book", "doi": None, "title": "The Anatomy of Corporate Law",
             "authors": "Reinier Kraakman and John Armour"}


class FakeBookSession:
    """ProxySession stand-in: scripted landing URL and hrefs, records traffic."""

    def __init__(self, final_url=PROXIED, hrefs=(), pdfs=None, second_hrefs=None):
        self.final_url, self.hrefs = final_url, list(hrefs)
        self.pdfs = pdfs or {}
        self.second_hrefs = second_hrefs
        self.visited, self.fetched = [], []
        self.page = self

    @property
    def url(self):
        return self.final_url

    def eval_on_selector_all(self, selector, js):
        return self.hrefs

    def goto_and_settle(self, url, wait_s=4.0):
        self.visited.append(url)
        if len(self.visited) > 1 and self.second_hrefs is not None:
            self.hrefs = list(self.second_hrefs)
        return self

    def fetch_pdf(self, url):
        self.fetched.append(url)
        return self.pdfs.get(url)


def _tiny_pdf(n_pages: int = 1, title: str = BOOK_WORK["title"]) -> bytes:
    """A chapter PDF. Page 1 carries the book's title because that is what the
    identity gate reads; a blank PDF is a wrong-book PDF as far as it knows."""
    import fitz
    d = fitz.open()
    for i in range(n_pages):
        page = d.new_page()
        if not i and title:
            page.insert_text((72, 72), title)
    body = d.tobytes()
    d.close()
    return body


def _book_run(tmp_path, monkeypatch, session, urls=None, key="anatomy"):
    """Drive acquire_work down to the search route for a book."""
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _no_sleep(monkeypatch)
    _no_paywalled_routes(monkeypatch)
    monkeypatch.setattr(acquire, "get_user_env",
                        lambda n: "exa-key" if n == "EXA_API_KEY" else None)
    monkeypatch.setattr(acquire, "_exa_search",
                        lambda q, n=10: EXA_BODY_URLS if urls is None else urls)
    return acquire.acquire_work(key, dict(BOOK_WORK), {"pdf_folder": None}, session)


EXA_BODY_URLS = [r["url"] for r in EXA_BODY["results"]]


def test_exa_search_request_shape(monkeypatch):
    monkeypatch.setattr(acquire, "get_user_env",
                        lambda n: "exa-key" if n == "EXA_API_KEY" else None)
    seen = {}

    def fake_urlopen(req, timeout=None, **kw):
        seen["url"], seen["method"] = req.full_url, req.get_method()
        seen["key"] = req.get_header("X-api-key")
        seen["body"] = json.loads(req.data)
        return _FakeResponse(json.dumps(EXA_BODY).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert acquire._exa_search("The Anatomy of Corporate Law Kraakman book") == EXA_BODY_URLS
    assert seen["url"] == "https://api.exa.ai/search" and seen["method"] == "POST"
    assert seen["key"] == "exa-key"
    assert seen["body"] == {"query": "The Anatomy of Corporate Law Kraakman book",
                            "numResults": 10}


def test_exa_search_without_key_makes_no_request(monkeypatch):
    monkeypatch.setattr(acquire, "get_user_env", lambda n: None)
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: _fail("no key: no Exa request"))
    assert acquire._exa_search("anything") == []


def test_exa_search_swallows_http_errors(monkeypatch):
    monkeypatch.setattr(acquire, "get_user_env",
                        lambda n: "exa-key" if n == "EXA_API_KEY" else None)

    def boom(req, timeout=None, **kw):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    assert acquire._exa_search("anything") == []


def test_book_search_skipped_without_exa_key(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _no_sleep(monkeypatch)
    _no_paywalled_routes(monkeypatch)
    monkeypatch.setattr(acquire, "get_user_env", lambda n: None)
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: _fail("no key: no search"))
    r = acquire.acquire_work("anatomy", dict(BOOK_WORK), {"pdf_folder": None},
                             FakeBookSession())
    assert r["status"] == "unacquired"
    assert "no EXA_API_KEY for book search" in r["reason"]
    assert "drop anatomy.pdf into pdf_folder" in r["reason"]


def test_book_search_needs_a_session(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    monkeypatch.setattr(acquire, "get_user_env",
                        lambda n: "exa-key" if n == "EXA_API_KEY" else None)
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: _fail("no session: no search"))
    r = acquire.acquire_work("anatomy", dict(BOOK_WORK), {"pdf_folder": None}, None)
    assert "no browser session for book search" in r["reason"]


def test_book_search_takes_the_first_allowlisted_hit(tmp_path, monkeypatch):
    # amazon.com outranks OUP in the live results; the allowlist ignores it
    s = FakeBookSession(hrefs=["https://academic-oup-com.ezproxy.example.edu/"
                               "book/3465/chapter-pdf/1/c1.pdf"],
                        pdfs={"https://academic-oup-com.ezproxy.example.edu/"
                              "book/3465/chapter-pdf/1/c1.pdf": _tiny_pdf(2)})
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "publisher"
    assert s.visited[0] == acquire.PROXY_PREFIX + "https://academic.oup.com/book/3465"
    assert Path(r["pdf"]).read_bytes()[:5] == b"%PDF-"


def test_book_search_ignores_non_allowlisted_results(tmp_path, monkeypatch):
    s = FakeBookSession()
    r = _book_run(tmp_path, monkeypatch, s,
                  urls=["https://www.amazon.com/dp/0198724314",
                        "https://books.google.com/books/about/x.html",
                        "https://ideas.repec.org/b/oxp/obooks/9780198724315.html"])
    assert r["status"] == "unacquired"
    assert "no entitled book page in search results" in r["reason"]
    assert s.visited == []  # nothing off-list is ever navigated


def test_book_search_query_uses_title_and_first_author(tmp_path, monkeypatch):
    seen = []
    s = FakeBookSession()
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _no_sleep(monkeypatch)
    _no_paywalled_routes(monkeypatch)
    monkeypatch.setattr(acquire, "get_user_env",
                        lambda n: "exa-key" if n == "EXA_API_KEY" else None)
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: seen.append(q) or [])
    acquire.acquire_work("anatomy", dict(BOOK_WORK), {"pdf_folder": None}, s)
    assert seen == ["The Anatomy of Corporate Law Reinier Kraakman book"]


def test_book_search_gives_up_when_not_proxied(tmp_path, monkeypatch):
    s = FakeBookSession(final_url="https://academic.oup.com/book/3465",
                        hrefs=["https://academic.oup.com/x/chapter-pdf/1.pdf"])
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "unacquired" and "did not proxy" in r["reason"]
    assert s.fetched == []  # never fetch off the proxy


def test_book_search_zero_pdfs_reports_the_landing_url(tmp_path, monkeypatch):
    s = FakeBookSession(hrefs=["https://academic-oup-com.ezproxy.example.edu/about",
                               "https://academic-oup-com.ezproxy.example.edu/help"])
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "unacquired"
    assert f"no PDF fetched from {PROXIED}" in r["reason"]  # the RA can pull it by hand
    assert "drop anatomy.pdf into pdf_folder" in r["reason"]


def test_book_search_landing_page_link_that_404s(tmp_path, monkeypatch):
    # a pdf-ish href that yields no bytes is still a zero-PDF landing
    href = "https://academic-oup-com.ezproxy.example.edu/book/3465/chapter-pdf/1.pdf"
    s = FakeBookSession(hrefs=[href], pdfs={})
    r = _book_run(tmp_path, monkeypatch, s)
    assert s.fetched == [href] and "no PDF fetched from" in r["reason"]


def test_book_search_merges_chapter_pdfs_in_link_order(tmp_path, monkeypatch):
    import fitz
    base = "https://academic-oup-com.ezproxy.example.edu/book/3465/chapter-pdf/"
    c1, c2, c3 = base + "1.pdf", base + "2.pdf", base + "3.pdf"
    s = FakeBookSession(hrefs=[c1, "https://x/help", c2, c1, c3],  # dupe c1 ignored
                        pdfs={c1: _tiny_pdf(2), c2: _tiny_pdf(3), c3: _tiny_pdf(1)})
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "publisher" and r["reason"] is None
    assert s.fetched == [c1, c2, c3]
    with fitz.open(stream=Path(r["pdf"]).read_bytes(), filetype="pdf") as m:
        assert m.page_count == 6  # 2 + 3 + 1, concatenated in link order


def test_book_search_single_pdf_saved_unmerged(tmp_path, monkeypatch):
    href = "https://academic-oup-com.ezproxy.example.edu/core-reader/3465"
    body = _tiny_pdf(4)
    s = FakeBookSession(hrefs=[href], pdfs={href: body})
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "publisher"
    assert Path(r["pdf"]).read_bytes() == body  # byte-identical, no re-encode


def test_book_search_skips_chapters_that_fail_to_fetch(tmp_path, monkeypatch):
    base = "https://www-cambridge-org.ezproxy.example.edu/core/books/"
    c1, c2 = base + "a/core-reader", base + "b/chapter-pdf"
    s = FakeBookSession(hrefs=[c1, c2], pdfs={c2: _tiny_pdf(3)})
    r = _book_run(tmp_path, monkeypatch, s,
                  urls=["https://www.cambridge.org/core/books/anatomy/1234"])
    assert r["status"] == "publisher"
    with __import__("fitz").open(stream=Path(r["pdf"]).read_bytes(), filetype="pdf") as m:
        assert m.page_count == 3


def test_book_search_throttles_between_pdf_fetches(tmp_path, monkeypatch):
    base = "https://academic-oup-com.ezproxy.example.edu/chapter-pdf/"
    hrefs = [base + f"{i}.pdf" for i in range(3)]
    s = FakeBookSession(hrefs=hrefs, pdfs={h: _tiny_pdf() for h in hrefs})
    slept = []
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    monkeypatch.setattr(acquire, "time",
                        type("T", (), {"sleep": staticmethod(slept.append)}))
    _no_paywalled_routes(monkeypatch)
    monkeypatch.setattr(acquire, "get_user_env",
                        lambda n: "exa-key" if n == "EXA_API_KEY" else None)
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: EXA_BODY_URLS)
    r = acquire.acquire_work("anatomy", dict(BOOK_WORK), {"pdf_folder": None}, s)
    assert r["status"] == "publisher"
    assert slept == [4, 4, 4]  # one gap between each of 3 fetches, one after the save


def test_book_search_caps_pdf_fetches(tmp_path, monkeypatch):
    base = "https://academic-oup-com.ezproxy.example.edu/chapter-pdf/"
    hrefs = [base + f"{i}.pdf" for i in range(40)]
    s = FakeBookSession(hrefs=hrefs, pdfs={h: _tiny_pdf() for h in hrefs})
    r = _book_run(tmp_path, monkeypatch, s)
    assert acquire.MAX_BOOK_PDFS == 30 and len(s.fetched) == 30
    with __import__("fitz").open(stream=Path(r["pdf"]).read_bytes(), filetype="pdf") as m:
        assert m.page_count == 30


def test_book_search_follows_one_contents_hop(tmp_path, monkeypatch):
    listing = "https://www-cambridge-org.ezproxy.example.edu/core/books/anatomy/contents"
    chapter = "https://www-cambridge-org.ezproxy.example.edu/core-reader/9781"
    s = FakeBookSession(hrefs=["https://x/about", listing],
                        second_hrefs=[chapter], pdfs={chapter: _tiny_pdf(5)})
    r = _book_run(tmp_path, monkeypatch, s,
                  urls=["https://www.cambridge.org/core/books/anatomy/1234"])
    assert r["status"] == "publisher"
    assert s.visited[1] == listing  # exactly one extra hop
    assert len(s.visited) == 2


# --- OUP one-hop chapter fetch (URL shapes live-probed 2026-08-30) ---

OUP = "https://academic-oup-com.ezproxy.example.edu"
CH1, CH2 = f"{OUP}/book/3465/chapter/144610107", f"{OUP}/book/3465/chapter/144610108"
CH1_PDF = f"{CH1}/chapter-ag-pdf/45251515/book_3465_section_144610107.ag.pdf"
CH2_PDF = f"{CH2}/chapter-ag-pdf/45251516/book_3465_section_144610108.ag.pdf"
FRONT = f"{OUP}/book/3465/chapter-pdf/45251500/book_3465_frontmatter.pdf"


class FakeChapterSession(FakeBookSession):
    """A landing page whose book links are chapter PAGES; `pages` maps each
    chapter URL to the hrefs that page carries."""

    def __init__(self, hrefs=(), pages=None, pdfs=None):
        super().__init__(hrefs=hrefs, pdfs=pdfs)
        self.pages = pages or {}

    def goto_and_settle(self, url, wait_s=4.0):
        self.visited.append(url)
        if url in self.pages:
            self.hrefs = list(self.pages[url])
        return self


def test_chapter_links_keeps_order_dedupes_and_caps():
    assert acquire._chapter_links([f"{OUP}/about", CH1, CH1_PDF, CH2, CH1, None]) \
        == [CH1, CH2]  # the chapter's own PDF href is not a chapter page
    many = [f"{OUP}/book/1/chapter/{i}" for i in range(40)]
    assert len(acquire._chapter_links(many)) == acquire.MAX_BOOK_PDFS


def test_book_search_hops_into_each_chapter_page(tmp_path, monkeypatch):
    import fitz
    s = FakeChapterSession(hrefs=[f"{OUP}/about", CH1, CH2],
                           pages={CH1: [f"{OUP}/help", CH1_PDF], CH2: [CH2_PDF]},
                           pdfs={CH1_PDF: _tiny_pdf(2), CH2_PDF: _tiny_pdf(3)})
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "publisher"
    assert s.visited[1:] == [CH1, CH2]  # the landing page carries no PDF href at all
    assert s.fetched == [CH1_PDF, CH2_PDF]
    with fitz.open(stream=Path(r["pdf"]).read_bytes(), filetype="pdf") as m:
        assert m.page_count == 5  # 2 + 3, in chapter order


def test_book_search_puts_landing_pdfs_before_chapter_pdfs(tmp_path, monkeypatch):
    import fitz
    s = FakeChapterSession(hrefs=[FRONT, CH1], pages={CH1: [CH1_PDF]},
                           pdfs={FRONT: _tiny_pdf(2), CH1_PDF: _tiny_pdf(4)})
    r = _book_run(tmp_path, monkeypatch, s)
    assert s.fetched == [FRONT, CH1_PDF]  # front matter, then the chapter hop
    with fitz.open(stream=Path(r["pdf"]).read_bytes(), filetype="pdf") as m:
        assert m.page_count == 6


def test_book_search_visits_a_repeated_chapter_url_once(tmp_path, monkeypatch):
    s = FakeChapterSession(hrefs=[CH1, CH2, CH1],
                           pages={CH1: [CH1_PDF], CH2: [CH2_PDF]},
                           pdfs={CH1_PDF: _tiny_pdf(), CH2_PDF: _tiny_pdf()})
    _book_run(tmp_path, monkeypatch, s)
    assert s.visited[1:] == [CH1, CH2] and s.fetched == [CH1_PDF, CH2_PDF]


def test_book_search_never_fetches_the_same_pdf_twice(tmp_path, monkeypatch):
    # a chapter page linking back to the front matter already downloaded
    s = FakeChapterSession(hrefs=[FRONT, CH1], pages={CH1: [FRONT, CH1_PDF]},
                           pdfs={FRONT: _tiny_pdf(2), CH1_PDF: _tiny_pdf()})
    _book_run(tmp_path, monkeypatch, s)
    assert s.fetched == [FRONT, CH1_PDF]


def test_book_search_skips_a_chapter_page_without_a_pdf(tmp_path, monkeypatch):
    s = FakeChapterSession(hrefs=[CH1, CH2],
                           pages={CH1: [f"{OUP}/help"], CH2: [CH2_PDF]},
                           pdfs={CH2_PDF: _tiny_pdf(3)})
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "publisher" and s.fetched == [CH2_PDF]


def test_book_search_throttles_between_chapter_hops(tmp_path, monkeypatch):
    s = FakeChapterSession(hrefs=[CH1, CH2], pages={CH1: [CH1_PDF], CH2: [CH2_PDF]},
                           pdfs={CH1_PDF: _tiny_pdf(), CH2_PDF: _tiny_pdf()})
    slept = []
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    monkeypatch.setattr(acquire, "time",
                        type("T", (), {"sleep": staticmethod(slept.append)}))
    _no_paywalled_routes(monkeypatch)
    monkeypatch.setattr(acquire, "get_user_env",
                        lambda n: "exa-key" if n == "EXA_API_KEY" else None)
    monkeypatch.setattr(acquire, "_exa_search", lambda q, n=10: EXA_BODY_URLS)
    r = acquire.acquire_work("anatomy", dict(BOOK_WORK), {"pdf_folder": None}, s)
    assert r["status"] == "publisher"
    assert slept == [4, 4]  # one gap between the two chapters, one after the save


def test_book_search_caps_chapter_hops(tmp_path, monkeypatch):
    chapters = [f"{OUP}/book/3465/chapter/{i}" for i in range(40)]
    pdf_of = {c: f"{c}/chapter-ag-pdf/1/x.pdf" for c in chapters}
    s = FakeChapterSession(hrefs=chapters, pages={c: [pdf_of[c]] for c in chapters},
                           pdfs={u: _tiny_pdf() for u in pdf_of.values()})
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "publisher"
    assert len(s.visited) == 1 + acquire.MAX_BOOK_PDFS  # landing plus the cap


def test_book_search_retries_a_late_rendering_page(tmp_path, monkeypatch):
    href = "https://academic-oup-com.ezproxy.example.edu/chapter-pdf/1.pdf"

    class LateSPA(FakeBookSession):
        calls = 0

        def eval_on_selector_all(self, selector, js):
            LateSPA.calls += 1
            return [href] if LateSPA.calls > 1 else []

    s = LateSPA(pdfs={href: _tiny_pdf(2)})
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "publisher" and LateSPA.calls == 2


def test_book_search_survives_a_session_explosion(tmp_path, monkeypatch):
    class Broken(FakeBookSession):
        def eval_on_selector_all(self, selector, js):
            raise RuntimeError("page closed")

    r = _book_run(tmp_path, monkeypatch, Broken())
    assert r["status"] == "unacquired"
    assert "book search failed on https://academic.oup.com/book/3465" in r["reason"]
    assert "drop anatomy.pdf into pdf_folder" in r["reason"]


def test_merge_pdfs_reports_failure(monkeypatch):
    assert acquire._merge_pdfs([b"not a pdf", b"nor this"]) is None
    body = _tiny_pdf(2)
    assert acquire._merge_pdfs([body]) == body  # single body is passed through


def test_pdf_links_keeps_document_order_and_dedupes():
    hrefs = ["https://a/help", "https://a/x.pdf", "https://a/core-reader/1",
             "https://a/x.pdf", None, "https://a/chapter-pdf/2", "https://a/img.png"]
    assert acquire._pdf_links(hrefs) == ["https://a/x.pdf", "https://a/core-reader/1",
                                         "https://a/chapter-pdf/2"]


# --- book identity: the merged PDF must be the book that was searched for ---
# the route follows the first allowlisted search hit, so without this gate an
# unrelated monograph on the same platform was acquired as the cited book


def test_title_tokens_takes_the_longest_alphabetic_words():
    assert acquire._title_tokens("The Anatomy of Corporate Law") \
        == ["corporate", "anatomy"]  # "the", "of" and "law" are too short
    assert acquire._title_tokens("Ownership and Control in Modern Corporations") \
        == ["corporations", "ownership", "control"]
    assert acquire._title_tokens("Law of Tax") == []


def test_book_identity_needs_two_of_the_three_longest_title_words():
    assert acquire._book_identity(_tiny_pdf(1), BOOK_WORK)
    assert acquire.BOOK_TITLE_TOKENS == 3 and acquire.BOOK_TITLE_HITS == 2
    # one shared word is not identity: "anatomy" alone must not carry it
    assert not acquire._book_identity(
        _tiny_pdf(1, title="The Anatomy of Melancholy"), BOOK_WORK)
    assert not acquire._book_identity(
        _tiny_pdf(1, title="An Entirely Different Monograph"), BOOK_WORK)


def test_book_identity_with_one_distinctive_word_needs_that_word():
    work = {"title": "Corporations"}
    assert acquire._book_identity(_tiny_pdf(1, title="Corporations, 4th ed."), work)
    assert not acquire._book_identity(_tiny_pdf(1, title="Partnerships"), work)


def test_book_identity_wants_whole_words_not_shared_prefixes():
    # as substrings, two longer unrelated words cleared the two-hit threshold
    # and the wrong monograph was acquired as the cited book (r3-M3)
    work = {"title": "The Control Fraud Doctrine"}
    assert not acquire._book_identity(
        _tiny_pdf(1, title="Controllers and Fraudulence in Firms"), work)
    assert acquire._book_identity(
        _tiny_pdf(1, title="The Control Fraud Doctrine, 2d ed."), work)


def test_book_identity_still_reads_a_token_next_to_punctuation():
    # whole-word is a boundary test, not a whitespace test
    work = {"title": "The Anatomy of Corporate Law"}
    assert acquire._book_identity(
        _tiny_pdf(1, title="Anatomy: Corporate-Law Foundations"), work)


def test_book_identity_fails_closed_without_a_distinctive_token():
    # nothing to check the PDF against: a hand fetch beats a wrong pincite
    assert not acquire._book_identity(_tiny_pdf(1, title="Law of Tax"),
                                      {"title": "Law of Tax"})


def test_book_identity_reads_past_a_text_sparse_front_matter():
    body = acquire._merge_pdfs([_tiny_pdf(3, title=""), _tiny_pdf(2)])
    assert acquire.BOOK_HEAD_PAGES == 5
    assert acquire._book_identity(body, BOOK_WORK)


def test_book_search_rejects_a_merge_that_is_not_the_book(tmp_path, monkeypatch):
    href = f"{OUP}/book/3465/chapter-pdf/1/c1.pdf"
    s = FakeBookSession(hrefs=[href],
                        pdfs={href: _tiny_pdf(2, title="An Unrelated Monograph")})
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "unacquired" and r["pdf"] is None
    assert f"does not show the title '{BOOK_WORK['title']}'" in r["reason"]
    assert PROXIED in r["reason"]  # the RA gets the landing URL to pull by hand
    assert "drop anatomy.pdf into pdf_folder" in r["reason"]


def test_book_search_accepts_a_title_that_appears_after_the_front_matter(
        tmp_path, monkeypatch):
    s = FakeChapterSession(hrefs=[FRONT, CH1], pages={CH1: [CH1_PDF]},
                           pdfs={FRONT: _tiny_pdf(3, title=""), CH1_PDF: _tiny_pdf(2)})
    r = _book_run(tmp_path, monkeypatch, s)
    assert r["status"] == "publisher"


def test_book_search_never_runs_for_articles_or_cases(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda k: tmp_path / "cache" / k)
    _no_sleep(monkeypatch)
    monkeypatch.setattr(acquire, "_book_search_fetch",
                        lambda s, k, w: _fail("search route is books-only"))
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: None)
    monkeypatch.setattr(acquire, "_libkey_fetch", lambda s, d: None)
    monkeypatch.setattr(acquire, "_heinonline_fetch", lambda s, c: None)
    r = acquire.acquire_work("art", {"doi": "10.1/x", "legal_cite": "42 Duke L.J. 557"},
                             {"pdf_folder": None}, FakeSession())
    assert r["status"] == "unacquired"
    _exa_key(monkeypatch)
    _no_case_search(monkeypatch)
    r = acquire.acquire_work("roe1973", {"type": "case", "case_cite": "410 U.S. 113"},
                             {"pdf_folder": None}, None)
    assert r["status"] == "unacquired"


# --- type routing: articles are unchanged ---

def test_typeless_and_article_follow_the_full_cascade(tmp_path, monkeypatch):
    monkeypatch.setattr(acquire, "cache_dir", lambda key: tmp_path / "cache" / key)
    _no_sleep(monkeypatch)
    monkeypatch.setattr(acquire, "resolve_oa", lambda doi, email: None)
    tried = []
    monkeypatch.setattr(acquire, "_libkey_fetch",
                        lambda session, doi: tried.append("libkey") or None)
    monkeypatch.setattr(acquire, "_heinonline_fetch",
                        lambda session, cite: tried.append("hein") or b"%PDF-1.4 h")
    base = {"doi": "10.1/x", "legal_cite": "42 Duke L.J. 557"}
    r = acquire.acquire_work("k1", dict(base), {"pdf_folder": None}, FakeSession())
    assert r["status"] == "heinonline" and tried == ["libkey", "hein"]
    tried.clear()
    r = acquire.acquire_work("k2", dict(base, type="article"),
                             {"pdf_folder": None}, FakeSession())
    assert r["status"] == "heinonline" and tried == ["libkey", "hein"]


# --- cmd_acquire / cmd_extract ---

WORKS = {
    "kaplow1992rules": {"title": "Rules Versus Standards", "authors": "Louis Kaplow",
                        "year": "1992", "journal": "Duke Law Journal", "doi": "10.1/x",
                        "legal_cite": "42 Duke L.J. 557", "start_page": None, "end_page": None},
    "easterbrook1984limits": {"title": "The Limits of Antitrust", "authors": "Frank Easterbrook",
                              "year": "1984", "journal": "Texas Law Review", "doi": None,
                              "legal_cite": "63 Tex. L. Rev. 1", "start_page": None,
                              "end_page": None},
}


def setup_run(tmp_path, works=None):
    """Build the placement/pincite dir a `collect` run would have left behind."""
    tex = tmp_path / "ms_cited.tex"
    tex.write_text("x\n", encoding="utf-8")
    pdir = tmp_path / "placement" / "pincite"
    pdir.mkdir(parents=True)
    (pdir / "works.json").write_text(json.dumps(works if works is not None else WORKS),
                                     encoding="utf-8")
    cfg = {"output_tex": str(tex), "citation_style": "bluebook", "pdf_folder": None}
    return cfg, pdir


def test_cmd_acquire_writes_checkpoint_and_enriches_works(tmp_path, monkeypatch):
    from pincite import proxy_session, stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = setup_run(tmp_path)
    FakeSession.instances.clear()
    monkeypatch.setattr(proxy_session, "ProxySession", FakeSession)
    monkeypatch.setattr(acquire, "crossref_pages", lambda doi: (557, 629))
    seen = []

    def fake_acquire_work(key, work, cfg_, session):
        seen.append((key, work["start_page"], work["end_page"], session))
        ok = key.startswith("kaplow")
        return {"status": "oa" if ok else "unacquired",
                "pdf": str(tmp_path / "cache" / "fulltext" / key / "article.pdf") if ok else None,
                "reason": None if ok else "no DOI, no OA hit"}

    monkeypatch.setattr(acquire, "acquire_work", fake_acquire_work)
    assert stages.cmd_acquire(cfg, headed=False) == 0

    acq = json.loads((pdir / "acquisition.json").read_text(encoding="utf-8"))
    assert acq["kaplow1992rules"]["status"] == "oa"
    assert acq["easterbrook1984limits"]["status"] == "unacquired"
    works = json.loads((pdir / "works.json").read_text(encoding="utf-8"))
    # DOI-bearing work takes its span from CrossRef ...
    assert (works["kaplow1992rules"]["start_page"], works["kaplow1992rules"]["end_page"]) == (557, 629)
    # ... a no-DOI law review falls back to the legal cite's start page.
    assert works["easterbrook1984limits"]["start_page"] == 1
    assert [s[0] for s in seen] == ["kaplow1992rules", "easterbrook1984limits"]
    assert seen[0][1] == 557  # enrichment happens before the fetch
    session = FakeSession.instances[-1]
    assert session.started and session.closed and session.headed is False


def test_cmd_acquire_resume_skips_prior_successes(tmp_path, monkeypatch):
    from pincite import proxy_session, stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = setup_run(tmp_path)
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "oa", "pdf": "a.pdf", "reason": None},
        "easterbrook1984limits": {"status": "unacquired", "pdf": None, "reason": "first pass"},
    }), encoding="utf-8")
    FakeSession.instances.clear()
    monkeypatch.setattr(proxy_session, "ProxySession", FakeSession)
    monkeypatch.setattr(acquire, "crossref_pages", lambda doi: (557, 629))
    seen = []
    monkeypatch.setattr(acquire, "acquire_work",
                        lambda key, work, cfg_, session: seen.append(key) or
                        {"status": "heinonline", "pdf": "b.pdf", "reason": None})
    assert stages.cmd_acquire(cfg, headed=True) == 0
    assert seen == ["easterbrook1984limits"]  # the prior success is untouched
    acq = json.loads((pdir / "acquisition.json").read_text(encoding="utf-8"))
    assert acq["kaplow1992rules"]["pdf"] == "a.pdf"
    assert acq["easterbrook1984limits"]["status"] == "heinonline"
    assert FakeSession.instances[-1].headed is True


def test_cmd_acquire_no_browser_when_everything_cached(tmp_path, monkeypatch):
    from pincite import proxy_session, stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = setup_run(tmp_path)
    for key, work in WORKS.items():
        d = tmp_path / "cache" / "fulltext" / key
        d.mkdir(parents=True)
        (d / "article.pdf").write_bytes(b"%PDF-1.4 x")
        # a cached PDF only counts as cached with the meta that identifies it
        (d / "meta.json").write_text(json.dumps({"title": work["title"],
                                                 "doi": work["doi"]}), encoding="utf-8")

    def boom(*a, **k):
        raise AssertionError("browser must not start when every work is cached")

    monkeypatch.setattr(proxy_session, "ProxySession", boom)
    monkeypatch.setattr(acquire, "crossref_pages", lambda doi: (557, 629))
    assert stages.cmd_acquire(cfg, headed=False) == 0
    acq = json.loads((pdir / "acquisition.json").read_text(encoding="utf-8"))
    assert {a["status"] for a in acq.values()} == {"cached"}


# the raw shape a builder hands back — unstamped: the version and source
# signature are extract's to write, onto a COPY, so a fixture this dict is
# planted from never picks up another test's provenance (r2-5)
PM = {"verified": True, "reason": "ok", "cover_pages": 1, "start_page": 557,
      "no_text_pages": [], "pages": [{"pdf_page": 1, "printed_page": 557, "text": "t"}]}


def test_cmd_extract_writes_pages_json(tmp_path, monkeypatch):
    from pincite import page_map, stages
    from pincite.page_map import PAGE_MAP_VERSION
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = setup_run(tmp_path)
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 x")  # a map needs its artifact
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "oa", "pdf": str(tmp_path / "a.pdf"), "reason": None},
        "easterbrook1984limits": {"status": "unacquired", "pdf": None, "reason": "n/a"},
    }), encoding="utf-8")
    seen = []
    monkeypatch.setattr(page_map, "build_page_map",
                        lambda pdf, start, end, hints=None: seen.append((pdf, start, end)) or PM)
    assert stages.cmd_extract(cfg) == 0
    out = tmp_path / "cache" / "fulltext" / "kaplow1992rules" / "pages.json"
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["verified"] is True
    assert not (tmp_path / "cache" / "fulltext" / "easterbrook1984limits").exists()
    # extract derives the start page from the legal cite itself, so a
    # works.json regenerated by a re-collect cannot unanchor the map
    assert seen == [(str(tmp_path / "a.pdf"), 557, None)]
    # the map is stamped with the logic that built it and the inputs it was
    # built from (r2-5) — on a copy, leaving the builder's own dict alone
    assert written["map_version"] == PAGE_MAP_VERSION
    assert written["src_sig"] == stages._src_sig(str(tmp_path / "a.pdf"), 557, None)
    assert "map_version" not in PM and "src_sig" not in PM


def test_cmd_extract_resume_skips_existing_page_map(tmp_path, monkeypatch):
    from pincite import page_map, stages
    from pincite.page_map import PAGE_MAP_VERSION
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = setup_run(tmp_path)
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 x")  # a map needs its artifact
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "oa", "pdf": str(tmp_path / "a.pdf"), "reason": None},
    }), encoding="utf-8")
    d = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    d.mkdir(parents=True)
    # version-current AND signature-current: the map matches both the logic
    # that would rebuild it and the artifact and page range it was built from
    cached = dict(PM, map_version=PAGE_MAP_VERSION,
                  src_sig=stages._src_sig(str(tmp_path / "a.pdf"), 557, None))
    (d / "pages.json").write_text(json.dumps(cached), encoding="utf-8")

    def boom(*a, **k):
        raise AssertionError("existing page map must not be rebuilt")

    monkeypatch.setattr(page_map, "build_page_map", boom)
    assert stages.cmd_extract(cfg) == 0
    assert json.loads((d / "pages.json").read_text(encoding="utf-8")) == cached


def test_cmd_extract_passes_over_a_row_whose_work_is_gone(tmp_path, monkeypatch):
    # a re-collect that dropped a citation regenerates works.json without its
    # work while acquisition.json still carries the row. The work's metadata is
    # what a map is built and re-verified against (r2-5), so with no work there
    # is nothing to build — and no target can reference it either
    from pincite import page_map, stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = setup_run(tmp_path, {})
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 x")
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "oa", "pdf": str(tmp_path / "a.pdf"),
                            "reason": None},
    }), encoding="utf-8")

    def boom(*a, **k):
        raise AssertionError("no map can be built for a work that is gone")

    monkeypatch.setattr(page_map, "build_page_map", boom)
    assert stages.cmd_extract(cfg) == 0
    assert not (tmp_path / "cache" / "fulltext" / "kaplow1992rules").exists()


def test_cmd_extract_rebuilds_when_the_source_pdf_was_replaced(tmp_path, monkeypatch):
    # a version-current map is only as good as the artifact it was built from:
    # the live run replaced one article.pdf in place under an unchanged cite
    # key, and the stale map stayed in force (r2-5)
    from pincite import page_map, stages
    from pincite.page_map import PAGE_MAP_VERSION
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = setup_run(tmp_path)
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4 work A")
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "oa", "pdf": str(pdf), "reason": None},
    }), encoding="utf-8")
    d = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    d.mkdir(parents=True)
    (d / "pages.json").write_text(json.dumps(dict(
        PM, reason="work A's map", map_version=PAGE_MAP_VERSION,
        src_sig=stages._src_sig(str(pdf), 557, None))), encoding="utf-8")
    pdf.write_bytes(b"%PDF-1.4 work B, an entirely different article")

    monkeypatch.setattr(page_map, "build_page_map",
                        lambda p, start, end, hints=None: dict(PM, reason="work B's map"))
    assert stages.cmd_extract(cfg) == 0
    written = json.loads((d / "pages.json").read_text(encoding="utf-8"))
    assert written["reason"] == "work B's map"
    assert written["src_sig"] == stages._src_sig(str(pdf), 557, None)


def test_cmd_extract_rebuilds_when_the_page_range_changed(tmp_path, monkeypatch):
    # the artifact is untouched but the map's OTHER input moved: the start page
    # is the offset the map is nothing but, so a map built against a different
    # anchor prints numbers this run's metadata contradicts (r2-5)
    from pincite import page_map, stages
    from pincite.page_map import PAGE_MAP_VERSION
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = setup_run(tmp_path)
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4 x")
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "oa", "pdf": str(pdf), "reason": None},
    }), encoding="utf-8")
    d = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    d.mkdir(parents=True)
    (d / "pages.json").write_text(json.dumps(dict(
        PM, reason="the map from the old cite", map_version=PAGE_MAP_VERSION,
        # built when the collected cite read "... 1", not "42 Duke L.J. 557"
        src_sig=stages._src_sig(str(pdf), 1, None))), encoding="utf-8")

    seen = []
    monkeypatch.setattr(page_map, "build_page_map",
                        lambda p, start, end, hints=None: seen.append((p, start, end))
                        or dict(PM, reason="rebuilt at 557"))
    assert stages.cmd_extract(cfg) == 0
    assert seen == [(str(pdf), 557, None)]
    assert json.loads((d / "pages.json").read_text(encoding="utf-8"))["reason"] \
        == "rebuilt at 557"


def test_a_replaced_pdf_makes_extract_rebuild_the_page_map(tmp_path, monkeypatch):
    # the two halves compose: extract skips an existing map, so the save is
    # what has to clear it — otherwise work B is pincited from work A's folios
    from pincite import page_map, stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    key = "kaplow1992rules"
    cfg, pdir = setup_run(tmp_path, {key: dict(WORKS[key])})
    d = tmp_path / "cache" / "fulltext" / key
    d.mkdir(parents=True)
    (d / "article.pdf").write_bytes(b"%PDF-1.4 work A")
    (d / "pages.json").write_text(json.dumps(dict(PM, reason="work A's map")),
                                  encoding="utf-8")
    acquire._save(key, b"%PDF-1.4 work B", WORKS[key])
    (pdir / "acquisition.json").write_text(json.dumps(
        {key: {"status": "oa", "pdf": str(d / "article.pdf"), "reason": None}}),
        encoding="utf-8")
    monkeypatch.setattr(page_map, "build_page_map",
                        lambda pdf, start, end, hints=None: dict(PM, reason="work B's map"))
    assert stages.cmd_extract(cfg) == 0
    assert json.loads((d / "pages.json").read_text(encoding="utf-8"))["reason"] \
        == "work B's map"


# --- best-candidate selection (identity is not enough: the top search result
# --- is often a caption/summary stub — live 2026-08-30, Wikisource's Revlon) --


def _stub_html(n=20, caption="Salomon v A Salomon & Co Ltd", cite="[1897] AC 22"):
    filler = "The Court of Appeal's reasoning is summarised for the reader. " * n
    return (f"<html><body><h1>{caption}</h1><p>{cite} (HL)</p>"
            f"<p>{filler}</p></body></html>").encode()


def test_looks_mappable_thresholds():
    paras = "\n".join(f"[{i}] Text of the paragraph." for i in range(1, 11))
    assert acquire._looks_mappable(paras)
    assert not acquire._looks_mappable("\n".join(f"[{i}] Text." for i in range(1, 5)))
    assert acquire._looks_mappable("before *174 mid *175 more *176 after")
    assert not acquire._looks_mappable("one *174 only")


def test_case_search_prefers_a_mappable_candidate_over_a_stub(tmp_path, monkeypatch):
    fetched = []
    r = _case_run(tmp_path, monkeypatch, [MISS, HIT],
                  {MISS: _stub_html(), HIT: _judgment_html()}, fetched=fetched)
    assert r["status"] == "case-web" and fetched == [MISS, HIT]
    assert json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))["source_url"] == HIT


def test_case_search_stops_at_the_first_mappable_candidate(tmp_path, monkeypatch):
    fetched = []
    r = _case_run(tmp_path, monkeypatch, [HIT, MISS],
                  {HIT: _judgment_html(), MISS: _stub_html()}, fetched=fetched)
    assert r["status"] == "case-web" and fetched == [HIT]


def test_case_search_falls_back_to_the_longest_identity_stub(tmp_path, monkeypatch):
    r = _case_run(tmp_path, monkeypatch, [MISS, HIT],
                  {MISS: _stub_html(n=60), HIT: _stub_html(n=20)})
    assert r["status"] == "case-web"
    op = json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))
    assert op["source_url"] == MISS


def test_case_search_prefers_mappable_html_over_a_pdf(tmp_path, monkeypatch):
    # a PDF's text layer can be scrambled beyond quote re-finding (live
    # 2026-08-30: the Revlon A.2d PDF); mappable text is what the pipeline eats
    r = _case_run(tmp_path, monkeypatch, [PDF_URL, HIT],
                  {PDF_URL: _judgment_pdf(), HIT: _judgment_html()})
    assert r["status"] == "case-web" and r["pdf"] is None
    assert json.loads(Path(r["opinion"]).read_text(encoding="utf-8"))["source_url"] == HIT


def test_case_search_prefers_a_pdf_over_a_stub(tmp_path, monkeypatch):
    r = _case_run(tmp_path, monkeypatch, [MISS, PDF_URL],
                  {MISS: _stub_html(), PDF_URL: _judgment_pdf()})
    assert r["status"] == "case-web" and r["opinion"] is None
    assert Path(r["pdf"]).name == "article.pdf"


# --- operator map hints (Lane-1 fix wave, 2026-08-31) ------------------------
# map_hints.json is operator-owned: collect, acquire and extract never write
# it. It carries what no detector can read off the artifact — how many cover
# sheets a repository bolted on, where a work really ends — so it is an INPUT
# to the map exactly as the PDF and the page range are, and belongs in the
# cache signature for the same reason (r2-5).


def _hints_run(tmp_path, hints, works=None):
    # a REAL (empty) PDF: _preflight_hints opens cover-hinted PDFs to judge
    # the hint against the page count, and refuses unreadable ones (r2-m1)
    import fitz
    cfg, pdir = setup_run(tmp_path, works)
    doc = fitz.open()
    for _ in range(6):
        doc.new_page()
    doc.save(str(tmp_path / "a.pdf"))
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "oa", "pdf": str(tmp_path / "a.pdf"),
                            "reason": None},
    }), encoding="utf-8")
    (pdir / "map_hints.json").write_text(json.dumps(hints), encoding="utf-8")
    return cfg, pdir


def test_cmd_extract_passes_operator_hints_to_the_builder(tmp_path, monkeypatch):
    from pincite import page_map, stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = _hints_run(tmp_path, {"kaplow1992rules": {"cover_pages": 2,
                                                          "end_page": 629}})
    seen = []
    monkeypatch.setattr(page_map, "build_page_map",
                        lambda pdf, start, end, hints=None:
                        seen.append((start, end, hints)) or PM)
    assert stages.cmd_extract(cfg) == 0
    # the end-page hint reaches the builder AND the metadata slot the offset
    # model is judged against, so the two can never disagree
    assert seen == [(557, 629, {"cover_pages": 2, "end_page": 629})]


def test_cmd_extract_rebuilds_when_the_hints_changed(tmp_path, monkeypatch):
    # a hint moves printed numbers exactly as the page range does, so a map
    # built under different hints is not resume-safe however current its
    # version and however untouched its PDF
    from pincite import page_map, stages
    from pincite.page_map import PAGE_MAP_VERSION
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = _hints_run(tmp_path, {"kaplow1992rules": {"cover_pages": 2}})
    d = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    d.mkdir(parents=True)
    (d / "pages.json").write_text(json.dumps(dict(
        PM, reason="the map from cover_pages=1", map_version=PAGE_MAP_VERSION,
        src_sig=stages._src_sig(str(tmp_path / "a.pdf"), 557, None,
                                {"cover_pages": 1}))), encoding="utf-8")
    monkeypatch.setattr(page_map, "build_page_map",
                        lambda pdf, start, end, hints=None:
                        dict(PM, reason="rebuilt at cover_pages=2"))
    assert stages.cmd_extract(cfg) == 0
    written = json.loads((d / "pages.json").read_text(encoding="utf-8"))
    assert written["reason"] == "rebuilt at cover_pages=2"
    assert written["src_sig"] == stages._src_sig(str(tmp_path / "a.pdf"), 557, None,
                                                 {"cover_pages": 2})


def test_cmd_extract_keeps_a_map_whose_hints_are_unchanged(tmp_path, monkeypatch):
    from pincite import page_map, stages
    from pincite.page_map import PAGE_MAP_VERSION
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = _hints_run(tmp_path, {"kaplow1992rules": {"cover_pages": 2}})
    d = tmp_path / "cache" / "fulltext" / "kaplow1992rules"
    d.mkdir(parents=True)
    cached = dict(PM, map_version=PAGE_MAP_VERSION,
                  src_sig=stages._src_sig(str(tmp_path / "a.pdf"), 557, None,
                                          {"cover_pages": 2}))
    (d / "pages.json").write_text(json.dumps(cached), encoding="utf-8")

    def boom(*a, **k):
        raise AssertionError("a map built under these very hints is resume-safe")

    monkeypatch.setattr(page_map, "build_page_map", boom)
    assert stages.cmd_extract(cfg) == 0
    assert json.loads((d / "pages.json").read_text(encoding="utf-8")) == cached


def test_a_work_without_hints_signs_as_before(tmp_path, monkeypatch):
    # the hints slot must not invalidate every cached map on works nobody
    # hinted: no hints and no hints file sign identically
    from pincite import stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 x")
    p = str(tmp_path / "a.pdf")
    assert stages._src_sig(p, 557, None) == stages._src_sig(p, 557, None, {})
    assert stages._src_sig(p, 557, None) != stages._src_sig(p, 557, None,
                                                            {"cover_pages": 1})


def test_cmd_extract_refuses_an_unknown_hint_key(tmp_path, monkeypatch):
    from pincite import stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = _hints_run(tmp_path, {"kaplow1992rules": {"cover_page": 1}})
    with pytest.raises(ValueError) as e:
        stages.cmd_extract(cfg)
    assert "cover_page" in str(e.value) and "kaplow1992rules" in str(e.value)


def test_cmd_extract_refuses_a_hint_for_a_work_that_does_not_exist(tmp_path, monkeypatch):
    # a mistyped cite key would silently leave the work unhinted, and an
    # unhinted work here is one with a WRONG printed number
    from pincite import stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = _hints_run(tmp_path, {"kaplow1992rule": {"cover_pages": 1}})
    with pytest.raises(ValueError) as e:
        stages.cmd_extract(cfg)
    assert "kaplow1992rule" in str(e.value)


def test_cmd_extract_refuses_hints_on_a_case_backed_work(tmp_path, monkeypatch):
    # a case map is built from the opinion's star pagination, which has no
    # cover sheets and no end sheet: a hint there would be silently inert
    from pincite import stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    cfg, pdir = setup_run(tmp_path)
    op = tmp_path / "opinion.json"
    op.write_text(json.dumps({"content": "*557 text", "fmt": "text"}),
                  encoding="utf-8")
    (pdir / "acquisition.json").write_text(json.dumps({
        "kaplow1992rules": {"status": "oa", "opinion": str(op), "reason": None},
    }), encoding="utf-8")
    (pdir / "map_hints.json").write_text(
        json.dumps({"kaplow1992rules": {"cover_pages": 1}}), encoding="utf-8")
    with pytest.raises(ValueError) as e:
        stages.cmd_extract(cfg)
    assert "kaplow1992rules" in str(e.value)


def test_cmd_extract_refuses_an_end_page_hint_with_no_start_page(tmp_path, monkeypatch):
    # a work with no start page is mapped from its own folios, where nothing
    # checks a span: the end page would be inert, and an inert hint leaves the
    # very map the operator was correcting in force
    from pincite import stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    works = {"wp": {"title": "A working paper", "authors": "X", "year": "2025",
                    "journal": "", "doi": None, "legal_cite": None,
                    "start_page": None, "end_page": None}}
    cfg, pdir = setup_run(tmp_path, works)
    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4 x")
    (pdir / "acquisition.json").write_text(json.dumps({
        "wp": {"status": "oa", "pdf": str(tmp_path / "a.pdf"), "reason": None}}),
        encoding="utf-8")
    (pdir / "map_hints.json").write_text(json.dumps({"wp": {"end_page": 26}}),
                                         encoding="utf-8")
    with pytest.raises(ValueError) as e:
        stages.cmd_extract(cfg)
    assert "end_page" in str(e.value)


def test_cmd_extract_passes_hints_to_the_book_builder(tmp_path, monkeypatch):
    from pincite import page_map, stages
    monkeypatch.setenv("CITE_PLACEMENT_CACHE_ROOT", str(tmp_path / "cache"))
    works = {"bainbridge": {"title": "SB21", "authors": "S", "year": "2025",
                            "journal": "", "doi": None, "legal_cite": None,
                            "start_page": None, "end_page": None}}
    cfg, pdir = setup_run(tmp_path, works)
    # a REAL PDF: the hint preflight opens cover-hinted PDFs (r2-m1)
    import fitz
    doc = fitz.open()
    for _ in range(6):
        doc.new_page()
    doc.save(str(tmp_path / "a.pdf"))
    (pdir / "acquisition.json").write_text(json.dumps({
        "bainbridge": {"status": "oa", "pdf": str(tmp_path / "a.pdf"),
                       "reason": None}}), encoding="utf-8")
    (pdir / "map_hints.json").write_text(
        json.dumps({"bainbridge": {"cover_pages": 1}}), encoding="utf-8")
    seen = []
    monkeypatch.setattr(page_map, "build_book_page_map",
                        lambda pdf, positional_ok=False, hints=None:
                        seen.append((positional_ok, hints)) or dict(PM, start_page=None))
    assert stages.cmd_extract(cfg) == 0
    assert seen == [(True, {"cover_pages": 1})]
