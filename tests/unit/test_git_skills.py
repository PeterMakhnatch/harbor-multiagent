"""Tests for git skill source parsing, resolution, and cache metadata."""

from __future__ import annotations

import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from harbor.skills import (
    _CACHE_DIR,
    ResolvedRepo,
    _checkout_skills,
    _git_env,
    _repo_cache_root,
    _resolve_sha,
    _skill_cache_path,
    get_git_skill_metadata,
    resolve_repo_source,
    resolve_skill_sources,
)


@pytest.fixture
def isolated_git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")
    monkeypatch.delenv("GIT_CONFIG_PARAMETERS", raising=False)
    template = tmp_path / "git-template"
    template.mkdir()
    monkeypatch.setenv("GIT_TEMPLATE_DIR", str(template))


# ---------------------------------------------------------------------------
# resolve_repo_source – parsing
# ---------------------------------------------------------------------------


class TestResolveRepoSource:
    def test_shorthand_no_ref(self) -> None:
        repo = resolve_repo_source("myorg/myrepo")
        assert repo.host == "github.com"
        assert repo.org == "myorg"
        assert repo.name == "myrepo"
        assert repo.ref is None
        assert repo.subdir == "skills"

    def test_shorthand_with_ref(self) -> None:
        repo = resolve_repo_source("myorg/myrepo@v1.2.3")
        assert repo.host == "github.com"
        assert repo.org == "myorg"
        assert repo.name == "myrepo"
        assert repo.ref == "v1.2.3"

    def test_shorthand_with_branch_ref(self) -> None:
        repo = resolve_repo_source("org/repo@feature/branch")
        assert repo.ref == "feature/branch"

    def test_full_url(self) -> None:
        repo = resolve_repo_source("https://github.com/org/repo")
        assert repo.host == "github.com"
        assert repo.org == "org"
        assert repo.name == "repo"
        assert repo.ref is None
        assert repo.subdir == "skills"

    def test_full_url_dot_git(self) -> None:
        repo = resolve_repo_source("https://github.com/org/repo.git")
        assert repo.name == "repo"

    def test_full_url_with_tree_and_subdir(self) -> None:
        repo = resolve_repo_source(
            "https://github.com/org/repo/tree/main/skills/python"
        )
        assert repo.org == "org"
        assert repo.name == "repo"
        assert repo.ref == "main"
        assert repo.subdir == "skills/python"

    def test_full_url_with_tree_no_subdir(self) -> None:
        repo = resolve_repo_source("https://github.com/org/repo/tree/develop")
        assert repo.ref == "develop"
        assert repo.subdir == "skills"

    def test_non_github_host(self) -> None:
        repo = resolve_repo_source("https://gitlab.com/group/project")
        assert repo.host == "gitlab.com"
        assert repo.org == "group"
        assert repo.name == "project"

    def test_clone_url(self) -> None:
        repo = resolve_repo_source("myorg/myrepo")
        assert repo.clone_url == "https://github.com/myorg/myrepo.git"

    def test_display_url(self) -> None:
        repo = resolve_repo_source("myorg/myrepo")
        assert repo.display_url == "https://github.com/myorg/myrepo"

    def test_invalid_source(self) -> None:
        with pytest.raises(ValueError):
            resolve_repo_source("not-a-valid-source")

    def test_url_too_short_path(self) -> None:
        with pytest.raises(ValueError, match="at least org/name"):
            resolve_repo_source("https://github.com/onlyone")

    def test_full_url_with_port(self) -> None:
        repo = resolve_repo_source("https://example.com:8443/org/repo")
        assert repo.host == "example.com:8443"

    @pytest.mark.parametrize(
        "source",
        [
            "https://user:pass@example.com/org/repo",
            "https://example.com/org/repo?q=test",
            "https://example.com/org/repo#test",
            "https://example.com/org/repo?",
            "https://example.com/org/repo#",
            "https://example .com/org/repo",
            "https://example\t.com/org/repo",
            "https://example..com/org/repo",
            "https://-example.com/org/repo",
            r"https://example\com/org/repo",
            "https://example.com:bad/org/repo",
            "https://example.com/./repo",
            "https://example.com/../repo",
            "https://example.com/-org/repo",
            "https://example.com/org/..",
            "https://example.com/org/-repo",
            "https://example.com/org/.git",
            "https://example.com/org/invalid name",
            "./repo",
            "../repo",
            "-org/repo",
            "org/.",
            "org/..",
            "org/-repo",
            "org/repo@",
            "org/repo@-branch",
            "org/repo@feature..branch",
            "org/repo@feature branch",
            "org/repo@feature\nbranch",
            "org/repo@feature\0branch",
            r"org/repo@feature\branch",
            "https://example.com/org/repo/tree/-branch/skills",
            "https://example.com/org/repo/tree/feature..branch/skills",
            "https://example.com/org/repo/tree//skills",
            "https://example.com/org/repo/tree/main/skills/../test",
            "https://example.com/org/repo/tree/main/skills/./test",
            "https://example.com/org/repo/tree/main/skills//test",
            "https://example.com/org/repo/tree/main/skills/-test",
            r"https://example.com/org/repo/tree/main/skills\test",
            "https://example.com/org/repo/tree/main/skills/test\0",
        ],
    )
    def test_rejects_invalid_source(self, source: str) -> None:
        with pytest.raises(ValueError):
            resolve_repo_source(source)


