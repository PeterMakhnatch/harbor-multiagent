import json
import os
import stat
from contextlib import aclosing

import httpx
import pytest

from harbor.environments.sbx.cloud import files
from harbor.environments.sbx.options import CloudOptions

from .test_files import Chunks, body, owner, part


@pytest.mark.parametrize(
    "remote",
    [
        "relative",
        "/",
        "/directory/",
        "/directory/../file",
        r"/directory\..\file",
        "//host/file",
        "/directory//file",
        "/file\x00",
        "/file\n",
        "/file\x7f",
    ],
)
async def test_invalid_remote_paths_fail_before_local_or_network_side_effects(
    tmp_path, remote
):
    source = tmp_path / "source"
    source.write_bytes(b"local data")
    target = tmp_path / "new-parent" / "target"

    def respond(request):
        pytest.fail("Invalid transfer must not dispatch a request")

    async with owner(respond) as clients:
        with pytest.raises(OSError, match="Invalid sandbox file path"):
            await files.upload(clients, source, remote)
        with pytest.raises(OSError, match="Invalid sandbox file path"):
            await files.download(clients, remote, target)
    assert not target.parent.exists()
    assert source.read_bytes() == b"local data"


async def test_upload_rejects_nonregular_sources_without_dispatch(tmp_path):
    regular = tmp_path / "regular"
    regular.write_bytes(b"local data")
    link = tmp_path / "link"
    link.symlink_to(regular)
    directory = tmp_path / "directory"
    directory.mkdir()
    sources = [link, directory]
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "fifo"
        os.mkfifo(fifo)
        sources.append(fifo)

    def respond(request):
        pytest.fail("Nonregular sources must not dispatch a request")

    async with owner(respond) as clients:
        for source in sources:
            with pytest.raises(OSError, match="regular file"):
                await files.upload(clients, source, "/remote")
    assert regular.read_bytes() == b"local data"


async def test_download_rejects_symbolic_link_target_before_dispatch(tmp_path):
    existing = tmp_path / "existing"
    existing.write_bytes(b"original")
    target = tmp_path / "target"
    target.symlink_to(existing)

    def respond(request):
        pytest.fail("Invalid download target must not dispatch a request")

    async with owner(respond) as clients:
        with pytest.raises(OSError, match="regular file"):
            await files.download(clients, "/remote", target)
    assert target.is_symlink()
    assert existing.read_bytes() == b"original"
    assert set(tmp_path.iterdir()) == {existing, target}


async def test_upload_rejects_oversized_source_before_dispatch(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_FILE_BYTES", 8)
    source = tmp_path / "source"
    source.write_bytes(b"123456789")

    def respond(request):
        pytest.fail("Oversized source must not dispatch a request")

    async with owner(respond) as clients:
        with pytest.raises(OSError, match="size limit"):
            await files.upload(clients, source, "/remote")


async def test_upload_accepts_binary_file_at_exact_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_FILE_BYTES", 8)
    source = tmp_path / "source"
    payload = b"\x00\xff123456"
    source.write_bytes(payload)

    async def respond(request):
        assert payload in await request.aread()
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, json={"filesWritten": 1})

    async with owner(respond) as clients:
        await files.upload(clients, source, "/remote")


