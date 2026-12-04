import os
import sys
from pathlib import Path

import pytest

from ghr_pypi import config
from ghr_pypi.config import Config, ConfigError, Filters, is_pattern, load


def write(tmp_path: Path, text: str) -> Path:
    cfg = tmp_path / "index.yml"
    cfg.write_text(text)
    return cfg


def test_load_full(tmp_path):
    (tmp_path / "tpl").mkdir()
    cfg = load(
        write(
            tmp_path,
            """
repositories:
  - bckohan/ghr-pypi
  - someorg/other-project
templates: ./tpl
title: My Package Index
url: https://example.github.io/idx/
""",
        )
    )
    assert cfg == Config(
        repositories=("bckohan/ghr-pypi", "someorg/other-project"),
        templates=(tmp_path / "tpl").resolve(),
        title="My Package Index",
        url="https://example.github.io/idx/",
    )


def test_load_minimal_defaults(tmp_path):
    cfg = load(write(tmp_path, "repositories: [a/b]\n"))
    assert cfg.repositories == ("a/b",)
    assert cfg.templates is None
    assert cfg.title == "Package index"
    assert cfg.url is None


def test_repositories_may_be_omitted(tmp_path):
    cfg = load(write(tmp_path, "title: Just a title\n"))
    assert cfg.repositories == ()
    assert cfg.title == "Just a title"


def test_repositories_explicit_null_treated_as_omitted(tmp_path):
    cfg = load(write(tmp_path, "repositories:\n"))
    assert cfg.repositories == ()


def test_templates_relative_to_config_dir(tmp_path, monkeypatch):
    (tmp_path / "tpl").mkdir()
    monkeypatch.chdir(tmp_path.parent)  # CWD != config dir
    cfg = load(write(tmp_path, "repositories: [a/b]\ntemplates: tpl\n"))
    assert cfg.templates == (tmp_path / "tpl").resolve()


