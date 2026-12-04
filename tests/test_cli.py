import hashlib
import json
import os
import urllib.error
import urllib.parse
import zipfile
from importlib import resources
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ghr_pypi import cli, index
from ghr_pypi.cli import _expand_patterns, _resolve_config, app
from ghr_pypi.config import Config, ConfigError
from ghr_pypi.targets import get_target
from tests.test_index import FILTER_RELEASES, FIXTURE_RELEASES, build_wheel_bytes

runner = CliRunner()


@pytest.fixture(autouse=True, scope="module")
def _no_github_repository():
    """Unset GITHUB_REPOSITORY for this module.

    GitHub Actions sets it for every step, including the test run, and the CLI
    derives the Pages URL from it. An ambient value would silently supply a URL
    to the tests that assert there is none — notably
    ``test_cli_config_merges_repositories``, whose
    ``"--extra-index-url" not in landing`` would fail in CI only.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("GITHUB_REPOSITORY", raising=False)
        yield


def all_output(result):
    """stdout+stderr across click versions (mix_stderr removed in click 8.2)."""
    try:
        return result.output + (result.stderr or "")
    except (ValueError, AttributeError):
        return result.output


def fetch_stub(releases):
    """fetch_releases fake returning fresh copies; the CLI tags releases in place."""
    return lambda repo, token: [dict(release) for release in releases]


def test_cli_requires_token(tmp_path, monkeypatch):
    monkeypatch.delenv("GHR_PYPI_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    result = runner.invoke(app, ["index", "bckohan/ghr-pypi", "--out", str(tmp_path)])
    assert result.exit_code == 1
    assert "provide --token or set GHR_PYPI_TOKEN" in all_output(result)


def test_cli_fails_with_no_packages(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", lambda repo, token: [])
    result = runner.invoke(
        app, ["index", "bckohan/ghr-pypi", "--out", str(tmp_path), "--token", "x"]
    )
    assert result.exit_code == 1
    assert "no package assets" in all_output(result)


def test_cli_reports_api_failure(tmp_path, monkeypatch):
    import urllib.error

    def boom(repo, token):
        raise urllib.error.URLError("nope")

    monkeypatch.setattr(index, "fetch_releases", boom)
    result = runner.invoke(
        app, ["index", "bckohan/ghr-pypi", "--out", str(tmp_path), "--token", "x"]
    )
    assert result.exit_code == 1
    assert "GitHub API request for bckohan/ghr-pypi failed" in all_output(result)


def test_cli_writes_site(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    result = runner.invoke(
        app, ["index", "bckohan/ghr-pypi", "--out", str(tmp_path), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    assert "wrote index for 2 project(s)" in result.output
    assert (tmp_path / "simple" / "ghr-pypi-demo-lib" / "index.html").exists()


def test_cli_single_repository_advertises_the_index(tmp_path, monkeypatch):
    # the config test only asserts the install example is absent; this proves
    # it renders at all when a url is derived
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "bckohan/ghr-pypi", "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    landing = (out / "index.html").read_text()
    assert (
        "--extra-index-url https://bckohan.github.io/ghr-pypi/simple/ PACKAGE"
        in landing
    )


def test_cli_token_from_env(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GHR_PYPI_TOKEN", "x")
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    result = runner.invoke(app, ["index", "bckohan/ghr-pypi", "--out", str(tmp_path)])
    assert result.exit_code == 0, all_output(result)
    assert (tmp_path / "simple" / "index.html").exists()


def test_cli_token_env_preference(tmp_path, monkeypatch):
    # GITHUB_TOKEN still works — a workflow passing the built-in `github.token`
    # under that name must not break — but GHR_PYPI_TOKEN wins when both are
    # set, because the whole point of the new name is that GITHUB_TOKEN in a
    # developer's shell often belongs to something else (gh, VSCode).
    seen = []

    def capture(repo, token):
        seen.append(token)
        return [dict(release) for release in FIXTURE_RELEASES]

    monkeypatch.setattr(index, "fetch_releases", capture)
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    monkeypatch.setenv("GITHUB_TOKEN", "fallback")
    monkeypatch.delenv("GHR_PYPI_TOKEN", raising=False)
    result = runner.invoke(app, ["index", "bckohan/ghr-pypi", "--out", str(tmp_path)])
    assert result.exit_code == 0, all_output(result)
    monkeypatch.setenv("GHR_PYPI_TOKEN", "preferred")
    result = runner.invoke(app, ["index", "bckohan/ghr-pypi", "--out", str(tmp_path)])
    assert result.exit_code == 0, all_output(result)
    assert seen == ["fallback", "preferred"]


def config_file(tmp_path, text):
    cfg = tmp_path / "index.yml"
    cfg.write_text(text)
    return cfg


def resolve(repos=None, config=None, *, mirror=False, env_repo=None, target=None):
    return _resolve_config(
        repos, config, mirror=mirror, env_repo=env_repo, target=target
    )


def test_resolve_needs_a_source():
    with pytest.raises(ConfigError, match="provide REPO"):
        resolve()


def test_resolve_falls_back_to_the_environment():
    cfg = resolve(env_repo="bckohan/ghr-pypi")
    assert cfg.repositories == ("bckohan/ghr-pypi",)
    assert cfg.title == "bckohan/ghr-pypi package index"
    assert cfg.url == "https://bckohan.github.io/ghr-pypi/"


def test_resolve_empty_environment_variable_counts_as_unset():
    with pytest.raises(ConfigError, match="provide REPO"):
        resolve(env_repo="")


def test_resolve_several_repositories():
    cfg = resolve(["a/one", "a/two"])
    assert cfg.repositories == ("a/one", "a/two")
    assert cfg.title == "Package index"
    assert cfg.url is None


def test_resolve_derives_the_url_from_a_lone_argument():
    assert resolve(["a/one"]).url == "https://a.github.io/one/"


def test_resolve_url_comes_from_the_pages_host():
    cfg = resolve(["a/one", "a/two"], env_repo="host/site")
    assert cfg.repositories == ("a/one", "a/two")
    assert cfg.url == "https://host.github.io/site/"


def test_resolve_arguments_outrank_the_environment():
    cfg = resolve(["a/one"], env_repo="host/site")
    assert cfg.repositories == ("a/one",)
    assert cfg.url == "https://host.github.io/site/"


def test_resolve_rejects_a_bad_argument():
    with pytest.raises(ConfigError, match="repository 'nope' is not OWNER/NAME"):
        resolve(["nope"])


def test_resolve_rejects_a_bad_environment_value():
    with pytest.raises(ConfigError, match="GITHUB_REPOSITORY 'nope' is not OWNER/NAME"):
        resolve(env_repo="nope")


def test_resolve_rejects_duplicate_arguments():
    with pytest.raises(ConfigError, match="given more than once"):
        resolve(["a/one", "A/One"])


def test_resolve_does_not_deduplicate_across_sources():
    # by design: the argument and the environment are separate sources, so a
    # case-only difference between them is not a duplicate
    cfg = resolve(["Host/Site"], env_repo="host/site")
    assert cfg.repositories == ("Host/Site",)
    assert cfg.url == "https://host.github.io/site/"


def test_resolve_config_repositories_win(tmp_path):
    cfg_file = config_file(tmp_path, "repositories: [a/one]\n")
    cfg = resolve(config=cfg_file, env_repo="host/site")
    assert cfg.repositories == ("a/one",)
    assert cfg.url == "https://host.github.io/site/"


def test_resolve_config_never_derives_a_url_from_its_repositories(tmp_path):
    # a config omitting 'url' means "no install example"; the one repository
    # listed is not necessarily the one serving the site
    cfg_file = config_file(tmp_path, "repositories: [a/one]\n")
    assert resolve(config=cfg_file).url is None


def test_resolve_rejects_arguments_beside_a_config(tmp_path):
    cfg_file = config_file(tmp_path, "repositories: [a/one]\n")
    with pytest.raises(ConfigError, match="list repositories in the config file"):
        resolve(["a/two"], cfg_file)


def test_resolve_config_without_repositories_uses_the_environment(tmp_path):
    cfg_file = config_file(tmp_path, "title: Mine\n")
    cfg = resolve(config=cfg_file, env_repo="host/site")
    assert cfg.repositories == ("host/site",)
    assert cfg.title == "Mine"


def test_resolve_config_without_repositories_and_no_environment(tmp_path):
    cfg_file = config_file(tmp_path, "title: Mine\n")
    with pytest.raises(ConfigError, match="has no 'repositories'"):
        resolve(config=cfg_file)


def test_resolve_keeps_the_configured_url(tmp_path):
    cfg_file = config_file(
        tmp_path, "repositories: [a/one]\nurl: https://example.com/pypi/\n"
    )
    cfg = resolve(config=cfg_file, env_repo="host/site")
    assert cfg.url == "https://example.com/pypi/"


def test_resolve_rejects_mirror_beside_a_config(tmp_path):
    cfg_file = config_file(tmp_path, "repositories: [a/one]\n")
    with pytest.raises(ConfigError, match="set 'assets: mirror' in the config file"):
        resolve(config=cfg_file, mirror=True)


def test_resolve_mirror_flag_sets_the_asset_mode():
    assert resolve(["a/b"], mirror=True).assets == "mirror"
    assert resolve(["a/b"]).assets == "link"


def test_resolve_target_defaults_to_static():
    assert resolve(["a/b"]).target == "static"
    assert resolve(["a/b"], target="nginx").target == "nginx"


def test_resolve_rejects_target_beside_a_config(tmp_path):
    cfg_file = config_file(tmp_path, "repositories: [a/one]\n")
    with pytest.raises(ConfigError, match="set 'target' in the config file"):
        resolve(config=cfg_file, target="nginx")


def test_cli_defaults_repository_and_out(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "bckohan/ghr-pypi")
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    result = runner.invoke(app, ["index", "--token", "x"])
    assert result.exit_code == 0, all_output(result)
    assert (tmp_path / "_site" / "simple" / "index.html").exists()


def test_cli_index_with_no_arguments_builds(tmp_path, monkeypatch):
    # pins the exact argv the release workflow runs: `ghr-pypi index` and
    # nothing else. Every other test passes at least one more argument, so
    # only this one catches `index` being turned into a help-printing group.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("GITHUB_REPOSITORY", "bckohan/ghr-pypi")
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    result = runner.invoke(app, ["index"])
    assert result.exit_code == 0, all_output(result)
    assert (tmp_path / "_site" / "simple" / "index.html").exists()


def test_cli_config_merges_repositories(tmp_path, monkeypatch):
    second_repo_releases = [
        {
            "tag_name": "v1.0.0",
            "assets": [
                {
                    "name": "otherpkg-1.0.0-py3-none-any.whl",
                    "browser_download_url": "https://github.com/someorg/other/releases/download/v1.0.0/otherpkg-1.0.0-py3-none-any.whl",
                },
            ],
        },
    ]
    releases_by_repo = {
        "bckohan/ghr-pypi": FIXTURE_RELEASES,
        "someorg/other-project": second_repo_releases,
    }
    monkeypatch.setattr(
        index,
        "fetch_releases",
        lambda repo, token: fetch_stub(releases_by_repo[repo])(repo, token),
    )
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    cfg = config_file(
        tmp_path,
        """
repositories:
  - bckohan/ghr-pypi
  - someorg/other-project
