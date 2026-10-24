import pytest

from ziro.plugins.cc_settings import CCSettings, marketplace_allowed

GH = {"name": "tools", "source": "github", "repo": "acme/tools"}
NOT_LISTED = 'Marketplace "tools" is not in the allowed marketplace list'
BLOCKED = 'Marketplace "tools" is blocked by enterprise policy'


def _strict(*entries):
    return CCSettings(strict_known_marketplaces=tuple(entries))


def _blocked(*entries):
    return CCSettings(blocked_marketplaces=tuple(entries))


def test_unset_allows_everything():
    assert marketplace_allowed(GH, CCSettings()) == (True, "")


def test_exact_github_entry():
    s = _strict({"source": "github", "repo": "acme/tools"})
    assert marketplace_allowed(GH, s) == (True, "")
    assert marketplace_allowed({**GH, "repo": "acme/other"}, s) == (False, NOT_LISTED)


def test_ref_and_path_must_match_or_be_absent_on_both():
    s = _strict({"source": "github", "repo": "acme/tools", "ref": "v1"})
    assert marketplace_allowed(GH, s)[0] is False
    assert marketplace_allowed({**GH, "ref": "v1"}, s) == (True, "")
    assert marketplace_allowed({**GH, "ref": "v2"}, s)[0] is False
    bare = _strict({"source": "github", "repo": "acme/tools"})
    assert marketplace_allowed({**GH, "ref": "v1"}, bare)[0] is False
    assert marketplace_allowed({**GH, "path": "sub"}, bare)[0] is False
    pinned = _strict({"source": "github", "repo": "acme/tools", "path": "sub"})
    assert marketplace_allowed({**GH, "path": "sub"}, pinned)[0] is True
    assert marketplace_allowed(GH, pinned)[0] is False


def test_owner_wildcard():
    s = _strict({"source": "github", "repo": "acme/*"})
    assert marketplace_allowed({**GH, "repo": "acme/anything"}, s)[0] is True
    assert marketplace_allowed({**GH, "repo": "evil/tools"}, s)[0] is False
    # no prefix confusion: owner "acme" must not admit owner "acme-evil"
    assert marketplace_allowed({**GH, "repo": "acme-evil/tools"}, s)[0] is False
    # owner match is case-insensitive, as GitHub owners are
    assert marketplace_allowed({**GH, "repo": "ACME/tools"}, s)[0] is True


def test_exact_entries_are_not_canonicalized():
    s = _strict({"source": "git", "url": "https://github.com/acme/tools.git"})
    src = {"name": "t", "source": "git", "url": "https://github.com/acme/tools.git"}
    assert marketplace_allowed(src, s)[0] is True
    assert marketplace_allowed({**src, "url": "https://github.com/acme/tools"}, s)[0] is False
    # kind must match too: a github source is not a git entry
    assert marketplace_allowed(GH, s)[0] is False
    assert marketplace_allowed({**src, "source": "url"}, s)[0] is False


def test_host_pattern_and_bad_regex():
    s = _strict({"source": "hostPattern", "hostPattern": r"^git\.corp\.example$"})
    corp = {"name": "c", "source": "git", "url": "https://git.corp.example/a/b.git"}
    assert marketplace_allowed(corp, s)[0]
    assert marketplace_allowed({**corp, "url": "https://git.corp.example.evil.io/a"}, s)[0] is False
    bad = _strict({"source": "hostPattern", "hostPattern": "("})
    assert marketplace_allowed({"name": "c", "source": "git", "url": "https://x.example/a"}, bad)[0] is False


def test_host_pattern_never_matches_a_local_source():
    s = _strict({"source": "hostPattern", "hostPattern": ".*"})
    assert marketplace_allowed({"name": "d", "source": "directory", "path": "/x"}, s)[0] is False