@pytest.mark.parametrize(
    "text,match",
    [
        ("- just\n- a list\n", "top level must be a mapping"),
        ("repositories: [a/b]\nbogus: 1\n", "unknown key"),
        ("repositories: []\n", "'repositories' must be a non-empty list"),
        ("repositories: notalist\n", "'repositories' must be a non-empty list"),
        ("repositories: [noslash]\n", "is not OWNER/NAME"),
        ("repositories: [a/b/c]\n", "is not OWNER/NAME"),
        ("repositories: [/b]\n", "is not OWNER/NAME"),
        ("repositories: [123]\n", "is not OWNER/NAME"),
        ("repositories: [a/b, a/b]\n", "contains duplicates"),
        ("repositories: [A/b, a/b]\n", "contains duplicates"),
        ("repositories: [a/b]\ntemplates: 123\n", "'templates' must be a string path"),
        (
            "repositories: [a/b]\ntemplates: [a, b]\n",
            "'templates' must be a string path",
        ),
        (
            "repositories: [a/b]\ntemplates: ./missing\n",
            "templates directory not found",
        ),
        ("repositories: [a/b]\nurl: http://insecure.example\n", "'url' must be https"),
        ("repositories: [a/b]\nurl: true\n", "'url' must be a string"),
        ("repositories: [a/b]\ntitle: [not, a, string]\n", "'title' must be a string"),
        ("repositories: [a/b]\nurl: [::bad yaml::\n", "invalid YAML"),
        (
            "repositories: [a/b]\nmissing_digest: always\n",
            "must be one of download, no-fragment, omit",
        ),
        (
            "repositories: [a/b]\nmissing_digest: true\n",
            "'missing_digest' must be one of",
        ),
        ("repositories: [a/b]\nformats: []\n", "'formats' must be a non-empty list"),
        ("repositories: [a/b]\nformats: html\n", "'formats' must be a non-empty list"),
        (
            "repositories: [a/b]\nformats: [xml]\n",
            "'formats' entries must be html or json, got 'xml'",
        ),
        (
            "repositories: [a/b]\nformats: [html, html]\n",
            "'formats' contains duplicates",
        ),
        ("repositories: [a/b]\nmirror: maybe\n", "'mirror' must be true or false"),
        ("repositories: [a/b]\nmirror: 1\n", "'mirror' must be true or false"),
        ("repositories: [a/b]\nmetadata: maybe\n", "'metadata' must be true or false"),
        ("repositories: [a/b]\nmetadata: 1\n", "'metadata' must be true or false"),
        (
            "repositories: [a/b]\nmirror: true\nmissing_digest: download\n",
            "'missing_digest' has no effect when 'assets' is mirror",
        ),
        ("repositories: [a/b]\nyanked: [1.0.0]\n", "'yanked' must be a mapping"),
        ("repositories: [a/b]\nyanked: nope\n", "'yanked' must be a mapping"),
        (
            "repositories: [a/b]\nyanked:\n  1: {'1.0': true}\n",
            "'yanked' project keys must be strings, got 1",
        ),
        (
            "repositories: [a/b]\nyanked:\n  demo-lib: [1.0.0]\n",
            "'yanked.demo-lib' must be a mapping of version to reason",
        ),
        (
            "repositories: [a/b]\nyanked:\n  demo-lib: 1.0.0\n",
            "'yanked.demo-lib' must be a mapping of version to reason",
        ),
        (
            "repositories: [a/b]\nyanked:\n  demo-lib:\n    1.0: true\n",
            "'yanked.demo-lib' version keys must be quoted strings, got 1.0",
        ),
        (
            "repositories: [a/b]\nyanked:\n  demo-lib:\n    1: true\n",
            "'yanked.demo-lib' version keys must be quoted strings, got 1",
        ),
        (
            "repositories: [a/b]\nyanked:\n  demo-lib:\n    '1.0': false\n",
            "'yanked.demo-lib.1.0' is false; remove the entry to un-yank",
        ),
        (
            "repositories: [a/b]\nyanked:\n  demo-lib:\n    '1.0': ''\n",
            "'yanked.demo-lib.1.0' has an empty reason; use true for a yank",
        ),
        (
            "repositories: [a/b]\nyanked:\n  demo-lib:\n    '1.0': 3\n",
            "'yanked.demo-lib.1.0' must be a reason string or true",
        ),
        (
            "repositories: [a/b]\nyanked:\n  demo-lib:\n    '1.0': [why]\n",
            "'yanked.demo-lib.1.0' must be a reason string or true",
        ),
        (
            "repositories: [a/b]\nyanked:\n  demo-lib:\n    '1.0': a\n    '1.0.0': b\n",
            "'yanked.demo-lib' has two entries for version '1.0.0'",
        ),
        (
            "repositories: [a/b]\nyanked:\n"
            "  Demo_Lib:\n    '1.0': true\n  demo-lib:\n    '2.0': true\n",
            "'yanked' has two entries for project 'demo-lib'",
        ),
        ("repositories: [a/b]\nexclude: [1.0.0]\n", "'exclude' must be a mapping"),
        ("repositories: [a/b]\nexclude: nope\n", "'exclude' must be a mapping"),
        (
            "repositories: [a/b]\nexclude:\n  1: ['1.0']\n",
            "'exclude' project keys must be strings, got 1",
        ),
        (
            "repositories: [a/b]\nexclude:\n  demo-lib: '1.0'\n",
            "'exclude.demo-lib' must be a list of version strings",
        ),
        (
            "repositories: [a/b]\nexclude:\n  demo-lib: {'1.0': true}\n",
            "'exclude.demo-lib' must be a list of version strings",
        ),
        (
            "repositories: [a/b]\nexclude:\n  demo-lib: [1.0]\n",
            "'exclude.demo-lib' versions must be quoted strings, got 1.0",
        ),
        (
            "repositories: [a/b]\nexclude:\n  demo-lib: [true]\n",
            "'exclude.demo-lib' versions must be quoted strings, got True",
        ),
        (
            "repositories: [a/b]\nexclude:\n  demo-lib: ['1.0', '1.0.0']\n",
            "'exclude.demo-lib' has two entries for version '1.0.0'",
        ),
        (
            "repositories: [a/b]\nexclude:\n  Demo.Lib: ['1.0']\n  demo-lib: ['2.0']\n",
            "'exclude' has two entries for project 'demo-lib'",
        ),
    ],
)
def test_load_errors(tmp_path, text, match):
    with pytest.raises(ConfigError, match=match):
        load(write(tmp_path, text))


@pytest.mark.parametrize("value", ["download", "no-fragment", "omit"])
def test_missing_digest_values(tmp_path, value):
    cfg = load(write(tmp_path, f"repositories: [a/b]\nmissing_digest: {value}\n"))
    assert cfg.missing_digest == value


def test_missing_digest_default(tmp_path):
    assert load(write(tmp_path, "repositories: [a/b]\n")).missing_digest == "download"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("[html]", ("html",)),
        ("[json]", ("json",)),
        ("[html, json]", ("html", "json")),
        ("[json, html]", ("json", "html")),
    ],
)
def test_formats_values(tmp_path, value, expected):
    cfg = load(write(tmp_path, f"repositories: [a/b]\nformats: {value}\n"))
    assert cfg.formats == expected


def test_formats_default(tmp_path):
    assert load(write(tmp_path, "repositories: [a/b]\n")).formats == ("html", "json")


@pytest.mark.parametrize("value,expected", [("true", True), ("false", False)])
def test_metadata_values(tmp_path, value, expected):
    cfg = load(write(tmp_path, f"repositories: [a/b]\nmetadata: {value}\n"))
    assert cfg.metadata is expected


