import json
import os
import signal
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from harbor.models.job.config import DatasetConfig
from harbor.models.registry import DatasetSpec, RegistryTaskId
from harbor.registry.client import git_repo
from harbor.registry.client.git_repo import (
    GitRepoRegistryClient,
    ResolvedRepo,
    resolve_repo_source,
)


_GIT_PREFIX = (
    "git",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.symlinks=false",
    "-c",
    "submodule.recurse=false",
    "-c",
    "protocol.ext.allow=never",
)


@pytest.mark.unit
class TestResolveRepoSource:
    def test_bare_org_name_defaults_to_github(self):
        resolved = resolve_repo_source("Proximal-Labs/frontier-swe")
        assert resolved.host == "github.com"
        assert resolved.org == "Proximal-Labs"
        assert resolved.name == "frontier-swe"
        assert resolved.git_url == "https://github.com/Proximal-Labs/frontier-swe.git"
        assert resolved.ref is None
        assert resolved.resolved_sha is None

    def test_github_tree_url_extracts_ref_and_subdir(self):
        resolved = resolve_repo_source(
            "https://github.com/org/name/tree/main/benchmarks/swe"
        )
        assert resolved.ref == "main"
        assert resolved.subdir == "benchmarks/swe"
        assert resolved.git_url == "https://github.com/org/name"

    def test_huggingface_dataset_url_strips_datasets_prefix(self):
        resolved = resolve_repo_source("https://huggingface.co/datasets/org/name@v1.2")
        assert resolved.host == "huggingface.co"
        assert resolved.org == "org"
        assert resolved.ref == "v1.2"

    def test_sha_ref_populates_resolved_sha(self):
        sha = "a" * 40
        resolved = resolve_repo_source(f"org/name@{sha}")
        assert resolved.resolved_sha == sha

    def test_local_paths_rejected(self):
        for source in ["./local/path", "/abs/path", "~/datasets"]:
            with pytest.raises(ValueError, match="git-only"):
                resolve_repo_source(source)

    def test_conflicting_refs_rejected(self):
        with pytest.raises(ValueError, match="Conflicting refs"):
            resolve_repo_source("https://github.com/org/name/tree/main/sub@other")

    @pytest.mark.parametrize(
        "source,git_url,host",
        [
            (
                "git@example.com:org/name.git@release/v1",
                "git@example.com:org/name.git",
                "example.com",
            ),
            (
                "https://example.com:8443/org/name.git@release/v1",
                "https://example.com:8443/org/name.git",
                "example.com",
            ),
        ],
    )
    def test_valid_remote_coordinates(self, source, git_url, host):
        resolved = resolve_repo_source(source)
        assert (resolved.host, resolved.org, resolved.name) == (host, "org", "name")
        assert resolved.git_url == git_url
        assert resolved.ref == "release/v1"
        GitRepoRegistryClient(repo=resolved)

    @pytest.mark.parametrize(
        "template",
        [
            "https://example.com/{}/name",
            "https://example.com/org/{}",
            "git@example.com:{}/name",
            "git@example.com:org/{}",
            "org/{}",
            "org/name@{}",
            "https://example.com/org/name/tree/main/tasks/{}",
        ],
    )
    @pytest.mark.parametrize(
        "invalid",
        [".", "..", "-name", "a\\b", "a?b", "a#b", "a b", "a\tb", "a\nb", "a\0b"],
    )
    def test_invalid_coordinate_segments(self, template, invalid):
        with pytest.raises(ValueError):
            resolve_repo_source(template.format(invalid))

    @pytest.mark.parametrize(
        "source",
        [
            "https://user:pass@example.com/org/name",
            "https://user@example.com/org/name",
            "https://-example.com/org/name",
            "https://example.com/org/.git",
            "https://example.com/org/..git",
            "git@-example.com:org/name",
            "git@example.com:org/...git",
            "git@host:/org/name",
            "git@host::org/name",
            "https://example.com/org/name/tree/main//nested",
            "-org/name",
            "org/.git",
            "org//name",
            " org/name",
            "org/name ",
        ],
    )
    def test_invalid_remote_sources(self, source):
        with pytest.raises(ValueError):
            resolve_repo_source(source)


@pytest.mark.unit
class TestDatasetConfigRepoValidation:
    def test_repo_only_is_valid(self):
        config = DatasetConfig(repo="org/name")
        assert config.is_repo()
        assert not config.is_local()

    def test_repo_with_registry_url_rejected(self):
        with pytest.raises(ValueError, match="registry_url"):
            DatasetConfig(repo="org/name", registry_url="https://example.com/r.json")

    def test_repo_with_path_and_name_rejected(self):
        with pytest.raises(ValueError, match="'path' and 'name'"):
            DatasetConfig(repo="org/name", path=Path("tasks"), name="swe-lite")