title: Aggregated Index
""",
    )
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    assert "wrote index for 3 project(s)" in result.output
    assert (out / "simple" / "otherpkg" / "index.html").exists()
    assert (out / "simple" / "ghr-pypi-demo-lib" / "index.html").exists()
    landing = (out / "index.html").read_text()
    assert "Aggregated Index" in landing
    assert "--extra-index-url" not in landing  # no url in config


def test_cli_config_error(tmp_path):
    cfg = config_file(tmp_path, "repositories: []\n")
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(tmp_path), "--token", "x"]
    )
    assert result.exit_code == 1
    assert "'repositories' must be a non-empty list" in all_output(result)


def test_cli_config_url_failure_names_repo(tmp_path, monkeypatch):
    import urllib.error

    def boom(repo, token):
        if repo == "someorg/other-project":
            raise urllib.error.URLError("nope")
        return fetch_stub(FIXTURE_RELEASES)(repo, token)

    monkeypatch.setattr(index, "fetch_releases", boom)
    cfg = config_file(
        tmp_path,
        "repositories: [bckohan/ghr-pypi, someorg/other-project]\n",
    )
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(tmp_path), "--token", "x"]
    )
    assert result.exit_code == 1
    assert "GitHub API request for someorg/other-project failed" in all_output(result)


def test_cli_rejects_malformed_repo(tmp_path):
    result = runner.invoke(
        app, ["index", "foo", "--out", str(tmp_path), "--token", "x"]
    )
    assert result.exit_code == 1
    assert "is not OWNER/NAME" in all_output(result)


def test_cli_missing_digest_policy_flows_through(tmp_path, monkeypatch):
    legacy_release = [
        {
            "tag_name": "v1.0.0",
            "assets": [
                {
                    "name": "legacy-1.0.0-py3-none-any.whl",
                    "browser_download_url": "https://github.com/a/b/releases/download/v1.0.0/legacy-1.0.0-py3-none-any.whl",
                },
            ],
        },
    ]
    monkeypatch.setattr(index, "fetch_releases", lambda repo, token: legacy_release)

    def never_hash(url):
        raise AssertionError("hash_url called despite no-fragment policy")

    monkeypatch.setattr(index, "hash_url", never_hash)
    cfg = config_file(tmp_path, "repositories: [a/b]\nmissing_digest: no-fragment\n")
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    page = (out / "simple" / "legacy" / "index.html").read_text()
    assert "#sha256=" not in page


def test_cli_formats_json_only(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    cfg = config_file(tmp_path, "repositories: [a/b]\nformats: [json]\n")
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    assert (out / "simple" / "index.json").exists()
    assert not list(out.rglob("*.html"))


def test_cli_mirror_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    calls = []

    def fake_mirror(projects, out_dir, token, **kwargs):
        calls.append((out_dir, token))
        for files in projects.values():
            for entry in files:
                entry["sha256"] = "cafef00d"
                entry["url"] = f"../../files/x/{entry['filename']}"

    monkeypatch.setattr(index, "mirror_files", fake_mirror)

    def never_hash(url):
        raise AssertionError("hash_url called despite mirror mode")

    monkeypatch.setattr(index, "hash_url", never_hash)
    out = tmp_path / "site"
    result = runner.invoke(
        app,
        [
            "index",
            "bckohan/ghr-pypi",
            "--out",
            str(out),
            "--token",
            "tok",
            "--mirror",
        ],
    )
    assert result.exit_code == 0, all_output(result)
    assert calls == [(out, "tok")]
    page = (out / "simple" / "ghr-pypi-demo-lib" / "index.html").read_text()
    assert "../../files/x/" in page


def test_cli_mirror_with_config_errors(tmp_path):
    cfg = config_file(tmp_path, "repositories: [a/b]\n")
    result = runner.invoke(
        app,
        [
            "index",
            "--config",
            str(cfg),
            "--out",
            str(tmp_path),
            "--token",
            "x",
            "--mirror",
        ],
    )
    assert result.exit_code == 1
    assert "with --config, set 'assets: mirror' in the config file" in all_output(
        result
    )


def test_cli_mirror_from_config(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    calls = []

    def fake_mirror(projects, out_dir, token, **kwargs):
        calls.append(token)
        for files in projects.values():
            for entry in files:
                entry["sha256"] = "cafef00d"
                entry["url"] = f"../../files/x/{entry['filename']}"

    monkeypatch.setattr(index, "mirror_files", fake_mirror)
    cfg = config_file(tmp_path, "repositories: [a/b]\nmirror: true\n")
    result = runner.invoke(
        app,
        ["index", "--config", str(cfg), "--out", str(tmp_path / "s"), "--token", "tok"],
    )
    assert result.exit_code == 0, all_output(result)
    assert calls == ["tok"]


def test_cli_mirror_error_surfaces(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))

    def boom(projects, out_dir, token, **kwargs):
        raise index.MirrorError("bad.whl: downloaded sha256 x does not match y")

    monkeypatch.setattr(index, "mirror_files", boom)
    result = runner.invoke(
        app,
        [
            "index",
            "bckohan/ghr-pypi",
            "--out",
            str(tmp_path),
            "--token",
            "t",
            "--mirror",
        ],
    )
    assert result.exit_code == 1
    assert "bad.whl" in all_output(result)


def test_cli_reports_asset_download_failure(tmp_path, monkeypatch):
    import urllib.error

    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))

    def boom(url):
        raise urllib.error.URLError("asset gone")

    monkeypatch.setattr(index, "hash_url", boom)
    result = runner.invoke(
        app,
        ["index", "bckohan/ghr-pypi", "--out", str(tmp_path), "--token", "x"],
    )
    assert result.exit_code == 1
    assert "downloading a release asset failed" in all_output(result)


def test_cli_link_mode_metadata_warnings(tmp_path, monkeypatch):
    from tests.test_index import METADATA_RELEASE

    covered = [
        {
            "tag_name": "v1.0.0",
            "assets": [
                {
                    "name": "cov-1.0.0-py3-none-any.whl",
                    "browser_download_url": "https://github.com/a/covered/releases/download/v1.0.0/cov-1.0.0-py3-none-any.whl",
                    "digest": "sha256:aaaa",
                },
                {
                    "name": "cov-1.0.0-py3-none-any.whl.metadata",
                    "browser_download_url": "https://github.com/a/covered/releases/download/v1.0.0/cov-1.0.0-py3-none-any.whl.metadata",
                    "digest": "sha256:bbbb",
                },
            ],
        },
    ]
    releases_by_repo = {"a/covered": covered, "o/meta": METADATA_RELEASE}
    monkeypatch.setattr(
        index,
        "fetch_releases",
        lambda repo, token: fetch_stub(releases_by_repo[repo])(repo, token),
    )
    cfg = config_file(tmp_path, "repositories: [a/covered, o/meta]\n")
    result = runner.invoke(
        app,
        ["index", "--config", str(cfg), "--out", str(tmp_path / "s"), "--token", "x"],
    )
    assert result.exit_code == 0, all_output(result)
    err = all_output(result)
    assert "warning: o/meta: 1 of 3 wheels have no .metadata asset" in err
    assert "warning: a/covered" not in err


def test_cli_metadata_false_silences_warnings(tmp_path, monkeypatch):
    from tests.test_index import METADATA_RELEASE

    monkeypatch.setattr(index, "fetch_releases", fetch_stub(METADATA_RELEASE))
    cfg = config_file(tmp_path, "repositories: [o/meta]\nmetadata: false\n")
    out = tmp_path / "s"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    assert "have no .metadata asset" not in all_output(result)
    # advertising is disabled too, not just the warnings
    page = (out / "simple" / "hasmeta" / "index.html").read_text()
    assert "data-core-metadata" not in page
    assert (
        "core-metadata" not in (out / "simple" / "hasmeta" / "index.json").read_text()
    )


def test_cli_mirror_metadata_false_advertises_nothing(tmp_path, monkeypatch):
    from tests.test_index import METADATA_RELEASE

    monkeypatch.setattr(index, "fetch_releases", fetch_stub(METADATA_RELEASE))

    def fake_mirror(projects, out_dir, token, **kwargs):
        for files in projects.values():
            for entry in files:
                entry["sha256"] = "cafef00d"
                entry["url"] = f"../../files/x/{entry['filename']}"

    monkeypatch.setattr(index, "mirror_files", fake_mirror)
    cfg = config_file(
        tmp_path, "repositories: [o/meta]\nmirror: true\nmetadata: false\n"
    )
    out = tmp_path / "s"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    # a release-uploaded .metadata asset must NOT be advertised against the
    # rewritten local URL — no sibling exists there, resolvers would 404
    page = (out / "simple" / "hasmeta" / "index.html").read_text()
    assert "data-core-metadata" not in page
    assert (
        "core-metadata" not in (out / "simple" / "hasmeta" / "index.json").read_text()
    )


def test_cli_mirror_runs_extraction(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    extract_calls = []

    def fake_mirror(projects, out_dir, token, **kwargs):
        for files in projects.values():
            for entry in files:
                entry["sha256"] = "cafef00d"
                entry["url"] = f"../../files/x/{entry['filename']}"

    monkeypatch.setattr(index, "mirror_files", fake_mirror)
    monkeypatch.setattr(
        index, "extract_metadata", lambda projects, out: extract_calls.append(out)
    )
    out = tmp_path / "site"
    result = runner.invoke(
        app,
        ["index", "bckohan/ghr-pypi", "--out", str(out), "--token", "t", "--mirror"],
    )
    assert result.exit_code == 0, all_output(result)
    assert extract_calls == [out]


def test_cli_mirror_metadata_false_skips_extraction(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(
        index,
        "mirror_files",
        lambda projects, out_dir, token, **kwargs: None,
    )
    called = []
    monkeypatch.setattr(
        index, "extract_metadata", lambda projects, out: called.append(1)
    )
    cfg = config_file(tmp_path, "repositories: [a/b]\nmirror: true\nmetadata: false\n")
    result = runner.invoke(
        app,
        ["index", "--config", str(cfg), "--out", str(tmp_path / "s"), "--token", "x"],
    )
    assert result.exit_code == 0, all_output(result)
    assert called == []


def test_cli_mirror_network_failure(tmp_path, monkeypatch):
    import urllib.error

    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))

    def boom(projects, out_dir, token, **kwargs):
        raise urllib.error.URLError("nope")

    monkeypatch.setattr(index, "mirror_files", boom)
    result = runner.invoke(
        app,
        [
            "index",
            "bckohan/ghr-pypi",
            "--out",
            str(tmp_path),
            "--token",
            "t",
            "--mirror",
        ],
    )
    assert result.exit_code == 1
    assert "downloading a release asset failed" in all_output(result)


def test_cli_config_filters_flow_through(tmp_path, monkeypatch):
    # end-to-end guard on the cli -> collect_projects wiring: without
    # filters=cfg.filters the config's yanked/exclude blocks are inert
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FILTER_RELEASES))

    def never_hash(url):
        raise AssertionError("hash_url called; every fixture asset has a digest")

    monkeypatch.setattr(index, "hash_url", never_hash)
    cfg = config_file(
        tmp_path,
        """
repositories: [a/b]
yanked:
  Yankee:
    "1.1.0": "bad wheel"
exclude:
  yankee:
    - "1.0.0"