# ---------------------------------------------------------------------------
# get_git_skill_metadata – cache path introspection
# ---------------------------------------------------------------------------


class TestGetGitSkillMetadata:
    def test_returns_metadata_for_cached_skill(self) -> None:
        cached = (
            _CACHE_DIR / "github.com" / "org" / "repo" / "abc123def456" / "my-skill"
        )
        result = get_git_skill_metadata(cached)
        assert result is not None
        url, sha = result
        assert url == "https://github.com/org/repo"
        assert sha == "abc123def456"

    def test_returns_none_for_local_skill(self, tmp_path: Path) -> None:
        assert get_git_skill_metadata(tmp_path / "my-skill") is None

    def test_returns_none_for_short_cache_path(self) -> None:
        short = _CACHE_DIR / "github.com" / "org"
        assert get_git_skill_metadata(short) is None


# ---------------------------------------------------------------------------
# resolve_skill_sources – integration (local paths)
# ---------------------------------------------------------------------------


class TestResolveSkillSources:
    def test_local_path_passes_through(self, tmp_path: Path) -> None:
        skill_dir = tmp_path / "my-skill"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text("# test\n")

        result = resolve_skill_sources([str(skill_dir)])
        assert len(result) == 1
        assert result[0] == skill_dir

    def test_tilde_path_treated_as_local(self) -> None:
        # A path starting with ~ is treated as local, not git.
        # It expands to a real path even if it doesn't exist.
        result = resolve_skill_sources(["~/nonexistent-skill-dir-12345"])
        assert len(result) == 1
        assert "nonexistent-skill-dir-12345" in str(result[0])

    def test_relative_path_existing(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        skill_dir = tmp_path / "rel-skill"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text("# test\n")

        result = resolve_skill_sources(["./rel-skill"])
        assert len(result) == 1
        assert result[0].name == "rel-skill"

    def test_relative_path_without_dot_slash_hints(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A relative path like 'my-skills/python-style' that doesn't exist
        should produce a helpful error hinting at the './' prefix, not a
        confusing 'Failed to resolve git ref' error."""

        def fail_resolution(repo: ResolvedRepo) -> str:
            raise RuntimeError("Failed to resolve git ref")

        monkeypatch.setattr("harbor.skills._resolve_sha", fail_resolution)
        with pytest.raises((FileNotFoundError, RuntimeError), match=r"\./"):
            resolve_skill_sources(["my-skills/python-style"])


# ---------------------------------------------------------------------------
# _skill_cache_path / _repo_cache_root – subdir path handling
# ---------------------------------------------------------------------------


class TestCachePathHelpers:
    def test_repo_cache_root_no_subdir(self) -> None:
        repo = resolve_repo_source("org/repo")
        root = _repo_cache_root(repo, "abc123")
        assert root == _CACHE_DIR / "github.com" / "org" / "repo" / "abc123"

    def test_skill_cache_path_default_subdir(self) -> None:
        repo = resolve_repo_source("org/repo")
        path = _skill_cache_path(repo, "abc123")
        # Default subdir is "skills", so path == repo_root / "skills"
        assert path == _repo_cache_root(repo, "abc123") / "skills"

    def test_skill_cache_path_with_subdir(self) -> None:
        repo = resolve_repo_source(
            "https://github.com/org/repo/tree/main/skills/python"
        )
        root = _repo_cache_root(repo, "abc123")
        path = _skill_cache_path(repo, "abc123")
        # subdir is appended to root, NOT doubled
        assert path == root / "skills" / "python"
        # The subdir ("skills/python") must NOT appear in the repo root path
        # (only the base _CACHE_DIR contains "skills")
        root_suffix = str(root.relative_to(_CACHE_DIR))
        assert "skills" not in root_suffix

    def test_different_subdirs_same_repo_sha_get_separate_paths(self) -> None:
        """Two skills from the same repo@SHA but different subdirs must
        produce different cache paths, both under the same repo_root."""
        repo_a = resolve_repo_source(
            "https://github.com/org/repo/tree/main/skills/python"
        )
        repo_b = resolve_repo_source(
            "https://github.com/org/repo/tree/main/skills/rust"
        )
        sha = "abc123"
        # Same repo root
        assert _repo_cache_root(repo_a, sha) == _repo_cache_root(repo_b, sha)
        # Different skill cache paths
        path_a = _skill_cache_path(repo_a, sha)
        path_b = _skill_cache_path(repo_b, sha)
        assert path_a != path_b
        assert path_a.name == "python"
        assert path_b.name == "rust"

    def test_subdir_not_doubled_in_cache_path(self) -> None:
        """Regression: subdir was previously appended to both the git cwd and
        the sparse-checkout path, producing doubled directories."""
        repo = resolve_repo_source(
            "https://github.com/org/repo/tree/main/deep/nested/path"
        )
        path = _skill_cache_path(repo, "sha123")
        # The subdir components should appear exactly once (use Path parts
        # so this works on both Unix and Windows).
        subdir_parts = ("deep", "nested", "path")
        parts = path.parts
        first_idx = None
        for i in range(len(parts) - len(subdir_parts) + 1):
            if parts[i : i + len(subdir_parts)] == subdir_parts:
                if first_idx is not None:
                    pytest.fail(f"Subdir appears more than once in {path}")
                first_idx = i
        assert first_idx is not None, f"Subdir not found in {path}"

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("host", "/example.com"),
            ("host", "example..com"),
            ("host", "user@example.com"),
            ("org", ".."),
            ("org", "org/repo"),
            ("name", "/repo"),
            ("name", "-repo"),
            ("ref", "-branch"),
        ],
    )
    def test_rejects_invalid_repo_fields(self, field: str, value: str) -> None:
        repo = replace(resolve_repo_source("org/repo"), **{field: value})
        with pytest.raises(ValueError):
            _repo_cache_root(repo, "abc123")
        with pytest.raises(ValueError):
            _skill_cache_path(repo, "abc123")

    @pytest.mark.parametrize(
        "sha", ["", ".", "..", "-sha", "a/b", r"a\b", "a\0b", "/sha"]
    )
    def test_rejects_invalid_cache_sha(self, sha: str) -> None:
        repo = resolve_repo_source("org/repo")
        with pytest.raises(ValueError):
            _repo_cache_root(repo, sha)
        with pytest.raises(ValueError):
            _skill_cache_path(repo, sha)

    @pytest.mark.parametrize(
        "subdir",
        [
            "",
            "/skills",
            "skills//test",
            "skills/.",
            "skills/..",
            "skills/-test",
            r"skills\test",
            "skills/test\0",
        ],
    )
    def test_rejects_invalid_direct_subdir(self, subdir: str) -> None:
        repo = replace(resolve_repo_source("org/repo"), subdir=subdir)
        with pytest.raises(ValueError):
            _skill_cache_path(repo, "abc123")

    def test_cache_paths_stay_inside_cache(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr("harbor.skills._CACHE_DIR", tmp_path)
        repo = resolve_repo_source("https://example.com/org/repo/tree/v1/skills/python")
        root = _repo_cache_root(repo, "abc123")
        skill = _skill_cache_path(repo, "abc123")
        assert root.relative_to(tmp_path).parts == (
            "example.com",
            "org",
            "repo",
            "abc123",
        )
        assert skill.relative_to(root).parts == ("skills", "python")

    def test_cache_hit_rejects_symlinked_subdir_parent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = tmp_path / "cache"
        monkeypatch.setattr("harbor.skills._CACHE_DIR", cache)
        repo = resolve_repo_source("https://example.com/org/repo/tree/v1/skills/python")
        root = _repo_cache_root(repo, "abc123")
        root.mkdir(parents=True)
        target = tmp_path / "target"
        (target / "python").mkdir(parents=True)
        (target / "python" / "SKILL.md").write_text("# Test\n")
        (root / "skills").symlink_to(target, target_is_directory=True)

        with pytest.raises(ValueError):
            _skill_cache_path(repo, "abc123")


class TestGitEnv:
    @pytest.mark.parametrize("existing_count", [None, 0, 2])
    def test_appends_hardened_config(
        self, monkeypatch: pytest.MonkeyPatch, existing_count: int | None
    ) -> None:
        existing = [("user.name", "Harbor Test"), ("core.symlinks", "true")][
            : existing_count or 0
        ]
        monkeypatch.setenv("GIT_TERMINAL_PROMPT", "1")
        if existing_count is None:
            monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
        else:
            monkeypatch.setenv("GIT_CONFIG_COUNT", str(existing_count))
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        for i, (key, value) in enumerate(existing):
            monkeypatch.setenv(f"GIT_CONFIG_KEY_{i}", key)
            monkeypatch.setenv(f"GIT_CONFIG_VALUE_{i}", value)

        env = _git_env()
        count = int(env["GIT_CONFIG_COUNT"])
        pairs = [
            (env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"])
            for i in range(count)
        ]
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert pairs[: len(existing)] == existing
        assert dict(pairs[len(existing) :]) == {
            "core.hooksPath": os.devnull,
            "core.fsmonitor": "false",
            "core.symlinks": "false",
            "submodule.recurse": "false",
            "protocol.ext.allow": "never",
        }
        assert os.environ["GIT_TERMINAL_PROMPT"] == "1"
        assert os.environ.get("GIT_CONFIG_COUNT") == (
            str(existing_count) if existing_count is not None else None
        )


class TestResolveSha:
    @pytest.mark.parametrize(
        "sha", ["a" * 39, "a" * 65, "z" * 40, "abc123", "a" * 39 + "-"]
    )
    def test_rejects_invalid_output(
        self, monkeypatch: pytest.MonkeyPatch, sha: str
    ) -> None:
        def ls_remote(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, f"{sha}\tHEAD\n", "")

        monkeypatch.setattr("harbor.skills.subprocess.run", ls_remote)
        with pytest.raises(ValueError):
            _resolve_sha(resolve_repo_source("org/repo"))

    @pytest.mark.parametrize("sha", ["aB" * 20, "a" * 41, "aB" * 32])
    def test_resolves_valid_output(
        self, monkeypatch: pytest.MonkeyPatch, sha: str
    ) -> None:
        repo = resolve_repo_source("org/repo@feature/branch")

        def ls_remote(cmd, **kwargs):
            assert cmd == ["git", "ls-remote", "--", repo.clone_url, repo.ref]
            assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"
            return subprocess.CompletedProcess(
                cmd, 0, f"{sha}\trefs/heads/feature/branch\n", ""
            )

        monkeypatch.setattr("harbor.skills.subprocess.run", ls_remote)
        assert _resolve_sha(repo) == sha


# ---------------------------------------------------------------------------
# get_git_skill_metadata – symlink handling
# ---------------------------------------------------------------------------


class TestGetGitSkillMetadataSymlink:
    def test_resolved_symlink_still_matches(self, tmp_path: Path, monkeypatch) -> None:
        """When _CACHE_DIR has a symlink component, resolved skill paths
        should still match after _CACHE_DIR.resolve()."""
        real_cache = tmp_path / "real_cache" / "harbor" / "skills"
        real_cache.mkdir(parents=True)
        link = tmp_path / "link_cache"
        link.symlink_to(tmp_path / "real_cache")

        fake_cache_dir = link / "harbor" / "skills"
        monkeypatch.setattr("harbor.skills._CACHE_DIR", fake_cache_dir)

        # Build a cached skill path using the real (resolved) path,
        # as _find_skill_dirs would produce via Path.resolve()
        cached_skill = (
            real_cache / "github.com" / "org" / "repo" / "abc123" / "my-skill"
        )
        cached_skill.mkdir(parents=True)

        result = get_git_skill_metadata(cached_skill)
        assert result is not None
        url, sha = result
        assert url == "https://github.com/org/repo"
        assert sha == "abc123"


# ---------------------------------------------------------------------------
# _checkout_skills – stale .git recovery
# ---------------------------------------------------------------------------


class TestCheckoutSkillsStaleGit:
    def test_stale_git_dir_cleaned_before_init(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_git_env
    ) -> None:
        """Remove a stale origin so checkout reaches the fetch step."""
        # Fail fetch locally, without network access or credential prompts.
        monkeypatch.setattr(
            ResolvedRepo, "clone_url", (tmp_path / "missing-repo").as_uri()
        )
        repo = resolve_repo_source("org/repo")
        repo_root = tmp_path / "repo_root"
        repo_root.mkdir()

        # Simulate stale .git with a configured remote
        stale_git = repo_root / ".git"
        stale_git.mkdir()
        (stale_git / "config").write_text(
            '[remote "origin"]\n\turl = https://github.com/org/repo.git\n'
        )

        with pytest.raises(RuntimeError, match="Git command failed: git fetch"):
            _checkout_skills(repo, "abc123", repo_root)

        assert not stale_git.exists()

    def test_stale_git_symlink_is_unlinked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_git_env
    ) -> None:
        monkeypatch.setattr(
            ResolvedRepo, "clone_url", (tmp_path / "missing-repo").as_uri()
        )
        repo = resolve_repo_source("org/repo")
        repo_root = tmp_path / "repo_root"
        repo_root.mkdir()
        target = tmp_path / "target"
        target.mkdir()
        sentinel = target / "sentinel"
        sentinel.write_text("keep")
        stale_git = repo_root / ".git"
        stale_git.symlink_to(target, target_is_directory=True)

        with pytest.raises(RuntimeError, match="Git command failed: git fetch"):
            _checkout_skills(repo, "abc123", repo_root)

        assert not stale_git.exists()
        assert not stale_git.is_symlink()
        assert sentinel.read_text() == "keep"


class TestCheckoutSkills:
    @pytest.mark.parametrize("sha", ["", "abc", "z" * 40, "a" * 65, "a/b", "-abc"])
    def test_rejects_invalid_sha(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sha: str
    ) -> None:
        def unexpected_git(*args, **kwargs):
            pytest.fail("Invalid SHA reached git")

        monkeypatch.setattr("harbor.skills.subprocess.run", unexpected_git)
        with pytest.raises(ValueError):
            _checkout_skills(resolve_repo_source("org/repo"), sha, tmp_path / "repo")

    def test_rejects_symlinked_repo_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def unexpected_git(*args, **kwargs):
            pytest.fail("Symlinked repo root reached git")

        monkeypatch.setattr("harbor.skills.subprocess.run", unexpected_git)
        target = tmp_path / "target"
        target.mkdir()
        sentinel = target / "sentinel"
        sentinel.write_text("keep")
        repo_root = tmp_path / "repo_root"
        repo_root.symlink_to(target, target_is_directory=True)

        with pytest.raises(ValueError):
            _checkout_skills(resolve_repo_source("org/repo"), "abc123", repo_root)
        assert sentinel.read_text() == "keep"

    def test_failed_checkout_unlinks_subdir_symlink(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo_root = tmp_path / "repo_root"
        repo_root.mkdir()
        target = tmp_path / "target"
        target.mkdir()
        sentinel = target / "sentinel"
        sentinel.write_text("keep")
        skills = repo_root / "skills"
        skills.symlink_to(target, target_is_directory=True)

        def failed_git(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, "", "test failure")

        monkeypatch.setattr("harbor.skills.subprocess.run", failed_git)
        with pytest.raises(RuntimeError):
            _checkout_skills(resolve_repo_source("org/repo"), "abc123", repo_root)
        assert not skills.is_symlink()
        assert sentinel.read_text() == "keep"

    def test_failed_nested_checkout_preserves_symlink_target(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo_root = tmp_path / "repo_root"
        repo_root.mkdir()
        target = tmp_path / "target"
        (target / "python").mkdir(parents=True)
        sentinel = target / "python" / "sentinel"
        sentinel.write_text("keep")
        (repo_root / "skills").symlink_to(target, target_is_directory=True)
        repo = resolve_repo_source("https://example.com/org/repo/tree/v1/skills/python")

        def failed_git(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, "", "test failure")

        monkeypatch.setattr("harbor.skills.subprocess.run", failed_git)
        with pytest.raises((ValueError, RuntimeError)):
            _checkout_skills(repo, "abc123", repo_root)
        assert sentinel.read_text() == "keep"

    def test_local_checkout_disables_hooks_and_symlinks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_git_env
    ) -> None:
        source = tmp_path / "source"
        source.mkdir()

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", *args],
                cwd=source,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init", "--quiet")
        git("config", "user.name", "Harbor Test")
        git("config", "user.email", "test@example.com")
        git("config", "core.symlinks", "true")
        skills = source / "skills"
        skills.mkdir()
        (skills / "SKILL.md").write_text("# Test\n")
        (skills / "link").symlink_to("SKILL.md")
        git("add", "--", "skills")
        git("commit", "--quiet", "-m", "Add test skill")
        sha = git("rev-parse", "HEAD")

        hooks = tmp_path / "git-template" / "hooks"
        hooks.mkdir()
        hook = hooks / "post-checkout"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        monkeypatch.setattr(ResolvedRepo, "clone_url", source.as_uri())

        repo_root = tmp_path / "repo_root"
        _checkout_skills(resolve_repo_source("org/repo"), sha, repo_root)
        checked_out = repo_root / "skills"
        assert (checked_out / "SKILL.md").read_text() == "# Test\n"
        link = checked_out / "link"
        assert not link.is_symlink()
        assert link.read_text() == "SKILL.md"
        assert not (repo_root / ".git").exists()


class TestSelectLsRemoteSha:
    """Regression tests for harbor-framework/harbor#2924."""

    def test_prefers_refs_heads_over_refs_for(self) -> None:
        from harbor.skills import select_ls_remote_sha

        output = "aaaa\trefs/for/main\nbbbb\trefs/heads/main\n"
        assert select_ls_remote_sha(output, "main") == "bbbb"

    def test_prefers_tag_over_review_ref(self) -> None:
        from harbor.skills import select_ls_remote_sha

        output = "aaaa\trefs/for/v1.0\nbbbb\trefs/tags/v1.0\n"
        assert select_ls_remote_sha(output, "v1.0") == "bbbb"

    def test_exact_head(self) -> None:
        from harbor.skills import select_ls_remote_sha

        assert select_ls_remote_sha("cccc\tHEAD\n", "HEAD") == "cccc"

    def test_fully_qualified_ref(self) -> None:
        from harbor.skills import select_ls_remote_sha

        output = "dddd\trefs/heads/main\n"
        assert select_ls_remote_sha(output, "refs/heads/main") == "dddd"

    def test_suffix_match_skips_refs_for(self) -> None:
        from harbor.skills import select_ls_remote_sha

        output = "aaaa\trefs/for/main\nbbbb\trefs/remotes/origin/main\n"
        assert select_ls_remote_sha(output, "main") == "bbbb"

    def test_falls_back_to_first_line(self) -> None:
        from harbor.skills import select_ls_remote_sha

        assert select_ls_remote_sha("aaaa\trefs/for/main\n", "main") == "aaaa"