def test_metadata_default(tmp_path):
    assert load(write(tmp_path, "repositories: [a/b]\n")).metadata is True


def test_mirror_allows_missing_digest_when_off(tmp_path):
    cfg = load(
        write(tmp_path, "repositories: [a/b]\nmirror: false\nmissing_digest: omit\n")
    )
    assert cfg.assets == "link" and cfg.missing_digest == "omit"


def test_assets_defaults_to_link(tmp_path):
    assert load(write(tmp_path, "repositories: [a/b]\n")).assets == "link"


def test_assets_mirror_loads(tmp_path):
    assert (
        load(write(tmp_path, "repositories: [a/b]\nassets: mirror\n")).assets
        == "mirror"
    )


def test_assets_rejects_an_unknown_mode(tmp_path):
    with pytest.raises(
        ConfigError, match="'assets' must be one of link, mirror, redirect"
    ):
        load(write(tmp_path, "repositories: [a/b]\nassets: sideways\n"))


@pytest.mark.parametrize("value,expected", [("true", "mirror"), ("false", "link")])
def test_mirror_is_a_deprecated_alias(tmp_path, capsys, value, expected):
    cfg = load(write(tmp_path, f"repositories: [a/b]\nmirror: {value}\n"))
    assert cfg.assets == expected
    captured = capsys.readouterr()
    assert "deprecated" in captured.err
    assert "deprecated" not in captured.out


def test_mirror_and_assets_together_are_rejected(tmp_path):
    with pytest.raises(ConfigError, match="not both"):
        load(write(tmp_path, "repositories: [a/b]\nmirror: true\nassets: mirror\n"))


def test_mirror_null_value_is_rejected(tmp_path):
    with pytest.raises(ConfigError, match="'mirror' must be true or false"):
        load(write(tmp_path, "repositories: [a/b]\nmirror:\n"))


def test_assets_null_value_is_rejected(tmp_path):
    with pytest.raises(
        ConfigError, match="'assets' must be one of link, mirror, redirect, got None"
    ):
        load(write(tmp_path, "repositories: [a/b]\nassets:\n"))


def test_mirror_and_assets_together_are_rejected_even_when_assets_is_null(tmp_path):
    # regression: presence must be checked with `"assets" in raw`, not
    # `raw.get("assets") is not None` -- the latter treats an explicit null
    # as absent and lets 'mirror' silently win the conflict it should raise on
    with pytest.raises(ConfigError, match="not both"):
        load(write(tmp_path, "repositories: [a/b]\nassets:\nmirror: true\n"))


def test_missing_digest_still_rejected_under_mirroring(tmp_path):
    with pytest.raises(ConfigError, match="'missing_digest' has no effect"):
        load(
            write(
                tmp_path, "repositories: [a/b]\nassets: mirror\nmissing_digest: omit\n"
            )
        )


def test_filters_default_to_empty(tmp_path):
    cfg = load(write(tmp_path, "repositories: [a/b]\n"))
    assert cfg.filters == Filters()
    assert cfg.filters.yanked == {}
    assert cfg.filters.exclude == {}


def test_load_yanked_and_exclude(tmp_path):
    cfg = load(
        write(
            tmp_path,
            """
repositories: [a/b]
yanked:
  Demo_Lib:
    "1.0.0": sdist built from a dirty tree
    "1.0.1": true
  other-lib:
    "2.0": true
exclude:
  Demo.Lib:
    - "0.9.0"
    - "0.9.1"
""",
        )
    )
    assert cfg.filters.yanked == {
        "demo-lib": {"1.0.0": "sdist built from a dirty tree", "1.0.1": True},
        "other-lib": {"2.0": True},
    }
    assert cfg.filters.exclude == {"demo-lib": ("0.9.0", "0.9.1")}
    assert cfg.filters.yank_reason("demo-lib", "1.0.0") == (
        "sdist built from a dirty tree"
    )
    assert cfg.filters.is_excluded("demo-lib", "0.9.1") is True


def test_load_empty_yanked_and_exclude_mappings(tmp_path):
    cfg = load(
        write(tmp_path, "repositories: [a/b]\nyanked: {}\nexclude:\n  demo-lib: []\n")
    )
    assert cfg.filters.yanked == {}
    assert cfg.filters.exclude == {"demo-lib": ()}


def test_load_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="cannot read config file"):
        load(tmp_path / "nope.yml")


def test_load_non_utf8(tmp_path):
    cfg = tmp_path / "index.yml"
    cfg.write_bytes(b"\xff\xfe repositories: [a/b]")
    with pytest.raises(ConfigError, match="not valid UTF-8"):
        load(cfg)