""",
    )
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    page = (out / "simple" / "yankee" / "index.html").read_text()
    assert 'data-yanked="bad wheel"' in page
    assert "yankee-1.0.0" not in page  # the excluded version never reached the index
    data = json.loads((out / "simple" / "yankee" / "index.json").read_text())
    assert data["versions"] == ["1.1.0"]
    assert data["files"][0]["yanked"] == "bad wheel"


def make_wheel(path, name="demo", version="1.0", payload="Name: demo\n"):
    wheel = path / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(f"{name}-{version}.dist-info/METADATA", payload)
    return wheel


def test_extract_meta_scans_a_directory(tmp_path):
    make_wheel(tmp_path, "one", payload="Name: one\n")
    make_wheel(tmp_path, "two", payload="Name: two\n")
    result = runner.invoke(app, ["extract-meta", str(tmp_path)])
    assert result.exit_code == 0, all_output(result)
    assert (
        tmp_path / "one-1.0-py3-none-any.whl.metadata"
    ).read_bytes() == b"Name: one\n"
    assert (
        tmp_path / "two-1.0-py3-none-any.whl.metadata"
    ).read_bytes() == b"Name: two\n"
    assert "2 wheel(s)" in result.output


def test_extract_meta_accepts_an_explicit_wheel(tmp_path):
    wheel = make_wheel(tmp_path)
    result = runner.invoke(app, ["extract-meta", str(wheel)])
    assert result.exit_code == 0, all_output(result)
    assert wheel.with_name(wheel.name + ".metadata").read_bytes() == b"Name: demo\n"


def test_extract_meta_does_not_recurse(tmp_path):
    make_wheel(tmp_path, "top")
    nested = tmp_path / "nested"
    nested.mkdir()
    buried = make_wheel(nested, "buried")
    result = runner.invoke(app, ["extract-meta", str(tmp_path)])
    assert result.exit_code == 0, all_output(result)
    assert not buried.with_name(buried.name + ".metadata").exists()


def test_extract_meta_overwrites(tmp_path):
    wheel = make_wheel(tmp_path)
    sidecar = wheel.with_name(wheel.name + ".metadata")
    sidecar.write_bytes(b"stale")
    result = runner.invoke(app, ["extract-meta", str(wheel)])
    assert result.exit_code == 0, all_output(result)
    assert sidecar.read_bytes() == b"Name: demo\n"


def test_extract_meta_rejects_a_missing_path(tmp_path):
    missing = tmp_path / "absent"
    result = runner.invoke(app, ["extract-meta", str(missing)])
    assert result.exit_code == 1
    assert f"{missing} does not exist" in all_output(result)


def test_extract_meta_rejects_a_non_wheel(tmp_path):
    other = tmp_path / "notes.txt"
    other.write_text("hi")
    result = runner.invoke(app, ["extract-meta", str(other)])
    assert result.exit_code == 1
    assert f"{other} is not a wheel" in all_output(result)


def test_extract_meta_rejects_an_empty_directory(tmp_path):
    result = runner.invoke(app, ["extract-meta", str(tmp_path)])
    assert result.exit_code == 1
    assert f"no wheels in {tmp_path}" in all_output(result)


def test_extract_meta_rejects_an_unreadable_wheel(tmp_path):
    wheel = tmp_path / "broken-1.0-py3-none-any.whl"
    wheel.write_bytes(b"not a zip")
    result = runner.invoke(app, ["extract-meta", str(wheel)])
    assert result.exit_code == 1
    assert "broken-1.0-py3-none-any.whl" in all_output(result)


def test_extract_meta_requires_a_path():
    result = runner.invoke(app, ["extract-meta"])
    # exit 2 alone would also be satisfied by the command not existing at all
    assert result.exit_code == 2
    assert "Missing argument" in all_output(result)


def test_extract_meta_deduplicates_paths(tmp_path):
    make_wheel(tmp_path, "one")
    result = runner.invoke(app, ["extract-meta", str(tmp_path), str(tmp_path)])
    assert result.exit_code == 0, all_output(result)
    assert "1 wheel(s)" in result.output


def test_extract_meta_writes_nothing_when_a_later_wheel_is_unreadable(tmp_path):
    good = make_wheel(tmp_path, "aaa")
    broken = tmp_path / "zzz-1.0-py3-none-any.whl"
    broken.write_bytes(b"not a zip")
    result = runner.invoke(app, ["extract-meta", str(tmp_path)])
    assert result.exit_code == 1
    # all-or-nothing: the readable wheel sorts first but must not be written
    assert not index.metadata_path(good).exists()


def test_extract_meta_reports_an_unwritable_sidecar(tmp_path, monkeypatch):
    wheel = make_wheel(tmp_path)

    def boom(self, data):
        raise OSError("Read-only file system")

    monkeypatch.setattr("pathlib.Path.write_bytes", boom)
    result = runner.invoke(app, ["extract-meta", str(wheel)])
    assert result.exit_code == 1
    assert f"cannot write {index.metadata_path(wheel)}" in all_output(result)


def test_bare_invocation_prints_help():
    result = runner.invoke(app, [])
    assert result.exit_code != 0
    assert "extract-meta" in all_output(result)


def fake_listing(monkeypatch, **owners):
    """Stub index.fetch_repositories, recording how many times each owner is listed."""
    calls = []

    def lister(owner, token, **kwargs):
        calls.append(owner)
        return list(owners[owner])

    monkeypatch.setattr(index, "fetch_repositories", lister)
    return calls


def test_expand_splices_matches_in_place(monkeypatch):
    # explicit entries on both sides: an expansion that appended instead of
    # splicing would still satisfy the leading entry, so the trailing one is
    # what actually pins the ordering guarantee
    fake_listing(monkeypatch, org=["org/beta", "org/alpha"])
    assert _expand_patterns(("first/explicit", "org/*", "z/explicit"), (), "tok") == (
        "first/explicit",
        "org/alpha",
        "org/beta",
        "z/explicit",
    )


def test_expand_lists_each_owner_once(monkeypatch):
    calls = fake_listing(monkeypatch, Org=["org/lib-a", "org/app-b"])
    # mixed-case owners are the same owner to GitHub; one listing must serve both
    assert _expand_patterns(("Org/lib-*", "org/app-*"), (), "tok") == (
        "org/lib-a",
        "org/app-b",
    )
    assert calls == ["Org"]


def test_expand_is_case_insensitive(monkeypatch):
    fake_listing(monkeypatch, org=["org/LibOne"])
    assert _expand_patterns(("org/lib*",), (), "tok") == ("org/LibOne",)


def test_expand_case_insensitivity_covers_the_pattern(monkeypatch):
    fake_listing(monkeypatch, org=["org/libone"])
    assert _expand_patterns(("org/Lib*",), (), "tok") == ("org/libone",)


def test_expand_applies_exclusions(monkeypatch):
    fake_listing(monkeypatch, org=["org/keep", "org/secret-x"])
    assert _expand_patterns(("org/*",), ("org/secret-*",), "tok") == ("org/keep",)


def test_expand_exclusions_are_case_insensitive(monkeypatch):
    fake_listing(monkeypatch, org=["org/keep", "org/Secret-X"])
    assert _expand_patterns(("org/*",), ("ORG/secret-*",), "tok") == ("org/keep",)


def test_expand_never_excludes_an_explicit_entry(monkeypatch):
    fake_listing(monkeypatch, org=["org/other"])
    assert _expand_patterns(("org/secret-x", "org/*"), ("org/secret-*",), "tok") == (
        "org/secret-x",
        "org/other",
    )


def test_expand_deduplicates_overlapping_patterns(monkeypatch):
    fake_listing(monkeypatch, org=["org/lib-a"])
    assert _expand_patterns(("org/*", "org/lib-*"), (), "tok") == ("org/lib-a",)


def test_expand_reports_only_newly_added_repositories(monkeypatch, capsys):
    # the second pattern re-matches what the first already claimed; reporting
    # its match count would promise more repositories than end up indexed
    fake_listing(monkeypatch, org=["org/lib-a", "org/lib-b", "org/app-c"])
    assert _expand_patterns(("org/*", "org/lib-*"), (), "tok") == (
        "org/app-c",
        "org/lib-a",
        "org/lib-b",
    )
    # capsys, not CliRunner: this asserts on stderr *specifically*, so dropping
    # err=True fails here. result.stderr cannot do that portably -- click < 8.2
    # merges the streams by default and raises on .stderr, which is why
    # all_output() exists, and the lowest-direct CI leg resolves such a click.
    captured = capsys.readouterr()
    assert "expanded 'org/*' to 3 repositories" in captured.err
    assert "expanded 'org/lib-*' to 0 repositories" in captured.err
    assert "expanded" not in captured.out


def test_expand_rejects_a_pattern_matching_nothing(monkeypatch):
    fake_listing(monkeypatch, org=["org/one"])
    with pytest.raises(ConfigError, match="no repositories matched 'org/zzz-\\*'"):
        _expand_patterns(("org/zzz-*",), (), "tok")


def test_expand_distinguishes_fully_excluded_from_unmatched(monkeypatch):
    # blaming the pattern here would send the user hunting for a typo in a
    # pattern that matched fine; the exclusion is what emptied it
    fake_listing(monkeypatch, org=["org/one"])
    with pytest.raises(ConfigError, match="every repository matching 'org/\\*'"):
        _expand_patterns(("org/*",), ("org/*",), "tok")


def test_expand_names_an_owner_that_does_not_exist(monkeypatch):
    def missing(owner, token, **kwargs):
        raise urllib.error.HTTPError(f"https://api/{owner}", 404, "nope", {}, None)

    monkeypatch.setattr(index, "fetch_repositories", missing)
    with pytest.raises(ConfigError, match="'typo' is not a visible organization"):
        _expand_patterns(("typo/*",), (), "tok")


def test_expand_reraises_a_non_404_listing_error(monkeypatch):
    def forbidden(owner, token, **kwargs):
        raise urllib.error.HTTPError(f"https://api/{owner}", 403, "no", {}, None)

    monkeypatch.setattr(index, "fetch_repositories", forbidden)
    with pytest.raises(urllib.error.HTTPError):
        _expand_patterns(("org/*",), (), "tok")


def test_expand_reports_each_expansion(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        index, "fetch_repositories", lambda owner, token, **kw: ["org/one"]
    )
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    result = runner.invoke(app, ["index", "org/*", "--token", "x"])
    assert result.exit_code == 0, all_output(result)
    assert "expanded 'org/*' to 1 repositories" in all_output(result)


def releases_with(name, url_repo):
    """A one-release payload shipping a single wheel named ``name``."""
    return [
        {
            "tag_name": "v1.0.0",
            "assets": [
                {
                    "name": name,
                    "browser_download_url": (
                        f"https://github.com/{url_repo}/releases/download/v1.0.0/{name}"
                    ),
                },
            ],
        },
    ]


def test_cli_config_excludes_repositories_from_an_expansion(tmp_path, monkeypatch):
    # end-to-end: proves build_index actually hands exclude_repositories to
    # _expand_patterns. A unit test on _expand_patterns cannot see that wiring.
    monkeypatch.setattr(
        index,
        "fetch_repositories",
        lambda owner, token, **kw: ["org/public", "org/secret-internal"],
    )
    by_repo = {
        "org/public": releases_with("keeper-1.0.0-py3-none-any.whl", "org/public"),
        "org/secret-internal": releases_with(
            "hushhush-1.0.0-py3-none-any.whl", "org/secret-internal"
        ),
    }
    monkeypatch.setattr(
        index, "fetch_releases", lambda repo, token: [dict(r) for r in by_repo[repo]]
    )
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    cfg = config_file(
        tmp_path,
        "repositories: [org/*]\nexclude_repositories: [org/secret-*]\n",
    )
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    assert (out / "simple" / "keeper").is_dir()
    assert not (out / "simple" / "hushhush").exists()
    assert "wrote index for 1 project(s)" in result.output


def test_cli_expansion_order_decides_a_duplicate_filename(tmp_path, monkeypatch):
    # the whole reason expansions are sorted and spliced in place: duplicate
    # filenames across repositories resolve first-occurrence-wins, so the
    # alphabetically-first repository's copy is the one that gets indexed
    duplicate = "twinned-1.0.0-py3-none-any.whl"
    monkeypatch.setattr(
        index,
        "fetch_repositories",
        lambda owner, token, **kw: ["org/zeta", "org/alpha"],
    )
    monkeypatch.setattr(
        index,
        "fetch_releases",
        lambda repo, token: [dict(r) for r in releases_with(duplicate, repo)],
    )
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    out = tmp_path / "site"
    result = runner.invoke(app, ["index", "org/*", "--out", str(out), "--token", "x"])
    assert result.exit_code == 0, all_output(result)
    page = (out / "simple" / "twinned" / "index.html").read_text()
    assert "org/alpha/releases" in page
    assert "org/zeta/releases" not in page
    assert f"duplicate asset {duplicate} ignored" in all_output(result)


def test_resolve_rejects_a_pattern_in_the_environment():
    with pytest.raises(ConfigError, match="may not be a pattern"):
        resolve(env_repo="org/*")


def test_resolve_accepts_a_pattern_argument():
    assert resolve(["org/*"]).repositories == ("org/*",)


def test_cli_reports_a_pattern_matching_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(
        index, "fetch_repositories", lambda owner, token, **kw: ["org/one"]
    )
    result = runner.invoke(
        app, ["index", "org/zzz-*", "--out", str(tmp_path), "--token", "x"]
    )
    assert result.exit_code == 1
    assert "no repositories matched 'org/zzz-*'" in all_output(result)


def test_cli_reports_a_listing_failure(tmp_path, monkeypatch):
    import urllib.error

    def boom(owner, token, **kwargs):
        raise urllib.error.URLError("no route to host")

    monkeypatch.setattr(index, "fetch_repositories", boom)
    result = runner.invoke(
        app, ["index", "org/*", "--out", str(tmp_path), "--token", "x"]
    )
    assert result.exit_code == 1
    assert "listing repositories failed" in all_output(result)


def test_cli_unknown_target_fails_before_the_build(tmp_path, monkeypatch):
    def explode(repo, token):
        raise AssertionError("the build must not start with an unknown target")

    monkeypatch.setattr(index, "fetch_releases", explode)
    result = runner.invoke(
        app,
        ["index", "a/b", "--out", str(tmp_path), "--token", "x", "--target", "nope"],
    )
    assert result.exit_code == 1
    assert "unknown target 'nope'; available: " in all_output(result)
    assert not (tmp_path / "simple").exists()


def test_cli_runs_the_selected_target(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    result = runner.invoke(
        app,
        [
            "index",
            "a/b",
            "--out",
            str(tmp_path / "site"),
            "--token",
            "x",
            "--target",
            "cloudflare",
        ],
    )
    assert result.exit_code == 0, all_output(result)
    assert (tmp_path / "site" / "_headers").exists()


def test_cli_target_out_receives_operator_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    ops = tmp_path / "ops"
    result = runner.invoke(
        app,
        [
            "index",
            "a/b",
            "--out",
            str(tmp_path / "site"),
            "--token",
            "x",
            "--target",
            "nginx",
            "--target-out",
            str(ops),
        ],
    )
    assert result.exit_code == 0, all_output(result)
    assert (ops / "ghr-pypi.conf").exists()
    assert not (tmp_path / "site" / "ghr-pypi.conf").exists()


def test_cli_default_target_writes_no_artifacts(tmp_path, monkeypatch):
    # assert the absence of *any* artifact in both directories, not one
    # filename in one of them: a default of "nginx" writes nothing named
    # _headers and would sail past a narrower check while dropping a server
    # snippet into the working directory
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    out = tmp_path / "site"
    ops = tmp_path / "ops"
    result = runner.invoke(
        app,
        ["index", "a/b", "--out", str(out), "--token", "x", "--target-out", str(ops)],
    )
    assert result.exit_code == 0, all_output(result)
    # write_site owns everything under out; the target must add nothing beside it
    assert sorted(p.name for p in out.iterdir()) == ["index.html", "simple"]
    assert list(ops.iterdir()) == []
    assert "for the" not in all_output(result)


def test_cli_target_from_a_config_file(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    cfg = config_file(tmp_path, "repositories: [a/b]\ntarget: cloudflare\n")
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    assert (out / "_headers").exists()


def test_cli_target_out_is_allowed_with_a_config(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    cfg = config_file(tmp_path, "repositories: [a/b]\ntarget: nginx\n")
    ops = tmp_path / "ops"
    result = runner.invoke(
        app,
        [
            "index",
            "--config",
            str(cfg),
            "--out",
            str(tmp_path / "site"),
            "--token",
            "x",
            "--target-out",
            str(ops),
        ],
    )
    assert result.exit_code == 0, all_output(result)
    assert (ops / "ghr-pypi.conf").exists()


def test_cli_reports_each_artifact_it_wrote(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    ops = tmp_path / "ops"
    result = runner.invoke(
        app,
        [
            "index",
            "a/b",
            "--out",
            str(tmp_path / "site"),
            "--token",
            "x",
            "--target",
            "nginx",
            "--target-out",
            str(ops),
        ],
    )
    assert result.exit_code == 0, all_output(result)
    assert f"wrote {ops / 'ghr-pypi.conf'} for the nginx target" in all_output(result)


def test_cli_unwritable_target_out_fails_before_the_build(tmp_path, monkeypatch):
    # the same failure shape the early get_target resolve prevents: knowable
    # from the arguments, so it must not surface after the whole site is built
    def explode(repo, token):
        raise AssertionError("the build must not start with an unusable --target-out")

    monkeypatch.setattr(index, "fetch_releases", explode)
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    result = runner.invoke(
        app,
        [
            "index",
            "a/b",
            "--out",
            str(tmp_path / "site"),
            "--token",
            "x",
            "--target",
            "nginx",
            "--target-out",
            str(blocker / "ops"),
        ],
    )
    assert result.exit_code == 1
    assert "cannot create --target-out" in all_output(result)
    assert not (tmp_path / "site").exists()


def _target_run(
    tmp_path, monkeypatch, target, *, config=None, releases=None, fetch=None
):
    """Run a build whose target is ``target``, stubbing out the network.

    Always passes --target-out. Its default is the working directory, so a
    test double that writes an artifact would otherwise drop it in the repo
    root for the driver to commit by accident.

    ``config`` routes the run through a config file instead of the command
    line — the only way to ask for an asset mode that has no flag. The
    repository and the target then come from that file, because the CLI
    refuses both beside --config.
    """
    monkeypatch.setattr(
        index, "fetch_releases", fetch or fetch_stub(releases or FIXTURE_RELEASES)
    )
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    monkeypatch.setattr("ghr_pypi.cli.get_target", lambda name: target)
    source = ["--config", str(config)] if config else ["a/b", "--target", target.name]
    return runner.invoke(
        app,
        [
            "index",
            *source,
            "--out",
            str(tmp_path / "site"),
            "--token",
            "x",
            "--target-out",
            str(tmp_path / "ops"),
        ],
    )


def test_cli_reports_a_failing_target(tmp_path, monkeypatch):
    class Boom:
        name = "cloudflare"

        def emit(self, site):
            raise OSError("disk full")

    result = _target_run(tmp_path, monkeypatch, Boom())
    assert result.exit_code == 1
    assert "cloudflare target failed: disk full" in all_output(result)


def test_cli_catches_a_generator_targets_deferred_failure(tmp_path, monkeypatch):
    # a generator defers its writes to whenever the caller iterates. If the
    # CLI iterated lazily while reporting, the write — and its OSError — would
    # land outside the error handling, after the success line was printed.
    class Lazy:
        name = "lazy"

        def emit(self, site):
            def generate():
                yield site.target_dir / "first.conf"
                raise OSError("disk full")

            return generate()

    result = _target_run(tmp_path, monkeypatch, Lazy())
    assert result.exit_code == 1
    assert "lazy target failed: disk full" in all_output(result)
    # the traceback-and-claim-success failure mode this guards
    assert "Traceback" not in all_output(result)
    assert "wrote index for" not in all_output(result)


def test_cli_rejects_a_target_returning_no_paths(tmp_path, monkeypatch):
    # the shape a plugin author gets by forgetting the return statement
    class Forgetful:
        name = "forgetful"

        def emit(self, site):
            (site.target_dir / "artifact.conf").write_text("hi")

    result = _target_run(tmp_path, monkeypatch, Forgetful())
    assert result.exit_code == 1
    assert (
        "forgetful target returned NoneType, expected a sequence of paths"
        in all_output(result)
    )
    assert "Traceback" not in all_output(result)


def _asset(name, asset_id):
    """A release asset carrying the API url redirect mode needs."""
    return {
        "name": name,
        "browser_download_url": (
            f"https://github.com/a/b/releases/download/demo-lib-v1.0.0/{name}"
        ),
        **(
            {"url": f"https://api.github.com/repos/a/b/releases/assets/{asset_id}"}
            if asset_id is not None
            else {}
        ),
    }


WHEEL = "ghr_pypi_demo_lib-1.0.0-py3-none-any.whl"


def redirect_releases(*assets):
    return [{"tag_name": "demo-lib-v1.0.0", "assets": list(assets)}]


SIDECAR_RELEASES = redirect_releases(
    _asset(WHEEL, 11),
    _asset(f"{WHEEL}.metadata", 12),
    _asset("ghr_pypi_demo_lib-1.0.0.tar.gz", 13),
)
"""Every wheel has a sidecar, so nothing needs downloading to extract."""


def redirect_config(tmp_path, extra=""):
    return config_file(
        tmp_path,
        "repositories: [a/b]\nassets: redirect\ntarget: cloudflare\n" + extra,
    )


def test_cli_refuses_redirect_on_a_target_that_cannot_serve_it(tmp_path, monkeypatch):
    # knowable from the arguments alone, so it must not surface after every
    # wheel has been downloaded and the whole site written
    class Plain:
        name = "nginx"

        def emit(self, site):
            raise AssertionError("the build must not start")

    def explode(repo, token):
        raise AssertionError("the build must not start")

    config = config_file(
        tmp_path, "repositories: [a/b]\nassets: redirect\ntarget: nginx\n"
    )
    result = _target_run(tmp_path, monkeypatch, Plain(), config=config, fetch=explode)
    assert result.exit_code == 1
    output = all_output(result)
    assert "target 'nginx' cannot serve 'assets: redirect'" in output
    # every registered target that declares the attribute, in order — the real
    # nginx target now declares it, so a bare "cloudflare" here would pass on a
    # substring while saying nothing. `Plain` above is a stand-in for a target
    # that does not, which is what the refusal is about.
    assert "targets that can: cloudflare, nginx" in output
    assert not (tmp_path / "site").exists()
    assert "Traceback" not in output


def test_config_auth_defaults_to_basic(tmp_path):
    cfg = resolve(config=redirect_config(tmp_path))
    assert cfg.auth == "basic"
    assert cfg.gate_repository is None


def test_config_accepts_github_auth_with_a_gate(tmp_path):
    cfg = resolve(
        config=redirect_config(tmp_path, "auth: github\ngate_repository: o/idx\n")
    )
    assert cfg.auth == "github"
    assert cfg.gate_repository == "o/idx"


def test_config_rejects_an_unknown_auth_mode(tmp_path):
    with pytest.raises(ConfigError, match="'auth' must be one of basic, github"):
        resolve(config=redirect_config(tmp_path, "auth: token\n"))


def test_config_rejects_github_auth_outside_redirect_mode(tmp_path):
    config = config_file(
        tmp_path, "repositories: [a/b]\ntarget: cloudflare\nauth: github\n"
    )
    with pytest.raises(
        ConfigError, match="'auth: github' only applies when 'assets' is redirect"
    ):
        resolve(config=config)


def test_config_rejects_a_gate_without_github_auth(tmp_path):
    with pytest.raises(
        ConfigError, match="'gate_repository' only applies when 'auth' is github"
    ):
        resolve(config=redirect_config(tmp_path, "gate_repository: o/idx\n"))


@pytest.mark.parametrize(
    "gate", ["idx", "o/idx/extra", "o/..", "../idx", "o/", "[1, 2]"]
)
def test_config_rejects_a_gate_that_is_not_a_repository(tmp_path, gate):
    with pytest.raises(ConfigError, match="is not OWNER/NAME"):
        resolve(
            config=redirect_config(tmp_path, f"auth: github\ngate_repository: {gate}\n")
        )


def test_cli_refuses_github_auth_on_a_target_that_cannot_serve_it(
    tmp_path, monkeypatch
):
    class Plain:
        name = "nginx"
        supports_redirect = True

        def emit(self, site):
            raise AssertionError("the build must not start")

    def explode(repo, token):
        raise AssertionError("the build must not start")

    config = config_file(
        tmp_path,
        "repositories: [a/b]\nassets: redirect\ntarget: nginx\nauth: github\n"
        "gate_repository: o/idx\n",
    )
    result = _target_run(tmp_path, monkeypatch, Plain(), config=config, fetch=explode)
    assert result.exit_code == 1
    output = all_output(result)
    assert "target 'nginx' cannot serve 'auth: github'" in output
    assert "targets that can: cloudflare" in output
    assert not (tmp_path / "site").exists()


def test_cli_github_auth_defaults_the_gate_from_the_actions_env(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "demoply-org/index")
    result = _target_run(
        tmp_path,
        monkeypatch,
        get_target("cloudflare"),
        config=redirect_config(tmp_path, "auth: github\n"),
        releases=SIDECAR_RELEASES,
    )
    assert result.exit_code == 0, all_output(result)
    worker = (tmp_path / "site" / "_worker.js").read_text()
    assert 'const AUTH_MODE = "github";' in worker
    assert 'const GATE_REPO = "demoply-org/index";' in worker


def test_cli_github_auth_without_any_gate_exits_before_building(tmp_path, monkeypatch):
    def explode(repo, token):
        raise AssertionError("the build must not start")

    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    result = _target_run(
        tmp_path,
        monkeypatch,
        get_target("cloudflare"),
        config=redirect_config(tmp_path, "auth: github\n"),
        fetch=explode,
    )
    assert result.exit_code == 1
    assert "'auth: github' needs 'gate_repository'" in all_output(result)
    assert not (tmp_path / "site").exists()


def test_cli_github_auth_rejects_a_malformed_actions_repository(tmp_path, monkeypatch):
    def explode(repo, token):
        raise AssertionError("the build must not start")

    monkeypatch.setenv("GITHUB_REPOSITORY", "not-a-slug")
    result = _target_run(
        tmp_path,
        monkeypatch,
        get_target("cloudflare"),
        config=redirect_config(tmp_path, "auth: github\n"),
        fetch=explode,
    )
    assert result.exit_code == 1
    assert "GITHUB_REPOSITORY 'not-a-slug' is not OWNER/NAME" in all_output(result)


def test_cli_redirect_writes_the_manifest_and_the_worker(tmp_path, monkeypatch):
    result = _target_run(
        tmp_path,
        monkeypatch,
        get_target("cloudflare"),
        config=redirect_config(tmp_path),
        releases=SIDECAR_RELEASES,
    )
    assert result.exit_code == 0, all_output(result)
    site = tmp_path / "site"
    manifest = json.loads((site / "_assets" / "manifest.json").read_text())
    assert manifest["assets"]["11"] == {
        "repo": "a/b",
        "filename": WHEEL,
        "metadata_id": "12",
    }
    assert (site / "_worker.js").exists()
    # the index must actually point at the redirector, not at GitHub
    page = (site / "simple" / "ghr-pypi-demo-lib" / "index.html").read_text()
    assert f"../../_assets/11/{WHEEL}" in page
    assert "https://github.com/a/b/releases/download" not in page


def test_cli_redirect_extracts_metadata_for_sidecarless_wheels(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        index,
        "extract_missing_metadata",
        lambda projects, out, token: calls.append((sorted(projects), out, token)),
    )
    result = _target_run(
        tmp_path,
        monkeypatch,
        get_target("cloudflare"),
        config=redirect_config(tmp_path),
        releases=redirect_releases(_asset(WHEEL, 11)),
    )
    assert result.exit_code == 0, all_output(result)
    assert calls == [(["ghr-pypi-demo-lib"], tmp_path / "site", "x")]


def test_cli_redirect_warn_warns_instead_of_downloading(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        index, "extract_missing_metadata", lambda *args: calls.append(args)
    )
    result = _target_run(
        tmp_path,
        monkeypatch,
        get_target("cloudflare"),
        config=redirect_config(tmp_path, "missing_metadata: warn\n"),
        releases=redirect_releases(_asset(WHEEL, 11)),
    )
    assert result.exit_code == 0, all_output(result)
    assert calls == []
    assert "warning: a/b: 1 of 1 wheels have no .metadata asset" in all_output(result)
    assert (tmp_path / "site" / "_assets" / "manifest.json").exists()


def test_cli_redirect_rejects_a_bad_entry_before_downloading(tmp_path, monkeypatch):
    # redirect_urls runs before extract_missing_metadata precisely so an entry
    # GitHub gave no API url is refused before a single wheel is fetched. The
    # sidecar-less wheel below is what a swapped order would download first.
    calls = []
    monkeypatch.setattr(
        index, "extract_missing_metadata", lambda *args: calls.append(args)
    )
    result = _target_run(
        tmp_path,
        monkeypatch,
        get_target("cloudflare"),
        config=redirect_config(tmp_path),
        releases=redirect_releases(
            _asset(WHEEL, 11),
            _asset("ghr_pypi_demo_lib-1.0.0.tar.gz", None),
        ),
    )
    assert result.exit_code == 1
    output = all_output(result)
    assert "redirect mode cannot serve it" in output
    assert calls == [], "a malformed entry must fail before anything is downloaded"
    assert "Traceback" not in output


def test_cli_redirect_reports_a_download_failure(tmp_path, monkeypatch):
    # defence in depth: extract_missing_metadata warns and continues on the
    # OSError subclasses a download actually raises, so nothing in the happy
    # path reaches this handler today. It exists so that if that ever changes
    # the operator gets a message instead of a traceback.
    def boom(projects, out, token):
        raise urllib.error.URLError("connection reset")

    monkeypatch.setattr(index, "extract_missing_metadata", boom)
    result = _target_run(
        tmp_path,
        monkeypatch,
        get_target("cloudflare"),
        config=redirect_config(tmp_path),
        releases=redirect_releases(_asset(WHEEL, 11)),
    )
    assert result.exit_code == 1
    assert "downloading a release asset failed" in all_output(result)
    assert "Traceback" not in all_output(result)


def test_webhook_writes_a_deployable_receiver(tmp_path):
    out = tmp_path / "hook"
    result = runner.invoke(app, ["webhook", "--index-repo", "o/idx", "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    packaged = (
        resources.files("ghr_pypi")
        .joinpath("webhook_worker.js")
        .read_text(encoding="utf-8")
    )
    assert (out / "worker.js").read_text(encoding="utf-8") == packaged
    wrangler = (out / "wrangler.toml").read_text(encoding="utf-8")
    assert 'main = "worker.js"' in wrangler
    assert 'INDEX_REPO = "o/idx"' in wrangler
    assert (out / "SETUP.md").exists()


def test_webhook_does_not_write_the_redirector(tmp_path):
    # The two Workers are one careless resources.files(...) argument apart.
    out = tmp_path / "hook"
    runner.invoke(app, ["webhook", "--index-repo", "o/idx", "--out", str(out)])
    redirector = (
        resources.files("ghr_pypi.targets")
        .joinpath("_worker.js")
        .read_text(encoding="utf-8")
    )
    assert (out / "worker.js").read_text(encoding="utf-8") != redirector


def test_webhook_echoes_every_written_path(tmp_path):
    out = tmp_path / "hook"
    result = runner.invoke(app, ["webhook", "--index-repo", "o/idx", "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    output = all_output(result)
    for name in ("worker.js", "wrangler.toml", "SETUP.md"):
        assert f"wrote {out / name}" in output
    # and a closing line naming the bundle, as `index` and `extract-meta` do
    assert f"wrote a webhook receiver for o/idx to {out}" in output


def test_webhook_defaults_out_to_webhook(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["webhook", "--index-repo", "o/idx"])
    assert result.exit_code == 0, all_output(result)
    assert (tmp_path / "webhook" / "worker.js").exists()
    assert (tmp_path / "webhook" / "wrangler.toml").exists()
    assert (tmp_path / "webhook" / "SETUP.md").exists()


def test_webhook_setup_documents_worker_commands_not_pages_commands(tmp_path):
    # This is a standalone Worker; the `wrangler pages ...` family the
    # redirector's SETUP.md uses would bind secrets to a Pages project that
    # does not exist here, leaving the receiver unconfigured — a 500 on every
    # delivery. The order is the inverse of the redirector's for the same
    # reason: `wrangler secret put` deploys a new version immediately, so it
    # goes after `wrangler deploy`, whereas running it first would offer to
    # create a placeholder Worker (and a non-interactive shell would accept).
    out = tmp_path / "hook"
    result = runner.invoke(app, ["webhook", "--index-repo", "o/idx", "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    setup = (out / "SETUP.md").read_text(encoding="utf-8")
    # every command the operator is told to run, in the order it appears
    commands = [
        line.strip()
        for block in setup.split("```")[1::2]
        for line in block.splitlines()
        if line.strip()
    ]
    assert commands == [
        "wrangler deploy",
        "wrangler secret put WEBHOOK_SECRET",
        "wrangler secret put GHR_PYPI_TOKEN",
    ]
    assert "o/idx" in setup
    assert "contents: write" in setup
    # the hook has to be scoped to releases, and the payload URL is the point
    assert "Releases" in setup


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        # each case is pinned to the guard that must reject it: three guards
        # reject overlapping sets, so asserting only the exit code lets any one
        # of them be deleted without a test noticing
        ("nope", "is not OWNER/NAME"),
        ("", "is not OWNER/NAME"),
        ("*/idx", "must name one repository, not a pattern"),
        ("o/id*", "must name one repository, not a pattern"),
        ("o/lib-[ab]", "must name one repository, not a pattern"),
        ("o/i dx", "is not a GitHub repository name"),
        ('o/i"dx', "is not a GitHub repository name"),
        # valid TOML that quietly gains a key — the reason the shape guard
        # exists rather than trusting check_slug
        ('o/i"\nevil_key = "pwned', "is not a GitHub repository name"),
        ("o/idx\nx = 1", "is not a GitHub repository name"),
        # the receiver refuses a dot segment outright; so does this, rather
        # than shipping a wrangler.toml it will answer every delivery with 500
        ("o/..", "is not a GitHub repository name"),
        ("o/.", "is not a GitHub repository name"),
        ("./idx", "is not a GitHub repository name"),
    ],
)
def test_webhook_rejects_a_bad_index_repo(tmp_path, value, reason):
    result = runner.invoke(
        app, ["webhook", "--index-repo", value, "--out", str(tmp_path / "hook")]
    )
    assert result.exit_code == 1
    assert not (tmp_path / "hook").exists()
    assert reason in all_output(result)
    assert "Traceback" not in all_output(result)


def test_webhook_reports_an_uncreatable_out_directory(tmp_path, monkeypatch):
    def boom(self, *args, **kwargs):
        raise OSError("Read-only file system")

    monkeypatch.setattr("pathlib.Path.mkdir", boom)
    out = tmp_path / "hook"
    result = runner.invoke(app, ["webhook", "--index-repo", "o/idx", "--out", str(out)])
    assert result.exit_code == 1
    assert f"cannot create --out {out}" in all_output(result)
    assert "Traceback" not in all_output(result)


def test_webhook_reports_an_unwritable_file(tmp_path, monkeypatch):
    def boom(self, *args, **kwargs):
        raise OSError("Read-only file system")

    monkeypatch.setattr("pathlib.Path.write_text", boom)
    out = tmp_path / "hook"
    result = runner.invoke(app, ["webhook", "--index-repo", "o/idx", "--out", str(out)])
    assert result.exit_code == 1
    assert f"cannot write {out / 'worker.js'}" in all_output(result)
    assert "Traceback" not in all_output(result)


def test_webhook_requires_an_index_repo(tmp_path):
    result = runner.invoke(app, ["webhook", "--out", str(tmp_path / "hook")])
    assert result.exit_code == 2


LOCAL_WHEEL = "mirrored-7.0.0-py3-none-any.whl"


def files_config(tmp_path, extra=""):
    """A config beside a dist/ directory holding one real wheel."""
    dist = tmp_path / "dist"
    dist.mkdir(exist_ok=True)
    (dist / LOCAL_WHEEL).write_bytes(build_wheel_bytes())
    return config_file(tmp_path, f"files: [dist]\n{extra}")


def no_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("a files-only build must not touch the network")

    monkeypatch.setattr(index, "fetch_releases", boom)
    monkeypatch.setattr(index, "fetch_repositories", boom)


def test_resolve_files_only_ignores_the_environment(tmp_path):
    cfg = resolve(config=files_config(tmp_path), env_repo="host/site")
    assert cfg.repositories == ()
    assert len(cfg.files) == 1
    # the URL is still derived from the environment, as for any config
    assert cfg.url == "https://host.github.io/site/"


def test_cli_files_only_needs_no_token(tmp_path, monkeypatch):
    monkeypatch.delenv("GHR_PYPI_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "host/site")
    no_network(monkeypatch)
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(files_config(tmp_path)), "--out", str(out)]
    )
    assert result.exit_code == 0, all_output(result)
    assert (out / "files" / "mirrored" / LOCAL_WHEEL).is_file()
    assert (out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata").is_file()
    page = json.loads((out / "simple" / "mirrored" / "index.json").read_text())
    (entry,) = page["files"]
    assert entry["url"] == f"../../files/mirrored/{LOCAL_WHEEL}"
    assert entry["hashes"]["sha256"]
    assert "sha256" in entry["core-metadata"]
    assert "warning" not in all_output(result)


def test_cli_files_metadata_false_writes_no_sidecar(tmp_path, monkeypatch):
    no_network(monkeypatch)
    out = tmp_path / "site"
    cfg = files_config(tmp_path, "metadata: false\n")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    assert not (out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata").exists()


def test_cli_token_still_required_with_repositories(tmp_path, monkeypatch):
    monkeypatch.delenv("GHR_PYPI_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    cfg = files_config(tmp_path, "repositories: [a/b]\n")
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(tmp_path / "site")]
    )
    assert result.exit_code == 1
    assert "provide --token or set GHR_PYPI_TOKEN" in all_output(result)


@pytest.mark.parametrize("assets", ["link", "mirror"])
def test_cli_mixed_sources(tmp_path, monkeypatch, assets):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")

    calls = []

    def fake_mirror(projects, out_dir, token, **kwargs):
        # what the real one does to an entry, minus the download: it is handed
        # every entry and must leave the local ones alone
        calls.append(
            sorted(
                (entry["filename"], index.is_local(entry))
                for files in projects.values()
                for entry in files
            )
        )
        for project, files in projects.items():
            for entry in files:
                if not index.is_local(entry):
                    entry["sha256"] = "feedface"
                    entry["url"] = f"../../files/{project}/{entry['filename']}"

    monkeypatch.setattr(index, "mirror_files", fake_mirror)
    cfg = files_config(
        tmp_path, f"repositories: [a/b]\nassets: {assets}\nmetadata: false\n"
    )
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    assert "wrote index for 3 project(s)" in result.output
    assert (out / "files" / "mirrored" / LOCAL_WHEEL).is_file()
    # the local entry is served from files/ under either mode
    page = json.loads((out / "simple" / "mirrored" / "index.json").read_text())
    (local,) = page["files"]
    assert local["url"] == f"../../files/mirrored/{LOCAL_WHEEL}"
    assert local["hashes"]["sha256"] not in ("feedface", "cafef00d")
    # ...while the GitHub ones go wherever the mode sends them
    page = json.loads((out / "simple" / "ghr-pypi-demo-app" / "index.json").read_text())
    (remote,) = page["files"]
    app_wheel = "ghr_pypi_demo_app-1.0.0-py3-none-any.whl"
    if assets == "mirror":
        assert calls == [
            [
                (app_wheel, False),
                ("ghr_pypi_demo_lib-1.0.0-py3-none-any.whl", False),
                ("ghr_pypi_demo_lib-1.0.0.tar.gz", False),
                (LOCAL_WHEEL, True),
            ]
        ]
        assert remote["url"] == f"../../files/ghr-pypi-demo-app/{app_wheel}"
        assert remote["hashes"] == {"sha256": "feedface"}
    else:
        assert calls == []
        assert remote["url"].startswith("https://github.com/")


def test_cli_redirect_with_local_files(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg = files_config(tmp_path, "assets: redirect\ntarget: nginx\n")
    out = tmp_path / "site"
    result = runner.invoke(
        app,
        [
            "index",
            "--config",
            str(cfg),
            "--out",
            str(out),
            "--target-out",
            str(tmp_path / "ops"),
        ],
    )
    assert result.exit_code == 0, all_output(result)
    assert json.loads((out / "_assets" / "manifest.json").read_text())["assets"] == {}
    assert (out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata").is_file()
    # the copied wheel is a real file outside /_assets/, so the snippet has to
    # gate it too
    conf = (tmp_path / "ops" / "ghr-pypi.conf").read_text(encoding="utf-8")
    assert "location ^~ /files/" in conf


def test_cli_reports_an_unreadable_local_file(tmp_path, monkeypatch):
    no_network(monkeypatch)

    def gone(*args, **kwargs):
        raise index.LocalFileError("gone")

    monkeypatch.setattr(index, "collect_projects", gone)
    result = runner.invoke(
        app,
        [
            "index",
            "--config",
            str(files_config(tmp_path)),
            "--out",
            str(tmp_path / "site"),
        ],
    )
    assert result.exit_code == 1, all_output(result)
    assert "error: reading a local file failed: gone" in all_output(result)


@pytest.mark.parametrize(
    "text, local_wins",
    [
        ("files: [dist]\nrepositories: [a/b]\n", True),
        ("repositories: [a/b]\nfiles: [dist]\n", False),
    ],
)
def test_cli_key_order_decides_a_duplicate(tmp_path, monkeypatch, text, local_wins):
    name = "ghr_pypi_demo_lib-1.0.0-py3-none-any.whl"
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / name).write_bytes(build_wheel_bytes())
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    out = tmp_path / "site"
    result = runner.invoke(
        app,
        [
            "index",
            "--config",
            str(config_file(tmp_path, text + "metadata: false\n")),
            "--out",
            str(out),
            "--token",
            "x",
        ],
    )
    assert result.exit_code == 0, all_output(result)
    page = json.loads((out / "simple" / "ghr-pypi-demo-lib" / "index.json").read_text())
    (entry,) = [f for f in page["files"] if f["filename"] == name]
    assert entry["url"].startswith("../../files/") is local_wins
    assert f"duplicate asset {name} ignored" in all_output(result)


def test_cli_empty_index_names_files(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg = files_config(tmp_path, 'exclude:\n  mirrored: ["7.0.0"]\n')
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(tmp_path / "site")]
    )
    assert result.exit_code == 1
    assert "no package assets found in 'files'; refusing" in all_output(result)


def test_cli_reports_a_local_file_that_vanished(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg = files_config(tmp_path)

    def gone(*args, **kwargs):
        raise FileNotFoundError("dist/x.whl")

    monkeypatch.setattr(index, "copy_local_files", gone)
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(tmp_path / "site")]
    )
    assert result.exit_code == 1
    assert "error: copying a local file failed" in all_output(result)


def test_cli_does_not_call_a_network_timeout_a_local_file_failure(
    tmp_path, monkeypatch
):
    # TimeoutError is an OSError that is not a URLError; hash_url can raise it
    # from inside collect_projects, in a build with no local file at all
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))

    def timed_out(url):
        raise TimeoutError("timed out")

    monkeypatch.setattr(index, "hash_url", timed_out)
    result = runner.invoke(
        app, ["index", "a/b", "--out", str(tmp_path / "site"), "--token", "x"]
    )
    assert result.exit_code == 1
    assert "reading a local file failed" not in all_output(result)
    assert "error: downloading a release asset failed: timed out" in all_output(result)
    assert isinstance(result.exception, SystemExit), result.exception


def test_cli_reports_an_unwritable_local_sidecar(tmp_path, monkeypatch):
    no_network(monkeypatch)
    out = tmp_path / "site"
    # a directory where the sidecar goes: the write fails for real
    (out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata").mkdir(parents=True)
    result = runner.invoke(
        app, ["index", "--config", str(files_config(tmp_path)), "--out", str(out)]
    )
    assert result.exit_code == 1, all_output(result)
    assert "error: writing metadata for a local file failed: " in all_output(result)
    assert isinstance(result.exception, SystemExit), result.exception


def test_cli_redirect_mixes_github_assets_and_local_files(tmp_path, monkeypatch):
    cfg = files_config(
        tmp_path,
        "repositories: [a/b]\nassets: redirect\ntarget: nginx\n"
        "missing_metadata: warn\n",
    )
    result = _target_run(
        tmp_path,
        monkeypatch,
        get_target("nginx"),
        config=cfg,
        releases=redirect_releases(_asset(WHEEL, 11)),
    )
    assert result.exit_code == 0, all_output(result)
    site = tmp_path / "site"
    # only the GitHub asset is redirected...
    manifest = json.loads((site / "_assets" / "manifest.json").read_text())
    assert manifest["assets"] == {"11": {"repo": "a/b", "filename": WHEEL}}
    # ...the local file is a real file in the site, sidecar and all
    assert (site / "files" / "mirrored" / LOCAL_WHEEL).is_file()
    assert (site / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata").is_file()
    assert not (site / "_assets" / "11").exists()
    page = (site / "simple" / "mirrored" / "index.html").read_text()
    assert f'href="../../files/mirrored/{LOCAL_WHEEL}#sha256=' in page
    page = (site / "simple" / "ghr-pypi-demo-lib" / "index.html").read_text()
    assert f'href="../../_assets/11/{WHEEL}' in page
    assert "https://github.com/a/b/releases/download" not in page
    # the warning counts GitHub wheels only: the local one has its sidecar
    assert "warning: a/b: 1 of 1 wheels have no .metadata asset" in all_output(result)
    conf = (tmp_path / "ops" / "ghr-pypi.conf").read_text(encoding="utf-8")
    assert "location ^~ /files/" in conf
    assets_conf = (tmp_path / "ops" / "ghr-pypi-assets.conf").read_text(
        encoding="utf-8"
    )
    assert f"/_assets/11/{WHEEL}" in assets_conf
    assert LOCAL_WHEEL not in assets_conf


def test_cli_files_only_mirror_extracts_metadata(tmp_path, monkeypatch):
    # nothing stubbed but the network: the real mirror_files has to skip the
    # local entry and the mirror-mode extraction has to cover it
    no_network(monkeypatch)
    out = tmp_path / "site"
    cfg = files_config(tmp_path, "assets: mirror\n")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    wheel = out / "files" / "mirrored" / LOCAL_WHEEL
    sidecar = out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata"
    assert wheel.read_bytes() == (tmp_path / "dist" / LOCAL_WHEEL).read_bytes()
    assert sidecar.is_file()
    page = json.loads((out / "simple" / "mirrored" / "index.json").read_text())
    (entry,) = page["files"]
    assert entry["url"] == f"../../files/mirrored/{LOCAL_WHEEL}"
    assert entry["core-metadata"] == {
        "sha256": hashlib.sha256(sidecar.read_bytes()).hexdigest()
    }
    assert "warning" not in all_output(result)


def test_cli_ignores_local_files_under_the_output_directory(tmp_path, monkeypatch):
    # a recursive glob beside the output directory matches the site's own
    # copies on the second build; they sort ahead of the sources ("_site" <
    # "dist"), so without the filter they would win and serve stale packages
    no_network(monkeypatch)
    dist = tmp_path / "dist"
    dist.mkdir()
    kept, deleted = "alpha-1.0-py3-none-any.whl", "alpha-2.0-py3-none-any.whl"
    (dist / kept).write_bytes(build_wheel_bytes())
    (dist / deleted).write_bytes(build_wheel_bytes())
    cfg = config_file(tmp_path, 'files: ["**/*.whl"]\n')
    out = tmp_path / "_site"
    args = ["index", "--config", str(cfg), "--out", str(out)]

    first = runner.invoke(app, args)
    assert first.exit_code == 0, all_output(first)
    assert "ignoring" not in all_output(first)
    assert (out / "files" / "alpha" / deleted).is_file()

    rebuilt = build_wheel_bytes(b"Metadata-Version: 2.1\nName: alpha\nVersion: 1.0\n")
    (dist / kept).write_bytes(rebuilt)
    (dist / deleted).unlink()

    second = runner.invoke(app, args)
    output = all_output(second)
    assert second.exit_code == 0, output
    page = json.loads((out / "simple" / "alpha" / "index.json").read_text())
    assert [
        (entry["filename"], entry["hashes"]["sha256"]) for entry in page["files"]
    ] == [(kept, hashlib.sha256(rebuilt).hexdigest())]
    assert (
        f"warning: ignoring 2 file(s) under the output directory {out}; "
        "they are copies written by an earlier build"
    ) in output
    assert "duplicate asset" not in output


def test_cli_only_output_directory_copies_is_an_empty_index(tmp_path, monkeypatch):
    no_network(monkeypatch)
    out = tmp_path / "_site"
    stale = out / "files" / "mirrored"
    stale.mkdir(parents=True)
    (stale / LOCAL_WHEEL).write_bytes(build_wheel_bytes())
    cfg = config_file(tmp_path, 'files: ["**/*.whl"]\n')
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 1
    output = all_output(result)
    assert "warning: ignoring 1 file(s) under the output directory" in output
    assert "no package assets found in 'files'; refusing" in output


def test_cli_skips_a_local_file_with_no_project_name(tmp_path, monkeypatch):
    # its page would be simple//index.html — the root index itself
    no_network(monkeypatch)
    cfg = files_config(tmp_path)
    (tmp_path / "dist" / "-1.0.tar.gz").write_bytes(b"x")
    out = tmp_path / "site"
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    assert "warning: skipping file '-1.0.tar.gz'" in all_output(result)
    assert sorted(path.name for path in (out / "simple").iterdir()) == [
        "index.html",
        "index.json",
        "mirrored",
    ]
    root = json.loads((out / "simple" / "index.json").read_text())
    assert root["projects"] == [{"name": "mirrored"}]
    assert [path.name for path in (out / "files").iterdir()] == ["mirrored"]


def test_cli_local_file_link_reaches_the_copy_under_a_normalized_name(
    tmp_path, monkeypatch
):
    no_network(monkeypatch)
    name = "Alpha_Pkg-2.0-py3-none-any.whl"
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / name).write_bytes(build_wheel_bytes())
    out = tmp_path / "site"
    cfg = config_file(tmp_path, "files: [dist]\n")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    # listed rather than probed: a case-insensitive filesystem would answer
    # for "Alpha_Pkg" too
    assert [path.name for path in (out / "simple").iterdir() if path.is_dir()] == [
        "alpha-pkg"
    ]
    assert [path.name for path in (out / "files").iterdir()] == ["alpha-pkg"]
    project_dir = out / "simple" / "alpha-pkg"
    (entry,) = json.loads((project_dir / "index.json").read_text())["files"]
    target = (project_dir / entry["url"]).resolve()
    assert target == (out / "files" / "alpha-pkg" / name).resolve()
    assert target.read_bytes() == (dist / name).read_bytes()
    assert f'href="{entry["url"]}#sha256=' in (project_dir / "index.html").read_text()


@pytest.mark.parametrize(
    "failure",
    [TimeoutError("timed out"), ConnectionResetError("reset by peer")],
)
def test_cli_mirror_reports_a_download_that_dies_mid_body(
    tmp_path, monkeypatch, failure
):
    # urllib wraps a failed connect in URLError, but a read that stalls or is
    # reset arrives raw; neither may reach the user as a traceback
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))

    def dies(projects, out_dir, token, **kwargs):
        raise failure

    monkeypatch.setattr(index, "mirror_files", dies)
    result = runner.invoke(
        app,
        ["index", "a/b", "--out", str(tmp_path / "site"), "--token", "x", "--mirror"],
    )
    assert result.exit_code == 1
    assert "error: downloading a release asset failed: " in all_output(result)
    assert isinstance(result.exception, SystemExit), result.exception


def test_cli_reports_a_listing_that_times_out(tmp_path, monkeypatch):
    def timed_out(repo, token):
        raise TimeoutError("timed out")

    monkeypatch.setattr(index, "fetch_releases", timed_out)
    result = runner.invoke(
        app, ["index", "a/b", "--out", str(tmp_path / "site"), "--token", "x"]
    )
    assert result.exit_code == 1
    assert "error: GitHub API request for a/b failed: timed out" in all_output(result)
    assert isinstance(result.exception, SystemExit), result.exception


def test_cli_mirror_reports_an_unwritable_sidecar(tmp_path, monkeypatch):
    no_network(monkeypatch)
    out = tmp_path / "site"
    # a directory where the sidecar goes: the write fails for real
    (out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata").mkdir(parents=True)
    cfg = files_config(tmp_path, "assets: mirror\n")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 1, all_output(result)
    assert "error: writing package metadata failed: " in all_output(result)
    assert isinstance(result.exception, SystemExit), result.exception


IN_PLACE_WHEEL = "inplace-2.0-py3-none-any.whl"


def in_place_config(tmp_path, extra="", *, directory="wheels", copied=False):
    """A config whose in-place wheel sits in ``site/<directory>/``.

    With ``copied`` it also lists ``dist/``, holding ``LOCAL_WHEEL``, the
    ordinary way. Returns ``(config, out, wheel)``.
    """
    out = tmp_path / "site"
    target = out.joinpath(*directory.split("/"))
    target.mkdir(parents=True, exist_ok=True)
    wheel = target / IN_PLACE_WHEEL
    wheel.write_bytes(
        build_wheel_bytes(b"Metadata-Version: 2.1\nName: inplace\nVersion: 2.0\n")
    )
    entries = ["{" + f'path: "site/{directory}", in_place: true' + "}"]
    if copied:
        dist = tmp_path / "dist"
        dist.mkdir(exist_ok=True)
        (dist / LOCAL_WHEEL).write_bytes(build_wheel_bytes())
        entries.insert(0, "dist")
    cfg = config_file(tmp_path, f"files: [{', '.join(entries)}]\n{extra}")
    return cfg, out, wheel


def tree(root):
    """Every file under ``root`` with its bytes, keyed by POSIX relative path."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_resolve_carries_the_in_place_subset(tmp_path):
    cfg_file, out, wheel = in_place_config(tmp_path, copied=True)
    cfg = resolve(config=cfg_file)
    assert len(cfg.files) == 2
    assert cfg.files_in_place == {wheel.parent.resolve() / wheel.name}