@pytest.mark.unit
class TestGitRepoRegistryClient:
    def _make_client(self, **kwargs) -> GitRepoRegistryClient:
        repo = ResolvedRepo(
            host="github.com",
            org="test-org",
            name="test-repo",
            git_url="https://github.com/test-org/test-repo.git",
            **kwargs,
        )
        return GitRepoRegistryClient(repo=repo)

    def test_registry_rel_path_default(self):
        client = self._make_client()
        assert client._registry_rel_path() == "registry.json"

    def test_registry_rel_path_custom_directory(self):
        repo = ResolvedRepo(
            host="github.com",
            org="o",
            name="n",
            git_url="https://github.com/o/n.git",
        )
        client = GitRepoRegistryClient(repo=repo, registry_path=Path("benchmarks"))
        assert client._registry_rel_path() == "benchmarks/registry.json"

    def test_registry_rel_path_explicit_json_file(self):
        repo = ResolvedRepo(
            host="github.com",
            org="o",
            name="n",
            git_url="https://github.com/o/n.git",
        )
        client = GitRepoRegistryClient(
            repo=repo, registry_path=Path("some/path/my-registry.json")
        )
        assert client._registry_rel_path() == "some/path/my-registry.json"

    def test_effective_subdir_defaults_to_tasks(self):
        client = self._make_client()
        assert client._effective_subdir() == "tasks"

    def test_effective_subdir_from_path(self):
        repo = ResolvedRepo(
            host="github.com",
            org="o",
            name="n",
            git_url="https://github.com/o/n.git",
        )
        client = GitRepoRegistryClient(repo=repo, path=Path("bench/swe"))
        assert client._effective_subdir() == "bench/swe"

    def test_effective_subdir_from_url_subdir(self):
        client = self._make_client(subdir="custom/tasks")
        assert client._effective_subdir() == "custom/tasks"

    def test_path_and_url_subdir_conflict_rejected(self):
        repo = ResolvedRepo(
            host="github.com",
            org="o",
            name="n",
            git_url="https://github.com/o/n.git",
            subdir="from-url",
        )
        with pytest.raises(ValueError, match="Subdirectory specified twice"):
            GitRepoRegistryClient(repo=repo, path=Path("from-flag"))

    def test_load_registry_specs(self, tmp_path):
        registry_data = [
            {
                "name": "swe-lite",
                "version": "1.0",
                "description": "test",
                "tasks": [
                    {
                        "name": "task-1",
                        "git_url": "https://github.com/org/repo.git",
                        "git_commit_id": "abc123",
                        "path": "tasks/task-1",
                    }
                ],
            }
        ]
        registry_file = tmp_path / "registry.json"
        registry_file.write_text(json.dumps(registry_data))

        client = self._make_client()
        specs = client._load_registry_specs(registry_file)
        assert len(specs) == 1
        assert specs[0].name == "swe-lite"
        assert len(specs[0].tasks) == 1

    def test_spec_to_metadata_fills_git_fields(self):
        sha = "a" * 40
        client = self._make_client(resolved_sha=sha)
        spec = DatasetSpec(
            name="ds",
            version="1.0",
            description="test",
            tasks=[
                RegistryTaskId(name="t", path=Path("tasks/t")),
            ],
        )
        metadata = client._spec_to_metadata(spec, sha)
        assert metadata.name == "ds"
        assert len(metadata.task_ids) == 1
        assert metadata.task_ids[0].git_url == client._repo.git_url
        assert metadata.task_ids[0].git_commit_id == sha

    async def test_implicit_metadata_enumerates_via_ls_tree_without_checkout(self):
        """Implicit enumeration reads the git tree only: no checkout, no blobs."""
        sha = "a" * 40
        client = self._make_client(resolved_sha=sha)

        calls: list[tuple[str, ...]] = []

        async def fake_run_git(*args, cwd=None, input=None):
            calls.append(tuple(str(a) for a in args))

        async def fake_run_git_stdout(*args, cwd=None):
            str_args = [str(a) for a in args]
            calls.append(tuple(str_args))
            if "ls-tree" in str_args and "-d" in str_args:
                return "tasks"  # subdir exists as a tree
            if "ls-tree" in str_args and "registry.json" in str_args:
                return ""  # no registry.json present
            if "ls-tree" in str_args and "-r" in str_args:
                return "\n".join(
                    [
                        "tasks/alpha/task.toml",
                        "tasks/alpha/solution.sh",
                        "tasks/beta/task.toml",
                        "tasks/beta/nested/data.bin",
                        "tasks/not-a-task/README.md",
                    ]
                )
            return ""

        client._task_client._run_git = fake_run_git
        client._task_client._run_git_stdout = fake_run_git_stdout

        metadata = await client._get_implicit_metadata()

        task_paths = sorted(t.path.as_posix() for t in metadata.task_ids)
        assert task_paths == ["tasks/alpha", "tasks/beta"]
        assert all(t.git_commit_id == sha for t in metadata.task_ids)
        assert all(t.git_url == client._repo.git_url for t in metadata.task_ids)

        # The whole point of the fix: enumeration must never materialize blobs.
        assert not any("checkout" in call for call in calls)
        assert not any("sparse-checkout" in call for call in calls)
        # And it must use the blobless clone.
        assert any("clone" in call and "--filter=blob:none" in call for call in calls)
        assert all(call[: len(_GIT_PREFIX)] == _GIT_PREFIX for call in calls)
        assert calls[-3:] == [
            (*_GIT_PREFIX, "ls-tree", "-d", "--name-only", sha, "--", "tasks"),
            (*_GIT_PREFIX, "ls-tree", "--name-only", sha, "--", "registry.json"),
            (*_GIT_PREFIX, "ls-tree", "-r", "--name-only", sha, "--", "tasks/"),
        ]

    async def test_implicit_metadata_handles_root_subdir(self):
        """Tasks at the repo root (--path .) enumerate despite no path prefix."""
        sha = "a" * 40
        repo = ResolvedRepo(
            host="github.com",
            org="o",
            name="n",
            git_url="https://github.com/o/n.git",
            resolved_sha=sha,
        )
        client = GitRepoRegistryClient(repo=repo, path=Path("."))
        assert client._effective_subdir() == "."

        calls: list[tuple[str, ...]] = []

        async def fake_run_git(*args, cwd=None, input=None):
            calls.append(tuple(str(a) for a in args))

        async def fake_run_git_stdout(*args, cwd=None):
            str_args = [str(a) for a in args]
            calls.append(tuple(str_args))
            if "ls-tree" in str_args and "registry.json" in str_args:
                return ""
            if "ls-tree" in str_args and "-r" in str_args:
                # git ls-tree emits root-relative paths with no leading "./".
                return "\n".join(
                    [
                        "alpha/task.toml",
                        "alpha/solution.sh",
                        "beta/task.toml",
                        "top-level.txt",
                    ]
                )
            return ""

        client._task_client._run_git = fake_run_git
        client._task_client._run_git_stdout = fake_run_git_stdout

        metadata = await client._get_implicit_metadata()

        task_paths = sorted(t.path.as_posix() for t in metadata.task_ids)
        assert task_paths == ["alpha", "beta"]
        # The root listing must not pass a path arg (which would carry a "./").
        assert not any("-d" in call for call in calls)
        assert all(call[: len(_GIT_PREFIX)] == _GIT_PREFIX for call in calls)
        assert calls[-2:] == [
            (*_GIT_PREFIX, "ls-tree", "--name-only", sha, "--", "registry.json"),
            (*_GIT_PREFIX, "ls-tree", "-r", "--name-only", sha),
        ]

    async def test_implicit_metadata_raises_when_subdir_missing(self):
        client = self._make_client(resolved_sha="a" * 40)

        async def fake_run_git(*args, cwd=None, input=None):
            pass

        async def fake_run_git_stdout(*args, cwd=None):
            return ""  # subdir tree lookup returns nothing

        client._task_client._run_git = fake_run_git
        client._task_client._run_git_stdout = fake_run_git_stdout

        with pytest.raises(ValueError, match="not found"):
            await client._get_implicit_metadata()

    @pytest.mark.parametrize("field", ["host", "org", "name", "ref", "subdir"])
    @pytest.mark.parametrize("invalid", [".", "..", "-name", "a\\b", "a b", "a\0b"])
    def test_client_rejects_invalid_direct_coordinates(self, field, invalid):
        coordinates = dict(
            host="example.com",
            org="org",
            name="name",
            git_url="https://example.com/org/name",
        )
        coordinates[field] = invalid
        with pytest.raises(ValueError):
            client = GitRepoRegistryClient(repo=ResolvedRepo(**coordinates))
            client._effective_subdir()

    @pytest.mark.parametrize(
        "git_url",
        [
            "https://user:pass@example.com/org/name",
            "https://example.com/org/name?query",
            "https://example.com/org/name#fragment",
            "https://example.com/org/../name",
            "https://example.com/org/-name",
            "https://example.com/org/a\\b",
            "git@host/folder:org/name",
        ],
    )
    def test_client_rejects_invalid_direct_git_urls(self, git_url):
        with pytest.raises(ValueError):
            GitRepoRegistryClient(
                repo=ResolvedRepo(
                    host="example.com", org="org", name="name", git_url=git_url
                )
            )

    @pytest.mark.parametrize("flag", ["path", "registry_path"])
    @pytest.mark.parametrize(
        "invalid",
        [
            "/absolute",
            "tasks/../other",
            "tasks/-other",
            "tasks/a\\b",
            "tasks/a\0b",
            "tasks/a\rb",
            "tasks/a\nb",
            "tasks/data[1]",
            "tasks/a?b",
            "tasks/a#b",
            "tasks/user:pass@host",
        ],
    )
    def test_invalid_path_flags(self, flag, invalid):
        repo = resolve_repo_source("org/name")
        with pytest.raises(ValueError):
            client = GitRepoRegistryClient(repo=repo, **{flag: Path(invalid)})
            if flag == "path":
                client._effective_subdir()
            else:
                client._registry_rel_path()

    def test_registry_path_dot_rejected(self):
        with pytest.raises(ValueError):
            client = GitRepoRegistryClient(
                repo=resolve_repo_source("org/name"), registry_path=Path(".")
            )
            client._registry_rel_path()

    @pytest.mark.parametrize("invalid", ["not-a-sha", "a" * 39, "g" * 40, "a" * 64])
    async def test_invalid_ls_remote_sha_does_not_poison_cache(self, invalid):
        sha = "a" * 40
        client = self._make_client(ref="main")
        outputs = iter([f"{invalid}\trefs/heads/main", f"{sha}\trefs/heads/main"])
        calls = []

        async def fake_run_git_stdout(*args, cwd=None):
            calls.append(args)
            return next(outputs)

        client._task_client._run_git_stdout = fake_run_git_stdout
        with pytest.raises(ValueError):
            await client._get_resolved_sha()
        assert await client._get_resolved_sha() == sha
        assert await client._get_resolved_sha() == sha
        assert (
            calls
            == [(*_GIT_PREFIX, "ls-remote", "--", client._repo.git_url, "main")] * 2
        )

    async def test_client_rejects_invalid_pre_resolved_sha(self):
        with pytest.raises(ValueError):
            client = self._make_client(resolved_sha="not-a-sha")
            await client._get_resolved_sha()

    @pytest.mark.parametrize("sparse", [False, True])
    async def test_clone_command_boundaries(self, sparse):
        sha = "a" * 40
        client = self._make_client(resolved_sha=sha)
        calls = []

        async def fake_run_git(*args, cwd=None, input=None):
            calls.append((args, cwd, input))

        client._task_client._run_git = fake_run_git
        checkout = (
            client._sparse_checkout(["data/registry.json"], sha)
            if sparse
            else client._tree_only_clone(sha)
        )
        async with checkout as repo_dir:
            assert all(args[: len(_GIT_PREFIX)] == _GIT_PREFIX for args, _, _ in calls)
            commands = [args[len(_GIT_PREFIX)] for args, _, _ in calls]
            assert len(set(commands)) == len(commands)
            by_command = dict(zip(commands, calls, strict=True))
            assert by_command["clone"] == (
                (
                    *_GIT_PREFIX,
                    "clone",
                    "--filter=blob:none",
                    "--depth",
                    "1",
                    "--no-checkout",
                    "--",
                    client._repo.git_url,
                    repo_dir,
                ),
                None,
                None,
            )
            assert by_command["fetch"] == (
                (*_GIT_PREFIX, "fetch", "--depth", "1", "origin", "--", sha),
                repo_dir,
                None,
            )
            if sparse:
                assert set(commands) == {
                    "clone",
                    "fetch",
                    "sparse-checkout",
                    "checkout",
                }
                assert by_command["sparse-checkout"] == (
                    (*_GIT_PREFIX, "sparse-checkout", "set", "--no-cone", "--stdin"),
                    repo_dir,
                    b"/data/registry.json",
                )
                assert by_command["checkout"] == (
                    (*_GIT_PREFIX, "checkout", "--detach", sha, "--"),
                    repo_dir,
                    None,
                )
                assert commands[-1] == "checkout"
            else:
                assert set(commands) == {"clone", "fetch"}

    @pytest.mark.parametrize("invalid", ["", ".", "..", "-task", "a\\b", "a\0b"])
    async def test_invalid_tree_task_name_rejected(self, invalid):
        client = self._make_client(resolved_sha="a" * 40)

        async def fake_run_git(*args, cwd=None, input=None):
            pass

        async def fake_run_git_stdout(*args, cwd=None):
            if "-d" in args:
                return "tasks"
            if "-r" in args:
                return f"tasks/good/task.toml\ntasks/{invalid}/task.toml"
            return ""

        client._task_client._run_git = fake_run_git
        client._task_client._run_git_stdout = fake_run_git_stdout
        with pytest.raises(ValueError):
            await client._get_implicit_metadata()

    def test_registry_file_symlink_rejected(self, tmp_path):
        target = tmp_path / "data.json"
        target.write_text("[]")
        registry_file = tmp_path / "registry.json"
        registry_file.symlink_to(target)
        client = self._make_client()
        with pytest.raises((OSError, ValueError)):
            client._load_registry_specs(registry_file)

    def test_registry_file_outside_root_rejected(self, tmp_path):
        root = tmp_path / "repo"
        root.mkdir()
        registry_file = tmp_path / "registry.json"
        registry_file.write_text("[]")
        client = self._make_client()
        with pytest.raises((OSError, ValueError)):
            client._load_registry_specs(registry_file, root=root)

    @pytest.mark.parametrize("consumer", ["list", "metadata"])
    @pytest.mark.parametrize("symlinked", [False, True])
    async def test_registry_consumers_read_only_within_checkout(
        self, tmp_path, consumer, symlinked
    ):
        root = tmp_path / "repo"
        root.mkdir()
        data = root / "data"
        target = tmp_path / "data" if symlinked else data
        target.mkdir()
        (target / "registry.json").write_text(
            json.dumps(
                [{"name": "ds", "version": "1.0", "description": "", "tasks": []}]
            )
        )
        if symlinked:
            data.symlink_to(target, target_is_directory=True)
        client = GitRepoRegistryClient(
            repo=resolve_repo_source("org/name@" + "a" * 40),
            registry_path=Path("data"),
        )

        @asynccontextmanager
        async def fake_sparse_checkout(paths, sha):
            assert paths == ["data/registry.json"]
            yield root

        client._sparse_checkout = fake_sparse_checkout

        async def get_dataset():
            if consumer == "list":
                return (await client.list_datasets())[0]
            return await client.get_dataset_metadata("ds")

        if symlinked:
            with pytest.raises((OSError, ValueError)):
                await get_dataset()
        else:
            dataset = await get_dataset()
            assert dataset.name == "ds"
            assert dataset.version == "1.0"

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires POSIX FIFO support")
    def test_registry_fifo_rejected_without_blocking(self, tmp_path):
        registry_file = tmp_path / "registry.json"
        os.mkfifo(registry_file)
        client = self._make_client()

        def fail_on_timeout(signum, frame):
            pytest.fail("Registry read blocked on FIFO")

        previous_handler = signal.signal(signal.SIGALRM, fail_on_timeout)
        signal.alarm(3)
        try:
            with pytest.raises((OSError, ValueError)):
                client._load_registry_specs(registry_file)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous_handler)

    def test_registry_file_size_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(git_repo, "_MAX_REGISTRY_BYTES", 2)
        registry_file = tmp_path / "registry.json"
        registry_file.write_bytes(b"[]")
        client = self._make_client()
        assert client._load_registry_specs(registry_file) == []
        registry_file.write_bytes(b"[] ")
        with pytest.raises(ValueError):
            client._load_registry_specs(registry_file)

    @pytest.mark.parametrize("data", ["{}", '""', "null"])
    def test_registry_requires_list_root(self, tmp_path, data):
        registry_file = tmp_path / "registry.json"
        registry_file.write_text(data)
        with pytest.raises(ValueError):
            self._make_client()._load_registry_specs(registry_file)

    def test_registry_requires_utf8(self, tmp_path):
        registry_file = tmp_path / "registry.json"
        registry_file.write_bytes(
            b'[{"name":"ds","version":"1.0","description":"\xff","tasks":[]}]'
        )
        with pytest.raises(ValueError):
            self._make_client()._load_registry_specs(registry_file)

    def test_registry_spec_count_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(git_repo, "_MAX_REGISTRY_SPECS", 1)
        registry_file = tmp_path / "registry.json"
        spec = {"name": "ds", "version": "1.0", "description": "", "tasks": []}
        client = self._make_client()
        registry_file.write_text(json.dumps([spec]))
        assert len(client._load_registry_specs(registry_file)) == 1
        registry_file.write_text(json.dumps([spec, spec]))
        with pytest.raises(ValueError):
            client._load_registry_specs(registry_file)