@pytest.mark.parametrize(
    "name,expected",
    [
        ("plain", False),
        ("has-dash", False),
        ("*", True),
        ("lib-*", True),
        ("lib-?", True),
        ("lib-[ab]", True),
    ],
)
def test_is_pattern(name, expected):
    assert is_pattern(name) is expected


def test_repositories_accept_patterns(tmp_path):
    cfg = write(tmp_path, "repositories: [yourorg/*, yourorg/lib-*, other/one]\n")
    assert load(cfg).repositories == ("yourorg/*", "yourorg/lib-*", "other/one")


@pytest.mark.parametrize("owner", ["*", "a-[x]"])
def test_repositories_reject_a_pattern_in_the_owner(tmp_path, owner):
    cfg = write(tmp_path, f"repositories: ['{owner}/thing']\n")
    with pytest.raises(ConfigError, match="may not use a pattern in the owner"):
        load(cfg)


def test_exclude_repositories_defaults_to_empty(tmp_path):
    cfg = write(tmp_path, "repositories: [a/b]\n")
    assert load(cfg).exclude_repositories == ()


def test_exclude_repositories_loads(tmp_path):
    cfg = write(tmp_path, "repositories: [a/*]\nexclude_repositories: [a/secret-*]\n")
    assert load(cfg).exclude_repositories == ("a/secret-*",)


def test_exclude_repositories_explicit_null_treated_as_omitted(tmp_path):
    cfg = write(tmp_path, "repositories: [a/b]\nexclude_repositories:\n")
    assert load(cfg).exclude_repositories == ()


@pytest.mark.parametrize(
    "body,message",
    [
        (
            "repositories: [a/b]\nexclude_repositories: nope\n",
            "'exclude_repositories' must be a list",
        ),
        (
            "repositories: [a/b]\nexclude_repositories: [5]\n",
            "is not OWNER/NAME",
        ),
        (
            "repositories: [a/b]\nexclude_repositories: ['*/x']\n",
            "may not use a pattern in the owner",
        ),
        (
            "repositories: [a/b]\nexclude_repositories: false\n",
            "'exclude_repositories' must be a list",
        ),
        (
            "repositories: [a/b]\nexclude_repositories: 0\n",
            "'exclude_repositories' must be a list",
        ),
        (
            "repositories: [a/b]\nexclude_repositories: ''\n",
            "'exclude_repositories' must be a list",
        ),
        (
            "repositories: [a/b]\nexclude_repositories: {}\n",
            "'exclude_repositories' must be a list",
        ),
    ],
)
def test_exclude_repositories_errors(tmp_path, body, message):
    with pytest.raises(ConfigError, match=message):
        load(write(tmp_path, body))


def test_target_defaults_to_static(tmp_path):
    assert load(write(tmp_path, "repositories: [a/b]\n")).target == "static"


def test_target_loads(tmp_path):
    assert (
        load(write(tmp_path, "repositories: [a/b]\ntarget: nginx\n")).target == "nginx"
    )


def test_target_must_be_a_string(tmp_path):
    with pytest.raises(ConfigError, match="'target' must be a string"):
        load(write(tmp_path, "repositories: [a/b]\ntarget: 5\n"))


def test_assets_redirect_loads(tmp_path):
    cfg = load(write(tmp_path, "repositories: [a/b]\nassets: redirect\n"))
    assert cfg.assets == "redirect"


def test_missing_metadata_defaults_to_extract(tmp_path):
    assert load(write(tmp_path, "repositories: [a/b]\n")).missing_metadata == "extract"


def test_missing_metadata_warn_loads(tmp_path):
    cfg = load(
        write(
            tmp_path, "repositories: [a/b]\nassets: redirect\nmissing_metadata: warn\n"
        )
    )
    assert cfg.missing_metadata == "warn"


def test_missing_metadata_rejects_an_unknown_value(tmp_path):
    with pytest.raises(
        ConfigError, match="'missing_metadata' must be one of extract, warn"
    ):
        load(
            write(
                tmp_path,
                "repositories: [a/b]\nassets: redirect\nmissing_metadata: nope\n",
            )
        )


def test_missing_metadata_value_is_checked_before_the_mode_conflict(tmp_path):
    # Pins the order: an invalid value is reported as such even when 'assets'
    # also makes 'missing_metadata' inapplicable, so the value error -- not
    # the mode-conflict error -- is what a user with both mistakes sees.
    with pytest.raises(
        ConfigError, match="'missing_metadata' must be one of extract, warn"
    ):
        load(
            write(
                tmp_path, "repositories: [a/b]\nassets: link\nmissing_metadata: nope\n"
            )
        )


@pytest.mark.parametrize("mode", ["link", "mirror"])
def test_missing_metadata_outside_redirect_mode_is_rejected(tmp_path, mode):
    with pytest.raises(
        ConfigError,
        match="only applies when 'assets' is redirect; remove it, or set assets: redirect",
    ):
        load(
            write(
                tmp_path,
                f"repositories: [a/b]\nassets: {mode}\nmissing_metadata: warn\n",
            )
        )