def test_cli_files_build_links_every_file_where_it_is_on_disk(tmp_path, monkeypatch):
    # one copied entry, one in place; then follow every link the index
    # publishes the way a client would and check what is actually there
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, copied=True)
    wheel_bytes = wheel.read_bytes()
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    assert "warning" not in all_output(result)

    root = json.loads((out / "simple" / "index.json").read_text())
    assert root["projects"] == [{"name": "inplace"}, {"name": "mirrored"}]
    located = {}
    for project in ("inplace", "mirrored"):
        project_dir = out / "simple" / project
        page = json.loads((project_dir / "index.json").read_text())
        assert page["files"]
        html = (project_dir / "index.html").read_text()
        for entry in page["files"]:
            assert not urllib.parse.urlsplit(entry["url"]).scheme
            target = (project_dir / urllib.parse.unquote(entry["url"])).resolve()
            assert target.is_file(), entry["url"]
            assert target.name == entry["filename"]
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            assert entry["hashes"] == {"sha256": digest}
            assert entry["size"] == target.stat().st_size
            sidecar = target.with_name(target.name + ".metadata")
            assert entry["core-metadata"] == {
                "sha256": hashlib.sha256(sidecar.read_bytes()).hexdigest()
            }
            assert f'href="{entry["url"]}#sha256={digest}"' in html
            located[entry["filename"]] = (entry["url"], target)

    url, target = located[IN_PLACE_WHEEL]
    assert url == f"../../wheels/{IN_PLACE_WHEEL}"
    assert target == wheel.resolve()
    # served where it sits: untouched, its sidecar beside it, no copy
    assert wheel.read_bytes() == wheel_bytes
    assert sorted(path.name for path in wheel.parent.iterdir()) == [
        IN_PLACE_WHEEL,
        f"{IN_PLACE_WHEEL}.metadata",
    ]
    assert not [name for name in tree(out / "files") if "inplace" in name]
    assert not (out / "files" / "inplace").exists()

    url, target = located[LOCAL_WHEEL]
    assert url == f"../../files/mirrored/{LOCAL_WHEEL}"
    assert target == (out / "files" / "mirrored" / LOCAL_WHEEL).resolve()
    assert sorted(tree(out / "files")) == [
        f"mirrored/{LOCAL_WHEEL}",
        f"mirrored/{LOCAL_WHEEL}.metadata",
    ]