def test_path_pattern_and_exact_directory():
    s = _strict({"source": "pathPattern", "pathPattern": r"^/opt/markets/"},
                {"source": "file", "path": "/srv/m.json"})
    assert marketplace_allowed({"name": "d", "source": "directory", "path": "/opt/markets/x"}, s)[0]
    assert marketplace_allowed({"name": "f", "source": "file", "path": "/srv/m.json"}, s)[0]
    assert marketplace_allowed({"name": "f", "source": "file", "path": "/srv/other.json"}, s)[0] is False
    # pathPattern is for local sources only
    assert marketplace_allowed({"name": "g", "source": "git", "url": "https://x.io/opt/markets/a"}, s)[0] is False
    # file and directory are different kinds
    assert marketplace_allowed({"name": "f", "source": "directory", "path": "/srv/m.json"}, s)[0] is False


def test_skills_dir_entry():
    s = _strict({"source": "skills-dir"})
    assert marketplace_allowed({"name": "sd", "source": "skills-dir"}, s) == (True, "")
    assert marketplace_allowed(GH, s)[0] is False
    assert marketplace_allowed({"name": "sd", "source": "skills-dir"}, _strict({"source": "github", "repo": "a/b"}))[0] is False


def test_empty_strict_list_refuses_all():
    assert marketplace_allowed(GH, _strict()) == (False, NOT_LISTED)


def test_blocklist_first_and_canonical():
    s = CCSettings(strict_known_marketplaces=({"source": "git", "url": "git@github.com:Acme/Tools.git"},),
                   blocked_marketplaces=({"source": "github", "repo": "acme/tools"},))
    src = {"name": "t", "source": "git", "url": "git@github.com:Acme/Tools.git"}
    assert marketplace_allowed(src, s) == (False, 'Marketplace "t" is blocked by enterprise policy')


@pytest.mark.parametrize("url", [
    "git@github.com:acme/tools.git", "ssh://git@github.com/acme/tools", "git://github.com/acme/tools.git/",
    "http://www.github.com/ACME/Tools", "https://user:tok@github.com/acme/tools.git",
])
def test_blocklist_canonical_forms(url):
    assert marketplace_allowed({"name": "tools", "source": "git", "url": url}, _blocked({"source": "github", "repo": "acme/tools"})) == (False, BLOCKED)


def test_blocklist_does_not_overblock():
    b = _blocked({"source": "github", "repo": "acme/tools"})
    assert marketplace_allowed({**GH, "repo": "acme/other"}, b) == (True, "")
    assert marketplace_allowed({"name": "tools", "source": "git", "url": "https://github.com/acme/tools-evil"}, b)[0] is True
    # an entry that pins no ref blocks every ref; a pinned entry blocks only that ref
    assert marketplace_allowed({**GH, "ref": "v1"}, b)[0] is False
    pinned = _blocked({"source": "github", "repo": "acme/tools", "ref": "v1"})
    assert marketplace_allowed({**GH, "ref": "v1"}, pinned)[0] is False
    assert marketplace_allowed({**GH, "ref": "v2"}, pinned)[0] is True
    assert marketplace_allowed(GH, pinned)[0] is True


def test_blocklist_patterns_and_local_kinds():
    b = _blocked({"source": "hostPattern", "hostPattern": r"evil\.io$"}, {"source": "pathPattern", "pathPattern": "^/tmp/"},
                 {"source": "skills-dir"}, {"source": "github", "repo": "bad/*"})
    assert marketplace_allowed({"name": "e", "source": "url", "url": "https://x.evil.io/m.json"}, b)[0] is False
    assert marketplace_allowed({"name": "e", "source": "directory", "path": "/tmp/m"}, b)[0] is False
    assert marketplace_allowed({"name": "e", "source": "skills-dir"}, b)[0] is False
    assert marketplace_allowed({**GH, "repo": "bad/x"}, b)[0] is False
    assert marketplace_allowed(GH, b)[0] is True