def make_packages(directory: Path, *names: str) -> None:
    """Create ``directory`` and a one-byte file in it for each of ``names``."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / name).write_bytes(b"x")


def symlink(link: Path, target: Path) -> None:
    """Make ``link`` point at ``target``, skipping the test where it cannot."""
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")


def test_files_defaults_to_empty(tmp_path):
    cfg = load(write(tmp_path, "repositories: [a/b]\n"))
    assert cfg.files == ()
    assert cfg.files_first is True


def test_files_directory_is_scanned_flat_and_sorted(tmp_path):
    make_packages(
        tmp_path / "dist", "b-1.0.tar.gz", "a-1.0-py3-none-any.whl", "notes.txt"
    )
    make_packages(tmp_path / "dist" / "nested", "c-1.0-py3-none-any.whl")
    cfg = load(write(tmp_path, "files: [./dist]\n"))
    assert cfg.files == (
        (tmp_path / "dist" / "a-1.0-py3-none-any.whl").resolve(),
        (tmp_path / "dist" / "b-1.0.tar.gz").resolve(),
    )


def test_files_single_file(tmp_path):
    make_packages(tmp_path / "extra", "a-1.0-py3-none-any.whl")
    cfg = load(write(tmp_path, "files: [extra/a-1.0-py3-none-any.whl]\n"))
    assert cfg.files == ((tmp_path / "extra" / "a-1.0-py3-none-any.whl").resolve(),)


def test_files_glob_recurses_and_skips_non_packages(tmp_path):
    make_packages(tmp_path / "wh" / "one", "a-1.0-py3-none-any.whl", "readme.md")
    make_packages(tmp_path / "wh" / "two", "b-1.0.tar.gz")
    (tmp_path / "wh" / "dir.whl").mkdir()  # a matched directory is not a package
    cfg = load(write(tmp_path, 'files: ["wh/**/*"]\n'))
    assert cfg.files == (
        (tmp_path / "wh" / "one" / "a-1.0-py3-none-any.whl").resolve(),
        (tmp_path / "wh" / "two" / "b-1.0.tar.gz").resolve(),
    )


def test_files_glob_matches_are_sorted_by_posix_path(tmp_path, monkeypatch):
    # created last-first, and named so that sorting by filename alone would
    # give a different order than sorting by full path
    make_packages(tmp_path / "wh" / "two", "a-1.0.tar.gz")
    make_packages(tmp_path / "wh" / "one" / "deep", "b-1.0.tar.gz")
    make_packages(tmp_path / "wh" / "one", "z-1.0.tar.gz", "c-1.0.tar.gz")
    real_glob = config.glob.glob

    def unsorted_glob(*args, **kwargs):
        # no filesystem promises an order; make sure this one is not sorted
        return sorted(real_glob(*args, **kwargs), reverse=True)

    monkeypatch.setattr(config.glob, "glob", unsorted_glob)
    cfg = load(write(tmp_path, 'files: ["wh/**/*.tar.gz"]\n'))
    root = (tmp_path / "wh").resolve()
    assert cfg.files == (
        root / "one" / "c-1.0.tar.gz",
        root / "one" / "deep" / "b-1.0.tar.gz",
        root / "one" / "z-1.0.tar.gz",
        root / "two" / "a-1.0.tar.gz",
    )


def test_files_resolve_against_the_config_directory(tmp_path, monkeypatch):
    make_packages(tmp_path / "cfg" / "dist", "a-1.0.tar.gz")
    cfg_file = tmp_path / "cfg" / "index.yml"
    cfg_file.write_text("files: [dist]\n")
    monkeypatch.chdir(tmp_path)
    assert load(cfg_file).files == (
        (tmp_path / "cfg" / "dist" / "a-1.0.tar.gz").resolve(),
    )


def test_files_absolute_literal_entry(tmp_path):
    make_packages(tmp_path / "elsewhere", "a-1.0.tar.gz")
    (tmp_path / "cfg").mkdir()
    package = (tmp_path / "elsewhere" / "a-1.0.tar.gz").resolve()
    cfg = load(write(tmp_path / "cfg", f'files: ["{package.as_posix()}"]\n'))
    assert cfg.files == (package,)


def test_files_absolute_glob_entry(tmp_path):
    make_packages(tmp_path / "elsewhere", "a-1.0.tar.gz")
    (tmp_path / "cfg").mkdir()
    elsewhere = (tmp_path / "elsewhere").resolve()
    cfg = load(write(tmp_path / "cfg", f'files: ["{elsewhere.as_posix()}/*.tar.gz"]\n'))
    assert cfg.files == (elsewhere / "a-1.0.tar.gz",)


def test_files_dedupes_the_same_path_keeping_first_position(tmp_path):
    make_packages(tmp_path / "dist", "a-1.0.tar.gz", "b-1.0.tar.gz")
    cfg = load(write(tmp_path, 'files: [dist/b-1.0.tar.gz, dist, "dist/*.tar.gz"]\n'))
    assert [path.name for path in cfg.files] == ["b-1.0.tar.gz", "a-1.0.tar.gz"]


def test_files_same_name_in_two_directories_keeps_both_in_entry_order(tmp_path):
    make_packages(tmp_path / "one", "a-1.0.tar.gz")
    make_packages(tmp_path / "two", "a-1.0.tar.gz")
    cfg = load(write(tmp_path, "files: [two, one]\n"))
    assert cfg.files == (
        (tmp_path / "two" / "a-1.0.tar.gz").resolve(),
        (tmp_path / "one" / "a-1.0.tar.gz").resolve(),
    )


@pytest.mark.parametrize(
    "text, message",
    [
        ("files: []\n", "'files' must be a non-empty list of paths"),
        ("files: dist\n", "'files' must be a non-empty list of paths"),
        ("files: [3]\n", "'files' entries must be strings or mappings, got 3"),
        (
            "files: [[dist]]\n",
            r"'files' entries must be strings or mappings, got \['dist'\]",
        ),
        (
            "files: [{path: dist, in_plce: true, mode: x}]\n",
            r"files entry \{.*\} has unknown key\(s\): in_plce, mode",
        ),
        ("files: [{in_place: true}]\n", r"files entry \{.*\} needs a 'path' string"),
        ("files: [{path: 3}]\n", r"files entry \{'path': 3\} needs a 'path' string"),
        (
            "files: [{path: dist, in_place: 1}]\n",
            "files entry 'dist': 'in_place' must be true or false",
        ),
        (
            'files: [{path: dist, in_place: "yes"}]\n',
            "files entry 'dist': 'in_place' must be true or false",
        ),
        ('files: [{path: " ", in_place: true}]\n', "'files' entries must not be empty"),
        (
            "files: [{path: missing, in_place: true}]\n",
            "files entry 'missing' not found",
        ),
        (
            "files: [{path: empty, in_place: true}]\n",
            "files entry 'empty' contains no wheels or sdists",
        ),
        ('files: [""]\n', "'files' entries must not be empty"),
        ('files: [" "]\n', "'files' entries must not be empty"),
        ("files: [missing]\n", "files entry 'missing' not found"),
        ("files: [notes.txt]\n", r"is not a wheel \(.whl\) or sdist \(.tar.gz\)"),
        ("files: [empty]\n", "files entry 'empty' contains no wheels or sdists"),
        ('files: ["empty/*"]\n', "matched no wheels or sdists"),
    ],
)
def test_files_validation_errors(tmp_path, text, message):
    (tmp_path / "empty").mkdir()
    (tmp_path / "notes.txt").write_text("x")
    with pytest.raises(ConfigError, match=message):
        load(write(tmp_path, text))


def test_files_directory_scan_skips_hidden_files(tmp_path):
    make_packages(tmp_path / "dist", ".x-1.0.tar.gz")
    with pytest.raises(
        ConfigError, match="files entry 'dist' contains no wheels or sdists"
    ):
        load(write(tmp_path, "files: [dist]\n"))


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX permissions that the current user cannot bypass",
)
def test_files_unreadable_directory_is_a_config_error(tmp_path):
    locked = tmp_path / "locked"
    make_packages(locked, "a-1.0.tar.gz")
    cfg_file = write(tmp_path, "files: [locked]\n")
    locked.chmod(0o000)
    try:
        with pytest.raises(
            ConfigError, match="cannot read files entry 'locked'"
        ) as raised:
            load(cfg_file)
    finally:
        locked.chmod(0o700)
    assert isinstance(raised.value.__cause__, OSError)


def test_files_null_is_the_same_as_omitted(tmp_path):
    cfg = load(write(tmp_path, "files:\nrepositories: [a/b]\n"))
    assert cfg.files == ()
    assert cfg.files_first is True


@pytest.mark.parametrize(
    "text, expected",
    [
        ("files: [dist]\nrepositories: [a/b]\n", True),
        ("repositories: [a/b]\nfiles: [dist]\n", False),
        ("files: [dist]\n", True),
        ("repositories: [a/b]\nfiles:\n", True),
        ("repositories:\nfiles: [dist]\n", True),
        ("repositories: [a/b]\ntitle: T\nfiles: [dist]\n", False),
        ("files: [dist]\ntitle: T\nrepositories: [a/b]\n", True),
    ],
)
def test_files_first_follows_key_order(tmp_path, text, expected):
    make_packages(tmp_path / "dist", "a-1.0.tar.gz")
    assert load(write(tmp_path, text)).files_first is expected


@pytest.mark.parametrize(
    "entry",
    ["dist", '"dist/*.tar.gz"', "dist/b-2.0.tar.gz"],
    ids=["dir", "glob", "file"],
)
def test_files_symlinked_package_keeps_the_link_name(tmp_path, entry):
    # the filename is what the index publishes, so the leaf is not followed
    make_packages(tmp_path / "real", "a-1.0.tar.gz")
    (tmp_path / "dist").mkdir()
    symlink(tmp_path / "dist" / "b-2.0.tar.gz", tmp_path / "real" / "a-1.0.tar.gz")
    cfg = load(write(tmp_path, f"files: [{entry}]\n"))
    assert cfg.files == ((tmp_path / "dist").resolve() / "b-2.0.tar.gz",)


def test_files_symlinked_directory_dedupes_against_the_real_one(tmp_path):
    make_packages(tmp_path / "real", "a-1.0.tar.gz", "b-1.0.tar.gz")
    symlink(tmp_path / "link", tmp_path / "real")
    cfg = load(write(tmp_path, "files: [link, real]\n"))
    assert cfg.files == (
        (tmp_path / "real").resolve() / "a-1.0.tar.gz",
        (tmp_path / "real").resolve() / "b-1.0.tar.gz",
    )


def test_files_glob_through_a_symlinked_directory_names_the_matched_file(tmp_path):
    # The returned file must be the one the operating system matched, and the
    # two families disagree about which that is. POSIX follows the link first,
    # so "link/.." is the parent of the link's target. Windows collapses ".."
    # textually before it looks at the link, so "link/.." is the config
    # directory itself.
    make_packages(tmp_path / "real", "a-1.0.tar.gz")
    (tmp_path / "real" / "sub").mkdir()
    make_packages(tmp_path / "cfg", "decoy-1.0.tar.gz")
    symlink(tmp_path / "cfg" / "link", tmp_path / "real" / "sub")
    cfg = load(write(tmp_path / "cfg", 'files: ["link/../*.tar.gz"]\n'))
    if sys.platform == "win32":
        expected = (tmp_path / "cfg").resolve() / "decoy-1.0.tar.gz"
    else:
        expected = (tmp_path / "real").resolve() / "a-1.0.tar.gz"
    assert cfg.files == (expected,)


def test_files_mapping_entry_defaults_to_copied(tmp_path):
    make_packages(tmp_path / "dist", "a-1.0.tar.gz")
    cfg = load(write(tmp_path, "files: [{path: dist}]\n"))
    assert cfg.files == ((tmp_path / "dist" / "a-1.0.tar.gz").resolve(),)
    assert cfg.files_in_place == frozenset()


def test_files_in_place_false_is_copied(tmp_path):
    make_packages(tmp_path / "dist", "a-1.0.tar.gz")
    cfg = load(write(tmp_path, "files: [{path: dist, in_place: false}]\n"))
    assert len(cfg.files) == 1
    assert cfg.files_in_place == frozenset()


def test_files_in_place_defaults_to_empty(tmp_path):
    make_packages(tmp_path / "dist", "a-1.0.tar.gz")
    assert Config().files_in_place == frozenset()
    assert load(write(tmp_path, "files: [dist]\n")).files_in_place == frozenset()


def test_files_in_place_entry_is_the_subset_served_where_it_sits(tmp_path):
    make_packages(tmp_path / "dist", "a-1.0.tar.gz")
    make_packages(tmp_path / "site" / "wheels", "c-1.0.tar.gz", "b-1.0.tar.gz")
    cfg = load(
        write(
            tmp_path,
            "files:\n  - path: ./site/wheels\n    in_place: true\n  - ./dist\n",
        )
    )
    wheels = (tmp_path / "site" / "wheels").resolve()
    # one ordered tuple for both modes: order is still precedence
    assert cfg.files == (
        wheels / "b-1.0.tar.gz",
        wheels / "c-1.0.tar.gz",
        (tmp_path / "dist").resolve() / "a-1.0.tar.gz",
    )
    assert cfg.files_in_place == {wheels / "b-1.0.tar.gz", wheels / "c-1.0.tar.gz"}
    assert isinstance(cfg.files_in_place, frozenset)


@pytest.mark.parametrize(
    "entry", ["site/wheels/a-1.0.tar.gz", '"site/**/*.tar.gz"', "site/wheels"]
)
def test_files_in_place_path_takes_every_entry_shape(tmp_path, entry):
    make_packages(tmp_path / "site" / "wheels", "a-1.0.tar.gz")
    cfg = load(write(tmp_path, f"files: [{{path: {entry}, in_place: true}}]\n"))
    expected = (tmp_path / "site" / "wheels").resolve() / "a-1.0.tar.gz"
    assert cfg.files == (expected,)
    assert cfg.files_in_place == {expected}


def test_files_in_place_dedupes_within_its_own_mode(tmp_path):
    make_packages(tmp_path / "wheels", "a-1.0.tar.gz", "b-1.0.tar.gz")
    cfg = load(
        write(
            tmp_path,
            "files:\n"
            "  - {path: wheels/b-1.0.tar.gz, in_place: true}\n"
            "  - {path: wheels, in_place: true}\n",
        )
    )
    assert [path.name for path in cfg.files] == ["b-1.0.tar.gz", "a-1.0.tar.gz"]
    assert cfg.files_in_place == set(cfg.files)


@pytest.mark.parametrize(
    "entries",
    [
        "[wheels/a-1.0.tar.gz, {path: wheels, in_place: true}]",
        "[{path: wheels, in_place: true}, wheels/a-1.0.tar.gz]",
        "[{path: wheels/a-1.0.tar.gz, in_place: true}, wheels/a-1.0.tar.gz]",
        '[{path: wheels/a-1.0.tar.gz}, {path: "wheels/*", in_place: true}]',
        # a glob and a directory beside the literal change nothing: the file
        # was still asked for by name both ways
        '["wheels/*", wheels/a-1.0.tar.gz, {path: wheels, in_place: true}]',
        "[{path: wheels, in_place: true}, wheels, wheels/../wheels/a-1.0.tar.gz]",
    ],
)
def test_files_named_to_be_copied_and_listed_in_place_is_an_error(tmp_path, entries):
    # a copied entry naming the file itself is a request, not a sweep: the
    # two would publish one filename at two URLs
    make_packages(tmp_path / "wheels", "a-1.0.tar.gz")
    cfg_file = write(tmp_path, f"files: {entries}\n")
    with pytest.raises(ConfigError) as raised:
        load(cfg_file)
    listed = (tmp_path / "wheels").resolve() / "a-1.0.tar.gz"
    assert str(raised.value) == (
        f"{cfg_file}: {listed} is listed both in place and to be copied"
    )


@pytest.mark.parametrize(
    "entries",
    [
        "[wheels, {path: wheels/a-1.0.tar.gz, in_place: true}]",
        "[{path: wheels/a-1.0.tar.gz, in_place: true}, wheels]",
        '[{path: "wheels/*", in_place: true}, wheels/../wheels]',
        '["**/*.tar.gz", {path: wheels, in_place: true}]',
        '[{path: wheels, in_place: true}, "**/*.tar.gz"]',
        '["wheels/*", wheels, {path: "wheels/a-*", in_place: true}, "**/*.tar.gz"]',
    ],
)
def test_files_in_place_wins_over_a_copied_glob_or_directory(tmp_path, entries):
    # a glob or a directory sweeps up whatever is there, the in-place files
    # included; only the in-place entry says anything about this file
    make_packages(tmp_path / "wheels", "a-1.0.tar.gz")
    cfg = load(write(tmp_path, f"files: {entries}\n"))
    listed = (tmp_path / "wheels").resolve() / "a-1.0.tar.gz"
    assert cfg.files == (listed,)
    assert cfg.files_in_place == {listed}


@pytest.mark.parametrize(
    "entries, order",
    [
        (
            '["**/*.tar.gz", {path: site/wheels, in_place: true}]',
            ["a-1.0.tar.gz", "b-1.0.tar.gz", "c-1.0.tar.gz"],
        ),
        (
            '[{path: site/wheels, in_place: true}, "**/*.tar.gz"]',
            ["b-1.0.tar.gz", "a-1.0.tar.gz", "c-1.0.tar.gz"],
        ),
        (
            '[zzz, "**/*.tar.gz", {path: site/wheels, in_place: true}]',
            ["c-1.0.tar.gz", "a-1.0.tar.gz", "b-1.0.tar.gz"],
        ),
    ],
)
def test_files_in_place_winner_keeps_its_first_position(tmp_path, entries, order):
    # which mode a file is served in and where it stands in the precedence
    # order are separate questions; the second is still first-occurrence
    make_packages(tmp_path / "dist", "a-1.0.tar.gz")
    make_packages(tmp_path / "site" / "wheels", "b-1.0.tar.gz")
    make_packages(tmp_path / "zzz", "c-1.0.tar.gz")
    cfg = load(write(tmp_path, f"files: {entries}\n"))
    assert [path.name for path in cfg.files] == order
    assert cfg.files_in_place == {
        (tmp_path / "site" / "wheels").resolve() / "b-1.0.tar.gz"
    }


def test_files_first_is_unaffected_by_in_place_entries(tmp_path):
    make_packages(tmp_path / "wheels", "a-1.0.tar.gz")
    text = "repositories: [a/b]\nfiles: [{path: wheels, in_place: true}]\n"
    assert load(write(tmp_path, text)).files_first is False