def test_cli_in_place_only_build_writes_nothing_under_files(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path)
    args = ["index", "--config", str(cfg), "--out", str(out)]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, all_output(first)
    assert not (out / "files").exists()
    assert "warning" not in all_output(first)
    # a second build over the same directory changes nothing and is not told
    # that its own packages are an earlier build's copies
    before = tree(out)
    stamp = wheel.with_name(f"{IN_PLACE_WHEEL}.metadata").stat().st_mtime_ns
    second = runner.invoke(app, args)
    assert second.exit_code == 0, all_output(second)
    assert "ignoring" not in all_output(second)
    assert tree(out) == before
    assert wheel.with_name(f"{IN_PLACE_WHEEL}.metadata").stat().st_mtime_ns == stamp


def test_cli_in_place_directory_name_is_quoted_in_the_link(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, directory="my wheels/v 2")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    project_dir = out / "simple" / "inplace"
    (entry,) = json.loads((project_dir / "index.json").read_text())["files"]
    assert entry["url"] == f"../../my%20wheels/v%202/{IN_PLACE_WHEEL}"
    target = (project_dir / urllib.parse.unquote(entry["url"])).resolve()
    assert target == wheel.resolve()
    assert f'href="{entry["url"]}#sha256=' in (project_dir / "index.html").read_text()