def test_name_falls_back_to_locator():
    ok, msg = marketplace_allowed({"source": "github", "repo": "x/y"}, _strict())
    assert msg == 'Marketplace "x/y" is not in the allowed marketplace list'
    assert marketplace_allowed({"source": "file", "path": "/p"}, _strict())[1] == 'Marketplace "/p" is not in the allowed marketplace list'


def test_name_is_sanitised_in_the_message():
    msg = marketplace_allowed({**GH, "name": "a\x1b[31mb‮"}, _strict())[1]
    assert "\x1b" not in msg and "‮" not in msg


# ---- fail closed -----------------------------------------------------------------


@pytest.mark.parametrize("entry", [
    {"source": "github", "repo": 5}, {"source": "github"}, {"source": "git", "url": None},
    {"source": "file", "path": ["x"]}, {"source": "hostPattern", "hostPattern": "("},
    {"source": "hostPattern"}, {"source": "pathPattern", "pathPattern": 3},
    {"source": "github", "repo": "acme/tools", "ref": 1}, {"repo": "acme/tools"}, {"source": 7},
    {"source": "hostPattern", "hostPattern": "x" * 500},
])
def test_malformed_blocklist_entry_blocks(entry):
    assert marketplace_allowed(GH, _blocked(entry)) == (False, BLOCKED)


@pytest.mark.parametrize("entry", [
    {"source": "github", "repo": 5}, {"source": "github"}, {"source": "hostPattern", "hostPattern": "("},
    {"source": "pathPattern", "pathPattern": 3}, {"source": "npm", "package": "x"}, {},
])
def test_malformed_allowlist_entry_allows_nothing(entry):
    assert marketplace_allowed(GH, _strict(entry)) == (False, NOT_LISTED)
    # a good entry beside the bad one still works
    assert marketplace_allowed(GH, _strict(entry, {"source": "github", "repo": "acme/tools"})) == (True, "")


def test_unknown_blocklist_kind_is_ignored():
    # a future CC kind cannot match any source Ziro knows, so it must not block everything
    assert marketplace_allowed(GH, _blocked({"source": "npm", "package": "x"})) == (True, "")


@pytest.mark.parametrize("source", [
    {"name": "tools", "source": "github", "repo": 5}, {"name": "tools", "source": "github"},
    {"name": "tools", "source": "git", "url": ["x"]}, {"name": "tools", "source": "npm"},
    {"name": "tools", "source": "directory"}, {"name": "tools"}, {"name": "tools", "source": "github", "repo": "a/b", "ref": 3},
])
def test_malformed_source_is_refused_when_a_policy_is_set(source):
    assert marketplace_allowed(source, _blocked({"source": "github", "repo": "x/y"}))[0] is False
    assert marketplace_allowed(source, _strict({"source": "github", "repo": "x/y"}))[0] is False
    assert marketplace_allowed(source, CCSettings()) == (True, "")


def test_redos_pattern_is_bounded_and_fails_closed():
    import time

    evil = r"^(a|aa)+$"
    src = {"name": "tools", "source": "git", "url": "https://" + "a" * 40 + "!.example/x"}
    t = time.monotonic()
    blocked = marketplace_allowed(src, _blocked({"source": "hostPattern", "hostPattern": evil}))
    allowed = marketplace_allowed(src, _strict({"source": "hostPattern", "hostPattern": evil}))
    assert time.monotonic() - t < 2
    assert blocked == (False, BLOCKED)  # a pattern that cannot be evaluated blocks
    assert allowed == (False, NOT_LISTED)  # and admits nothing


def test_huge_value_does_not_raise():
    src = {"name": "tools", "source": "directory", "path": "/" + "a" * 100_000}
    assert marketplace_allowed(src, _blocked({"source": "pathPattern", "pathPattern": "^/b"}))[0] is False
    assert marketplace_allowed(src, _strict({"source": "pathPattern", "pathPattern": "^/a"}))[0] is False