async def test_upload_limit_applies_while_file_grows(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_FILE_BYTES", 8)
    source = tmp_path / "source"
    source.write_bytes(b"12345678")
    async with aclosing(files.upload_body(source, "/remote", "boundary")) as stream:
        await anext(stream)
        with source.open("ab") as output:
            output.write(b"9")
        with pytest.raises(OSError, match="size limit"):
            async for _ in stream:
                pass


async def test_download_exact_limit_succeeds_and_oversize_preserves_file(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(files, "_FILE_BYTES", 8)
    target = tmp_path / "target"
    payload = b"\x00\xff123456"
    transport = [Chunks(body(payload)), Chunks(body(payload + b"7"))]

    def respond(request):
        return httpx.Response(
            200,
            headers={"content-type": "multipart/mixed; boundary=file"},
            stream=transport.pop(0),
        )

    async with owner(respond) as clients:
        await files.download(clients, "/remote", target)
        assert target.read_bytes() == payload
        with pytest.raises(OSError, match="size limit"):
            await files.download(clients, "/remote", target)
    assert target.read_bytes() == payload
    assert list(tmp_path.iterdir()) == [target]


async def test_download_rejects_excess_multipart_overhead(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_FILE_BYTES", 8)
    monkeypatch.setattr(files, "_WIRE_OVERHEAD_BYTES", 32)
    target = tmp_path / "target"
    target.write_bytes(b"original")
    async with owner(
        lambda _: httpx.Response(
            200,
            headers={"content-type": "multipart/mixed; boundary=file"},
            stream=Chunks(body(b"data")),
        )
    ) as clients:
        with pytest.raises(OSError, match="multipart transfer size limit"):
            await files.download(clients, "/remote", target)
    assert target.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    "mode", [stat.S_IFDIR | 0o755, stat.S_IFLNK | 0o777, stat.S_IFIFO]
)
async def test_download_rejects_nonregular_file_modes(tmp_path, mode):
    target = tmp_path / "target"
    target.write_bytes(b"original")
    async with owner(
        lambda _: httpx.Response(
            200,
            headers={"content-type": "multipart/mixed; boundary=file"},
            content=body(b"data", mode=mode),
        )
    ) as clients:
        with pytest.raises(OSError, match="invalid file mode"):
            await files.download(clients, "/remote", target)
    assert target.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [target]


async def test_download_accepts_regular_file_with_type_bits(tmp_path):
    target = tmp_path / "target"
    async with owner(
        lambda _: httpx.Response(
            200,
            headers={"content-type": "multipart/mixed; boundary=file"},
            content=body(b"data", mode=stat.S_IFREG | 0o640),
        )
    ) as clients:
        await files.download(clients, "/remote", target)
    assert target.read_bytes() == b"data"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


async def test_download_rejects_unexpected_content_encoding(tmp_path):
    target = tmp_path / "target"
    target.write_bytes(b"original")
    stream = Chunks(body(b"data"))

    def respond(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(
            200,
            headers={
                "content-type": "multipart/mixed; boundary=file",
                "content-encoding": "gzip",
            },
            stream=stream,
        )

    async with owner(respond) as clients:
        with pytest.raises(OSError, match="content encoding"):
            await files.download(clients, "/remote", target)
    assert stream.closed
    assert target.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("boundary", ["", "a" * 71, "first\nsecond"])
async def test_upload_body_rejects_invalid_boundary_before_content(tmp_path, boundary):
    source = tmp_path / "source"
    source.write_bytes(b"local data")
    async with aclosing(files.upload_body(source, "/remote", boundary)) as stream:
        with pytest.raises(OSError, match="multipart boundary"):
            await anext(stream)


@pytest.mark.parametrize("name", ["error", "stream-error"])
async def test_download_diagnostic_does_not_reflect_unknown_code(tmp_path, name):
    code = "UnrecognizedServiceCode"
    failure = {"code": code}
    error = {"path": "/remote", "failure": failure} if name == "error" else failure
    target = tmp_path / "target"
    target.write_bytes(b"original")
    async with owner(
        lambda _: httpx.Response(
            200,
            headers={"content-type": "multipart/mixed; boundary=file"},
            content=part(name, json.dumps(error).encode()) + b"--file--\r\n",
        )
    ) as clients:
        with pytest.raises(OSError, match=r"\(unknown\)") as caught:
            await files.download(clients, "/remote", target)
    assert code not in str(caught.value)
    assert target.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [target]


async def test_download_retry_truncates_staging_before_shorter_file(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("tenacity.wait.random.uniform", lambda *_: 0)
    target = tmp_path / "target"
    target.write_bytes(b"original")
    responses = iter([body(b"longer first attempt")[:-3], body(b"x")])

    def respond(request):
        assert target.read_bytes() == b"original"
        return httpx.Response(
            200,
            headers={"content-type": "multipart/mixed; boundary=file"},
            content=next(responses),
        )

    async with owner(respond, options=CloudOptions(reconnect_attempts=1)) as clients:
        await files.download(clients, "/remote", target)
    assert target.read_bytes() == b"x"
    assert list(tmp_path.iterdir()) == [target]