def test_cli_in_place_metadata_false_writes_no_sidecar(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, "metadata: false\n")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    assert [path.name for path in wheel.parent.iterdir()] == [IN_PLACE_WHEEL]
    (entry,) = json.loads((out / "simple" / "inplace" / "index.json").read_text())[
        "files"
    ]
    assert "core-metadata" not in entry


def test_cli_in_place_mirror_mode_extracts_beside_the_wheel(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, "assets: mirror\n")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    sidecar = wheel.with_name(f"{IN_PLACE_WHEEL}.metadata")
    (entry,) = json.loads((out / "simple" / "inplace" / "index.json").read_text())[
        "files"
    ]
    assert entry["url"] == f"../../wheels/{IN_PLACE_WHEEL}"
    assert entry["core-metadata"] == {
        "sha256": hashlib.sha256(sidecar.read_bytes()).hexdigest()
    }
    assert not (out / "files").exists()
    assert "warning" not in all_output(result)


def test_cli_reports_an_unwritable_in_place_sidecar(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path)
    # a directory where the sidecar goes: the write fails for real
    wheel.with_name(f"{IN_PLACE_WHEEL}.metadata").mkdir()
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 1, all_output(result)
    assert "error: writing metadata for a local file failed: " in all_output(result)
    assert isinstance(result.exception, SystemExit), result.exception