def test_never_raises_on_garbage_policy():
    s = CCSettings(strict_known_marketplaces=(object(),), blocked_marketplaces=(None,))  # type: ignore[arg-type]
    assert marketplace_allowed(GH, s)[0] is False


# ---- canonicalisation: equivalent or hostile forms must not evade a block or slip past an allowlist ----

_HOST_ALLOW = _strict({"source": "hostPattern", "hostPattern": r"^git\.corp\.example$"})
_OWNER_ALLOW = _strict({"source": "github", "repo": "acme/*"})
_BLOCK_EVIL = _blocked({"source": "github", "repo": "evil/x"})


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example#@git.corp.example/r",
        "https://evil.example?@git.corp.example/r",
        "https://evil.example\\@git.corp.example/r",
        "https://evil.example/x#@git.corp.example/r",
    ],
)
def test_userinfo_lookalike_in_fragment_or_query_does_not_pass_host_allowlist(url):
    assert marketplace_allowed({"name": "tools", "source": "git", "url": url}, _HOST_ALLOW)[0] is False


def test_real_userinfo_is_dropped_for_host_matching():
    ok = {"name": "tools", "source": "git", "url": "https://user:pw@GIT.corp.example:8443/r.git"}
    assert marketplace_allowed(ok, _HOST_ALLOW) == (True, "")


def test_fragment_at_does_not_pass_owner_wildcard():
    src = {"name": "tools", "source": "git", "url": "https://evil.example#@github.com/acme/x"}
    assert marketplace_allowed(src, _OWNER_ALLOW)[0] is False


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com:443/evil/x",
        "https://github.com//evil/x",
        "https://github.com/evil/./x",
        "https://github.com/evil/x?a=1",
        "https://github.com/evil/x#f",
        "ssh://git@github.com:22/evil/x",
        "ssh://git@github.com:2222/evil/x.git/",
        "git@github.com:evil/x.git",
        "git@github.com:/evil/x",
        "HTTPS://WWW.GitHub.com/Evil/X/",
        "https://github.com/evil/x/",
    ],
)
def test_equivalent_forms_of_a_blocked_repo_stay_blocked(url):
    src = {"name": "tools", "source": "git", "url": url}
    assert marketplace_allowed(src, _BLOCK_EVIL)[0] is False


@pytest.mark.parametrize(
    "source",
    [
        {"source": "github", "repo": "acme/../evil/x"},
        {"source": "git", "url": "https://github.com/acme/../evil/x"},
        {"source": "git", "url": "https://github.com/acme/%2e%2e/evil/x"},
        {"source": "git", "url": "https://github.com/acme//x"},
    ],
)
def test_dotdot_and_empty_segments_are_refused(source):
    src = {"name": "tools", **source}
    assert marketplace_allowed(src, _OWNER_ALLOW) == (False, NOT_LISTED)
    assert marketplace_allowed(src, _blocked({"source": "github", "repo": "other/y"}))[0] is False


def test_owner_wildcard_compares_first_segment_exactly():
    assert marketplace_allowed({**GH, "repo": "acme/tools"}, _OWNER_ALLOW) == (True, "")
    assert marketplace_allowed({**GH, "repo": "acmecorp/tools"}, _OWNER_ALLOW)[0] is False
    assert marketplace_allowed({**GH, "source": "git", "url": "https://github.com/acme"}, _OWNER_ALLOW)[0] is False


def test_unparseable_urls_are_refused_not_raised():
    for url in ("https://[bad", "ftp://github.com/acme/x", "https:///acme/x", "https://github.com/acme/x\x00"):
        src = {"name": "tools", "source": "git", "url": url}
        assert marketplace_allowed(src, _OWNER_ALLOW)[0] is False
        assert marketplace_allowed(src, _blocked({"source": "github", "repo": "a/b"}))[0] is False


def test_malformed_blocklist_url_entry_blocks():
    entry = {"source": "git", "url": "https://github.com/a/../b"}
    assert marketplace_allowed(GH, _blocked(entry))[0] is False