def refuses_before_doing_anything(tmp_path, monkeypatch, cfg, out):
    """Run a build that must fail on its arguments alone; return its output."""
    no_network(monkeypatch)
    before = tree(tmp_path)
    existed = out.exists()
    ops = tmp_path / "ops"
    result = runner.invoke(
        app,
        ["index", "--config", str(cfg), "--out", str(out), "--target-out", str(ops)],
    )
    assert result.exit_code == 1, all_output(result)
    assert isinstance(result.exception, SystemExit), result.exception
    # nothing written anywhere, not even the directories
    assert tree(tmp_path) == before
    assert out.exists() == existed
    assert not ops.exists()
    return all_output(result)


@pytest.mark.parametrize("exists", [True, False], ids=["out-exists", "out-missing"])
def test_cli_refuses_an_in_place_file_outside_the_output_directory(
    tmp_path, monkeypatch, exists
):
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    wheel = wheels / IN_PLACE_WHEEL
    wheel.write_bytes(build_wheel_bytes())
    cfg = config_file(tmp_path, "files: [{path: wheels, in_place: true}]\n")
    out = tmp_path / "site"
    if exists:
        out.mkdir()
    output = refuses_before_doing_anything(tmp_path, monkeypatch, cfg, out)
    assert (
        f"error: in-place file {wheels.resolve() / IN_PLACE_WHEEL} is not inside "
        f"the output directory {out}"
    ) in output.replace("\n", "")


def test_cli_refuses_an_in_place_file_at_the_root_of_the_output_directory(
    tmp_path, monkeypatch
):
    out = tmp_path / "site"
    out.mkdir()
    (out / IN_PLACE_WHEEL).write_bytes(build_wheel_bytes())
    cfg = config_file(tmp_path, "files: [{path: site, in_place: true}]\n")
    output = refuses_before_doing_anything(tmp_path, monkeypatch, cfg, out)
    assert (
        f"error: in-place file {out.resolve() / IN_PLACE_WHEEL} must be in a "
        f"subdirectory of the output directory {out}"
    ) in output.replace("\n", "")


@pytest.mark.parametrize(
    "directory, name",
    [
        ("simple/inplace", "simple"),
        ("files/inplace", "files"),
        ("files", "files"),
        ("_assets/7", "_assets"),
        # whatever its case: on a case-insensitive filesystem "Files" is the
        # directory the build writes its copies to
        ("Files/inplace", "files"),
        ("SIMPLE/inplace", "simple"),
        ("_Assets/7", "_assets"),
    ],
)
def test_cli_refuses_an_in_place_file_in_a_reserved_directory(
    tmp_path, monkeypatch, directory, name
):
    cfg, out, wheel = in_place_config(tmp_path, directory=directory)
    output = refuses_before_doing_anything(tmp_path, monkeypatch, cfg, out)
    assert (
        f"error: in-place file {wheel.parent.resolve() / IN_PLACE_WHEEL} is inside "
        f"the reserved '{name}/' directory of {out}"
    ) in output.replace("\n", "")


def test_cli_checks_in_place_locations_before_any_network_request(
    tmp_path, monkeypatch
):
    # repositories are configured and a token given, so only the order of the
    # checks keeps the stubs from being reached
    cfg, out, wheel = in_place_config(
        tmp_path, "repositories: [a/b, 'a/lib-*']\n", directory="files/x"
    )
    no_network(monkeypatch)
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 1, all_output(result)
    assert "is inside the reserved 'files/' directory" in all_output(result)
    assert isinstance(result.exception, SystemExit), result.exception


def test_cli_reserved_names_only_bind_the_first_component(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, directory="pkgs/files")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    (entry,) = json.loads((out / "simple" / "inplace" / "index.json").read_text())[
        "files"
    ]
    assert entry["url"] == f"../../pkgs/files/{IN_PLACE_WHEEL}"


def test_cli_output_directory_filter_applies_to_copied_paths_only(
    tmp_path, monkeypatch
):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, copied=True)
    args = ["index", "--config", str(cfg), "--out", str(out)]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, all_output(first)
    assert "ignoring" not in all_output(first)
    # now also list, to be copied, the copy that build left under files/
    cfg.write_text(
        'files: [dist, "site/files/**/*.whl", {path: site/wheels, in_place: true}]\n'
    )
    second = runner.invoke(app, args)
    output = all_output(second)
    assert second.exit_code == 0, output
    assert (
        f"warning: ignoring 1 file(s) under the output directory {out}; "
        "they are copies written by an earlier build"
    ) in output
    assert "duplicate asset" not in output
    # the in-place wheel is under the output directory too, and still indexed
    (entry,) = json.loads((out / "simple" / "inplace" / "index.json").read_text())[
        "files"
    ]
    assert entry["url"] == f"../../wheels/{IN_PLACE_WHEEL}"


def in_place_target_run(tmp_path, monkeypatch, extra, **kwargs):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, extra, **kwargs)
    result = runner.invoke(
        app,
        [
            "index",
            "--config",
            str(cfg),
            "--out",
            str(out),
            "--target-out",
            str(tmp_path / "ops"),
        ],
    )
    return result, out, wheel


def test_cli_redirect_nginx_gates_an_in_place_directory(tmp_path, monkeypatch):
    result, out, wheel = in_place_target_run(
        tmp_path, monkeypatch, "assets: redirect\ntarget: nginx\n", copied=True
    )
    assert result.exit_code == 0, all_output(result)
    assert json.loads((out / "_assets" / "manifest.json").read_text())["assets"] == {}
    assert wheel.with_name(f"{IN_PLACE_WHEEL}.metadata").is_file()
    conf = (tmp_path / "ops" / "ghr-pypi.conf").read_text(encoding="utf-8")
    assert "location ^~ /files/ {" in conf
    assert "location ^~ /wheels/ {" in conf
    assets_conf = (tmp_path / "ops" / "ghr-pypi-assets.conf").read_text(
        encoding="utf-8"
    )
    assert IN_PLACE_WHEEL not in assets_conf


UNGATEABLE = (
    "error: in-place directory {!r} cannot be password-protected under "
    "'assets: redirect'; use only letters, digits, '.', '_' and '-' in its path"
)


@pytest.mark.parametrize("target", ["nginx", "cloudflare", "static"])
@pytest.mark.parametrize("directory", ["my wheels", "wheels/a+b", "a$b", "a;b", "a{b"])
def test_cli_refuses_an_in_place_directory_a_redirect_build_cannot_gate(
    tmp_path, monkeypatch, target, directory
):
    # refused on the arguments alone, for every target: the nginx target's
    # own check only runs in emit, after the whole site has been written
    cfg, out, wheel = in_place_config(
        tmp_path, f"assets: redirect\ntarget: {target}\n", directory=directory
    )
    output = refuses_before_doing_anything(tmp_path, monkeypatch, cfg, out)
    assert UNGATEABLE.format(directory) in output.replace("\n", "")
    assert "not a path this target" not in output
    assert "target failed" not in output


def test_cli_refuses_an_ungateable_directory_the_index_lists_nothing_from(
    tmp_path, monkeypatch
):
    cfg, out, wheel = in_place_config(
        tmp_path,
        'assets: redirect\ntarget: nginx\nexclude: {inplace: ["2.0"]}\n',
        directory="my wheels",
        copied=True,
    )
    output = refuses_before_doing_anything(tmp_path, monkeypatch, cfg, out)
    assert UNGATEABLE.format("my wheels") in output.replace("\n", "")


def test_cli_checks_gateable_directories_before_the_token(tmp_path, monkeypatch):
    monkeypatch.delenv("GHR_PYPI_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    cfg, out, wheel = in_place_config(
        tmp_path,
        "repositories: [a/b]\nassets: redirect\ntarget: nginx\n",
        directory="my wheels",
    )
    output = refuses_before_doing_anything(tmp_path, monkeypatch, cfg, out)
    assert UNGATEABLE.format("my wheels") in output.replace("\n", "")
    assert "provide --token" not in output


@pytest.mark.parametrize("assets", ["link", "mirror"])
def test_cli_judges_directory_names_under_redirect_only(tmp_path, monkeypatch, assets):
    result, out, wheel = in_place_target_run(
        tmp_path,
        monkeypatch,
        f"assets: {assets}\ntarget: nginx\n",
        directory="my wheels",
    )
    assert result.exit_code == 0, all_output(result)
    assert "cannot be password-protected" not in all_output(result)


def test_cli_reports_a_target_that_refuses_the_site(tmp_path, monkeypatch):
    # a target may still raise RedirectError from emit; it must not escape as
    # a traceback or read as a failure of the target
    class Refuses:
        name = "refuses"

        def emit(self, site):
            raise index.RedirectError("this site cannot be served safely")

    result = _target_run(tmp_path, monkeypatch, Refuses())
    output = all_output(result)
    assert result.exit_code == 1, output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "error: this site cannot be served safely" in output
    assert "target failed" not in output
    assert "wrote index" not in output


def seen_by_target(tmp_path, monkeypatch, cfg, out):
    """Build ``cfg`` with a recording target; return (result, its SiteContext)."""
    no_network(monkeypatch)
    seen = []

    class Recording:
        name = "recording"
        supports_redirect = True

        def emit(self, site):
            seen.append(site)
            return ()

    monkeypatch.setattr("ghr_pypi.cli.get_target", lambda name: Recording())
    result = runner.invoke(
        app,
        [
            "index",
            "--config",
            str(cfg),
            "--out",
            str(out),
            "--target-out",
            str(tmp_path / "ops"),
        ],
    )
    return result, (seen[0] if seen else None)


def test_cli_hands_targets_every_configured_in_place_directory(tmp_path, monkeypatch):
    # sorted, unique, POSIX, and from the configuration: `kept` and `nested`
    # are indexed, `dropped` holds only an excluded version
    out = tmp_path / "site"
    for directory, name in (
        ("wheels/nested", "kept-2.0.tar.gz"),
        ("wheels", "kept-1.0.tar.gz"),
        ("wheels", "kept-3.0.tar.gz"),
        ("dropped", "gone-1.0.tar.gz"),
    ):
        target = out.joinpath(*directory.split("/"))
        target.mkdir(parents=True, exist_ok=True)
        (target / name).write_bytes(b"x")
    cfg = config_file(
        tmp_path,
        "files:\n"
        "  - {path: site/wheels/nested, in_place: true}\n"
        "  - {path: site/wheels, in_place: true}\n"
        "  - {path: site/dropped, in_place: true}\n"
        'exclude: {gone: ["1.0"]}\n',
    )
    result, site = seen_by_target(tmp_path, monkeypatch, cfg, out)
    assert result.exit_code == 0, all_output(result)
    assert list(site.projects) == ["kept"]
    assert site.in_place_directories == ("dropped", "wheels", "wheels/nested")
    assert isinstance(site.in_place_directories, tuple)


def test_cli_hands_targets_no_in_place_directory_without_in_place_files(
    tmp_path, monkeypatch
):
    result, site = seen_by_target(
        tmp_path, monkeypatch, files_config(tmp_path), tmp_path / "site"
    )
    assert result.exit_code == 0, all_output(result)
    assert site.in_place_directories == ()


def nginx_conf(tmp_path):
    return (tmp_path / "ops" / "ghr-pypi.conf").read_text(encoding="utf-8")


def test_cli_redirect_nginx_gates_a_directory_whose_only_file_is_excluded(
    tmp_path, monkeypatch
):
    # excluded from the index is not removed from the disk: the wheel is still
    # in the served tree, so its directory still needs the gate
    result, out, wheel = in_place_target_run(
        tmp_path,
        monkeypatch,
        'assets: redirect\ntarget: nginx\nexclude: {inplace: ["2.0"]}\n',
        copied=True,
    )
    assert result.exit_code == 0, all_output(result)
    root = json.loads((out / "simple" / "index.json").read_text())
    assert root["projects"] == [{"name": "mirrored"}]
    assert wheel.is_file()
    assert "location ^~ /wheels/ {" in nginx_conf(tmp_path)


def test_cli_redirect_nginx_gates_a_directory_whose_file_lost_a_duplicate_contest(
    tmp_path, monkeypatch
):
    no_network(monkeypatch)
    out = tmp_path / "site"
    for directory in (tmp_path / "dist", out / "private"):
        directory.mkdir(parents=True)
        (directory / LOCAL_WHEEL).write_bytes(build_wheel_bytes())
    cfg = config_file(
        tmp_path,
        "files: [dist, {path: site/private, in_place: true}]\n"
        "assets: redirect\ntarget: nginx\n",
    )
    result = runner.invoke(
        app,
        [
            "index",
            "--config",
            str(cfg),
            "--out",
            str(out),
            "--target-out",
            str(tmp_path / "ops"),
        ],
    )
    output = all_output(result)
    assert result.exit_code == 0, output
    assert f"duplicate asset {LOCAL_WHEEL} ignored" in output
    # the copy won: the index links files/, and private/ is listed nowhere
    (entry,) = json.loads((out / "simple" / "mirrored" / "index.json").read_text())[
        "files"
    ]
    assert entry["url"] == f"../../files/mirrored/{LOCAL_WHEEL}"
    assert (out / "private" / LOCAL_WHEEL).is_file()
    assert "location ^~ /private/ {" in nginx_conf(tmp_path)


def test_cli_redirect_nginx_gates_a_directory_whose_file_was_skipped(
    tmp_path, monkeypatch
):
    # a name the index refuses to publish is still a file nginx would serve
    cfg, out, wheel = in_place_config(tmp_path, copied=True)
    skipped = out / "skipped"
    skipped.mkdir()
    (skipped / "-1.0.tar.gz").write_bytes(b"x")
    cfg.write_text(
        "files: [dist, {path: site/skipped, in_place: true}]\n"
        "assets: redirect\ntarget: nginx\n"
    )
    no_network(monkeypatch)
    result = runner.invoke(
        app,
        [
            "index",
            "--config",
            str(cfg),
            "--out",
            str(out),
            "--target-out",
            str(tmp_path / "ops"),
        ],
    )
    output = all_output(result)
    assert result.exit_code == 0, output
    assert "warning: skipping file '-1.0.tar.gz'" in output
    assert "location ^~ /skipped/ {" in nginx_conf(tmp_path)


def test_cli_cloudflare_headers_for_an_in_place_only_build(tmp_path, monkeypatch):
    result, out, wheel = in_place_target_run(
        tmp_path, monkeypatch, "target: cloudflare\n"
    )
    assert result.exit_code == 0, all_output(result)
    headers = (out / "_headers").read_text(encoding="utf-8")
    # nothing is in files/, so nothing may be promised about it
    assert "/files/" not in headers
    assert "immutable" not in headers
    assert "/wheels/*.metadata\n  Content-Type: application/octet-stream\n" in headers


def test_cli_in_place_location_is_judged_on_resolved_paths(tmp_path, monkeypatch):
    # --out spelled through a symlink, the config naming the real directory:
    # one place on disk, so the file is inside the output directory
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path)
    link = tmp_path / "published"
    try:
        link.symlink_to(out, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(link)])
    assert result.exit_code == 0, all_output(result)
    (entry,) = json.loads((out / "simple" / "inplace" / "index.json").read_text())[
        "files"
    ]
    assert entry["url"] == f"../../wheels/{IN_PLACE_WHEEL}"
    assert wheel.with_name(f"{IN_PLACE_WHEEL}.metadata").is_file()
    assert not (out / "files").exists()


def case_insensitive(directory):
    """True when ``directory`` is on a filesystem that ignores case."""
    probe = directory / "CaseProbe"
    probe.mkdir()
    try:
        return (directory / "caseprobe").is_dir()
    finally:
        probe.rmdir()


def keeps_the_typed_case(directory):
    """True when resolving a path here keeps the case it was typed in.

    A case-insensitive filesystem reaches ``REAL`` for ``real`` either way;
    whether ``resolve()`` then reports the name on disk or the one typed
    depends on the platform.
    """
    probe = directory / "caseprobe"
    probe.mkdir()
    try:
        return (directory / "CASEPROBE").resolve().name == "CASEPROBE"
    finally:
        probe.rmdir()


def test_cli_refuses_an_in_place_directory_typed_in_another_case(tmp_path, monkeypatch):
    # the link would be built from the typed spelling and 404 on a
    # case-sensitive host, and the gate would name a directory that is not there
    if not case_insensitive(tmp_path) or not keeps_the_typed_case(tmp_path):
        pytest.skip("needs a filesystem that reaches a path typed in another case")
    cfg, out, wheel = in_place_config(tmp_path, directory="real/sub")
    cfg.write_text("files: [{path: site/REAL/sub, in_place: true}]\n")
    output = refuses_before_doing_anything(tmp_path, monkeypatch, cfg, out)
    typed = out.resolve() / "REAL" / "sub" / IN_PLACE_WHEEL
    actual = out.resolve() / "real" / "sub" / IN_PLACE_WHEEL
    assert (
        f"error: in-place file {typed} does not match the case of the path on "
        f"disk ({actual})"
    ) in output.replace("\n", "")


def test_cli_refuses_an_in_place_file_named_in_another_case(tmp_path, monkeypatch):
    # the leaf of a literal entry is never resolved, so it is as typed on
    # every platform — and it is the filename the index would publish
    if not case_insensitive(tmp_path):
        pytest.skip("needs a case-insensitive filesystem")
    cfg, out, wheel = in_place_config(tmp_path)
    typed_name = IN_PLACE_WHEEL.replace("inplace", "INPLACE")
    cfg.write_text(f"files: [{{path: site/wheels/{typed_name}, in_place: true}}]\n")
    output = refuses_before_doing_anything(tmp_path, monkeypatch, cfg, out)
    wheels = wheel.parent.resolve()
    assert (
        f"error: in-place file {wheels / typed_name} does not match the case of "
        f"the path on disk ({wheels / IN_PLACE_WHEEL})"
    ) in output.replace("\n", "")


def test_cli_accepts_an_in_place_path_typed_as_it_is_on_disk(tmp_path, monkeypatch):
    # mixed case that matches is not a mismatch, on any filesystem
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, directory="Wheels/Py3")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    (entry,) = json.loads((out / "simple" / "inplace" / "index.json").read_text())[
        "files"
    ]
    assert entry["url"] == f"../../Wheels/Py3/{IN_PLACE_WHEEL}"


def test_cli_output_directory_typed_in_another_case_is_still_the_output_directory(
    tmp_path, monkeypatch
):
    # --out and the config name one directory; how each spelled it must not
    # read as "not inside", and must not change the links
    if not case_insensitive(tmp_path):
        pytest.skip("needs a case-insensitive filesystem")
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, copied=True)
    typed = tmp_path / "SITE"
    args = ["index", "--config", str(cfg), "--out", str(typed)]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, all_output(result)
    (entry,) = json.loads((out / "simple" / "inplace" / "index.json").read_text())[
        "files"
    ]
    assert entry["url"] == f"../../wheels/{IN_PLACE_WHEEL}"
    # the filter for copied paths judges "under the output directory" the
    # same way: the copy the first build left is ignored, not indexed
    cfg.write_text(
        'files: [dist, "site/files/**/*.whl", {path: site/wheels, in_place: true}]\n'
    )
    second = runner.invoke(app, args)
    output = all_output(second)
    assert second.exit_code == 0, output
    assert (
        f"warning: ignoring 1 file(s) under the output directory {typed}; "
        "they are copies written by an earlier build"
    ) in output
    assert "duplicate asset" not in output


FORGOTTEN = (
    "warning: ignoring {} file(s) under the output directory {}; "
    "to index files where they sit, list them with 'in_place: true'"
)
COPIES = (
    "warning: ignoring {} file(s) under the output directory {}; "
    "they are copies written by an earlier build"
)


def test_cli_names_in_place_when_ignoring_files_outside_the_copies(
    tmp_path, monkeypatch
):
    # listed the ordinary way from inside --out: nothing an earlier build
    # wrote, just an entry that needed `in_place: true`
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, copied=True)
    cfg.write_text("files: [dist, site/wheels]\n")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    output = all_output(result)
    assert result.exit_code == 0, output
    assert FORGOTTEN.format(1, out) in output
    assert "copies written by an earlier build" not in output
    root = json.loads((out / "simple" / "index.json").read_text())
    assert root["projects"] == [{"name": "mirrored"}]


def test_cli_reports_both_kinds_of_ignored_file_in_one_build(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, copied=True)
    second_wheel = wheel.with_name("inplace-3.0-py3-none-any.whl")
    second_wheel.write_bytes(wheel.read_bytes())
    args = ["index", "--config", str(cfg), "--out", str(out)]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, all_output(first)
    # the second build reaches the first one's copy and both in-place wheels,
    # all three the ordinary way
    cfg.write_text('files: [dist, "site/**/*.whl"]\n')
    second = runner.invoke(app, args)
    output = all_output(second)
    assert second.exit_code == 0, output
    assert COPIES.format(1, out) in output
    assert FORGOTTEN.format(2, out) in output
    assert output.index(COPIES.format(1, out)) < output.index(FORGOTTEN.format(2, out))


def test_cli_recursive_glob_beside_an_in_place_directory(tmp_path, monkeypatch):
    # the pattern rule 3 exists for: a glob that sweeps the whole tree, and
    # an in-place entry for the part of it already in the site
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path, copied=True)
    cfg.write_text('files: ["**/*.whl", {path: site/wheels, in_place: true}]\n')
    args = ["index", "--config", str(cfg), "--out", str(out)]
    for build in range(2):
        result = runner.invoke(app, args)
        output = all_output(result)
        assert result.exit_code == 0, output
        assert "listed both" not in output
        assert "in_place: true" not in output
        (entry,) = json.loads((out / "simple" / "inplace" / "index.json").read_text())[
            "files"
        ]
        assert entry["url"] == f"../../wheels/{IN_PLACE_WHEEL}"
        assert not (out / "files" / "inplace").exists()
        # only the second build finds copies the first one left
        assert (COPIES.format(1, out) in output) == bool(build)


def test_cli_warns_before_replacing_a_differing_in_place_sidecar(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg, out, wheel = in_place_config(tmp_path)
    sidecar = wheel.with_name(f"{IN_PLACE_WHEEL}.metadata")
    sidecar.write_bytes(b"written by hand")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    output = all_output(result)
    assert result.exit_code == 0, output
    assert (
        f"warning: wheels/{IN_PLACE_WHEEL}.metadata replaced: "
        "it did not match the wheel's metadata"
    ) in output
    assert sidecar.read_bytes() == index.read_wheel_metadata(wheel)


def in_place_cfg(*files):
    return Config(files=tuple(files), files_in_place=frozenset(files))


def test_in_place_case_check_reads_the_spelling_from_the_listing(tmp_path, monkeypatch):
    # the check on its own, on any filesystem: a listing that spells the
    # components another way is what a case-insensitive one would report
    out = tmp_path / "site"
    typed = out.resolve() / "REAL" / "Sub" / "PKG-1.0.tar.gz"
    stored = {
        out.resolve(): ["simple", "real"],
        out.resolve() / "real": ["sub"],
        out.resolve() / "real" / "sub": ["pkg-1.0.tar.gz"],
    }
    monkeypatch.setattr(cli.os, "listdir", lambda directory: stored[Path(directory)])
    with pytest.raises(ConfigError) as raised:
        cli._in_place_site_paths(in_place_cfg(typed), out)
    actual = out.resolve() / "real" / "sub" / "pkg-1.0.tar.gz"
    assert str(raised.value) == (
        f"in-place file {typed} does not match the case of the path on disk ({actual})"
    )


def test_in_place_case_check_lists_each_directory_once(tmp_path, monkeypatch):
    out, names = tmp_path / "site", [f"pkg-{n}.0.tar.gz" for n in range(1, 6)]
    wheels = out / "wheels" / "sub"
    wheels.mkdir(parents=True)
    for name in names:
        (wheels / name).write_bytes(b"x")
    listed = []
    real_listdir = os.listdir

    def listdir(directory):
        listed.append(Path(directory))
        return real_listdir(directory)

    monkeypatch.setattr(cli.os, "listdir", listdir)
    cfg = in_place_cfg(*(wheels.resolve() / name for name in names))
    located = cli._in_place_site_paths(cfg, out)
    assert list(located.values()) == [f"wheels/sub/{name}" for name in names]
    root = out.resolve()
    assert sorted(listed) == [root, root / "wheels", root / "wheels" / "sub"]


def test_in_place_case_check_accepts_what_it_cannot_list(tmp_path, monkeypatch):
    # a directory may be entered without being listable; the file was found
    # there, and nothing says its name is spelled any other way
    out = tmp_path / "site"
    file = out.resolve() / "wheels" / "pkg-1.0.tar.gz"

    def denied(directory):
        raise PermissionError(13, "Permission denied", str(directory))

    monkeypatch.setattr(cli.os, "listdir", denied)
    assert cli._in_place_site_paths(in_place_cfg(file), out) == {
        file: "wheels/pkg-1.0.tar.gz"
    }


def test_in_place_case_check_leaves_a_name_the_listing_has_no_counterpart_for(
    tmp_path, monkeypatch
):
    out = tmp_path / "site"
    file = out.resolve() / "wheels" / "pkg-1.0.tar.gz"
    monkeypatch.setattr(cli.os, "listdir", lambda directory: ["something-else"])
    assert cli._in_place_site_paths(in_place_cfg(file), out) == {
        file: "wheels/pkg-1.0.tar.gz"
    }


def test_a_file_above_the_output_directory_is_not_inside_it(tmp_path):
    out = tmp_path / "a" / "b" / "site"
    out.mkdir(parents=True)
    file = tmp_path.resolve() / "pkg-1.0.tar.gz"
    assert cli._site_relative(file, out.resolve(), {}) is None
    with pytest.raises(ConfigError, match="is not inside the output directory"):
        cli._in_place_site_paths(in_place_cfg(file), out)
