"""Binary-safe file transport and contained archive extraction."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from collections.abc import AsyncGenerator
from contextlib import aclosing
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import IO
from uuid import uuid4

import httpx
from python_multipart.multipart import MultipartParser, parse_options_header

from ..errors import operation_timeout
from . import http
from .client import Clients
from .http import EndpointClient, rejected_before_admission, retry, transient_read

_CHUNK_BYTES = 64 * 1024
_CONTROL_BYTES = 64 * 1024
_HEADER_BYTES = 8 * 1024
_FILE_BYTES = 8 * 1024**3
_WIRE_OVERHEAD_BYTES = 3 * (_CONTROL_BYTES + _HEADER_BYTES + 1024)


def _validate_remote_path(path: str) -> None:
    if (
        not path.startswith("/")
        or len(path) > 4095
        or re.search(r"[\\\x00-\x1f\x7f-\x9f\ud800-\udfff]", path)
        or len(path.encode()) > 4095
        or any(part in {"", ".", ".."} for part in path.split("/")[1:])
    ):
        raise OSError("Invalid sandbox file path")


def _upload_info(source: Path) -> os.stat_result:
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Upload source must be a regular file")
    if info.st_size > _FILE_BYTES:
        raise OSError("Upload exceeds the file transfer size limit")
    return info


def _require_identity_encoding(response: httpx.Response) -> None:
    encoding = response.headers.get("content-encoding", "identity")
    if encoding.strip().lower() != "identity":
        raise OSError("File transfer response has an unsupported content encoding")


class IncompleteDownload(OSError):
    """The stream ended before its complete multipart closing delimiter."""


async def upload_body(
    source: Path, target: str, boundary: str
) -> AsyncGenerator[bytes]:
    _validate_remote_path(target)
    if not re.fullmatch(r"[A-Za-z0-9'()+_,./:=?-]{1,70}", boundary):
        raise OSError("Invalid upload multipart boundary")
    info = _upload_info(source)
    metadata = json.dumps(
        {"path": target, "mode": info.st_mode & 0o777},
        separators=(",", ":"),
    ).encode()
    if len(metadata) > _CONTROL_BYTES:
        raise OSError("Upload metadata exceeds the transfer control limit")
    yield (
        f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\n'
        "Content-Type: application/json\r\n\r\n"
    ).encode()
    yield metadata
    yield (
        f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="content"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    with source.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise OSError("Upload source changed before reading")
        size = 0
        while chunk := stream.read(_CHUNK_BYTES):
            size += len(chunk)
            if size > _FILE_BYTES:
                raise OSError("Upload exceeds the file transfer size limit")
            yield chunk
    yield f"\r\n--{boundary}--\r\n".encode()


async def upload(clients: Clients, source: Path, target: str) -> None:
    _validate_remote_path(target)
    _upload_info(source)

    async def attempt(runtime: EndpointClient) -> None:
        boundary = uuid4().hex
        async with aclosing(upload_body(source, target, boundary)) as body:
            async with runtime.stream(
                "POST",
                "/v1/files/upload",
                content=body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                timeout=clients.options.rpc_timeout,
            ) as response:
                _require_identity_encoding(response)
                raw = bytearray()
                async for chunk in response.aiter_bytes(_CHUNK_BYTES):
                    raw.extend(chunk)
                    if len(raw) > _CONTROL_BYTES:
                        raise OSError(
                            "Upload response exceeds the transfer control limit"
                        )
                try:
                    result = json.loads(raw)
                except (ValueError, RecursionError):
                    raise OSError(
                        "Sandbox returned an invalid upload response"
                    ) from None
                if (
                    not isinstance(result, dict)
                    or type(result.get("filesWritten")) is not int
                    or result["filesWritten"] != 1
                ):
                    raise OSError("Sandbox did not confirm exactly one uploaded file")

    async with operation_timeout(clients.options.transfer_timeout, "file transfer"):
        await retry(
            clients.options,
            lambda: clients.call(attempt),
            rejected_before_admission,
        )


class _Download:
    """Validate the one-file protocol while streaming content directly to disk."""

    def __init__(self, output: IO[bytes], source: str) -> None:
        self.output = output
        self.source = source
        self.mode: int | None = None
        self.phase = "initial"
        self.ended = False
        self.part = b""
        self.header_name = bytearray()
        self.header_value = bytearray()
        self.headers: dict[bytes, bytes] = {}
        self.header_size = 0
        self.control = bytearray()
        self.content_size = 0

    def part_begin(self) -> None:
        self.headers.clear()
        self.header_size = 0
        self.control.clear()

    def header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_chunk(self.header_name, data[start:end])

    def header_value_data(self, data: bytes, start: int, end: int) -> None:
        self._header_chunk(self.header_value, data[start:end])

    def _header_chunk(self, target: bytearray, chunk: bytes) -> None:
        self.header_size += len(chunk)
        if self.header_size > _HEADER_BYTES:
            raise OSError("Download part headers exceed the transfer header limit")
        target.extend(chunk)

    def header_end(self) -> None:
        name = bytes(self.header_name).lower()
        if name in self.headers:
            raise OSError("Download part contains duplicate headers")
        self.headers[name] = bytes(self.header_value)
        self.header_name.clear()
        self.header_value.clear()

    def headers_finished(self) -> None:
        _, disposition = parse_options_header(self.headers.get(b"content-disposition"))
        self.part = disposition.get(b"name", b"")
        if self.part not in {b"metadata", b"content", b"error", b"stream-error"}:
            raise OSError("Download contains an unexpected multipart part")
        media_type, _ = parse_options_header(self.headers.get(b"content-type"))
        expected = (
            b"application/octet-stream"
            if self.part == b"content"
            else b"application/json"
        )
        if media_type != expected:
            raise OSError("Download multipart part has an unexpected content type")
        if self.part == b"metadata" and self.phase != "initial":
            raise OSError("Download returned more than one file or invalid part order")
        if self.part == b"content" and self.phase != "metadata":
            raise OSError("Download content must follow file metadata")

    def part_data(self, data: bytes, start: int, end: int) -> None:
        if self.part == b"content":
            self.content_size += end - start
            if self.content_size > _FILE_BYTES:
                raise OSError("Download exceeds the file transfer size limit")
            self.output.write(data[start:end])
        else:
            self.control.extend(data[start:end])
            if len(self.control) > _CONTROL_BYTES:
                raise OSError("Download metadata exceeds the transfer control limit")

    def part_end(self) -> None:
        if self.part == b"content":
            self.phase = "complete"
            return
        try:
            value = json.loads(self.control.decode("utf-8"))
        except (ValueError, RecursionError):
            raise OSError("Download contains invalid JSON metadata") from None
        if not isinstance(value, dict):
            raise OSError("Download metadata must be a JSON object")
        if self.part in {b"error", b"stream-error"}:
            failure = value.get("failure") if self.part == b"error" else value
            if not isinstance(failure, dict) or not isinstance(
                failure.get("code"), str
            ):
                raise OSError("Download contains an invalid error response")
            code = failure["code"]
            if code not in http.SERVICE_CODES:
                code = "unknown"
            raise OSError(f"Sandbox file download failed ({code})")
        if value.get("path") != self.source:
            raise OSError("Unexpected file in download response")
        # An omitted protobuf scalar represents zero, including a file with mode 000.
        mode = value.get("mode", 0)
        if type(mode) is not int or mode < 0 or mode & ~0o7777 not in {0, stat.S_IFREG}:
            raise OSError("Download metadata contains an invalid file mode")
        self.mode = mode
        self.phase = "metadata"

    def end(self) -> None:
        self.ended = True


async def receive(response: httpx.Response, source: str, output: IO[bytes]) -> int:
    _require_identity_encoding(response)
    media_type, options = parse_options_header(response.headers.get("content-type"))
    boundary = options.get(b"boundary", b"")
    if (
        media_type != b"multipart/mixed"
        or not 1 <= len(boundary) <= 70
        or any(value < 32 or value > 126 for value in boundary)
    ):
        raise OSError("Download response is missing a valid multipart boundary")
    try:
        output.seek(0)
        output.truncate()
        decoder = _Download(output, source)
        parser = MultipartParser(
            boundary,
            {
                "on_part_begin": decoder.part_begin,
                "on_header_field": decoder.header_field,
                "on_header_value": decoder.header_value_data,
                "on_header_end": decoder.header_end,
                "on_headers_finished": decoder.headers_finished,
                "on_part_data": decoder.part_data,
                "on_part_end": decoder.part_end,
                "on_end": decoder.end,
            },
        )
        size = 0
        async for chunk in response.aiter_bytes(_CHUNK_BYTES):
            size += len(chunk)
            if size > _FILE_BYTES + _WIRE_OVERHEAD_BYTES:
                raise OSError("Download exceeds the multipart transfer size limit")
            parser.write(chunk)
        parser.finalize()
    except ValueError as error:
        raise OSError("Download contains malformed multipart data") from error
    else:
        # finalize() does not reject truncation; require the closing delimiter callback.
        if not decoder.ended or decoder.phase != "complete" or decoder.mode is None:
            raise IncompleteDownload(
                "Download ended without a complete file and closing boundary"
            )
        return decoder.mode


async def download(clients: Clients, source: str, target: Path) -> None:
    _validate_remote_path(source)
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise OSError("Download target must be a regular file")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=target.parent, delete=False)
    temp = Path(temporary.name)
    try:

        async def attempt(runtime: EndpointClient) -> int:
            async with runtime.stream(
                "GET",
                "/v1/files/download",
                params={"paths": source},
                timeout=clients.options.rpc_timeout,
            ) as response:
                return await receive(response, source, temporary.file)

        async with operation_timeout(clients.options.transfer_timeout, "file transfer"):
            mode = await retry(
                clients.options,
                lambda: clients.call(attempt),
                lambda error: (
                    transient_read(error) or isinstance(error, IncompleteDownload)
                ),
            )
        temporary.flush()
        os.fchmod(temporary.fileno(), mode & 0o777)
        if not os.path.samestat(os.fstat(temporary.fileno()), temp.lstat()):
            raise OSError("Download staging file changed before publication")
        temporary.close()
        os.replace(temp, target)
    finally:
        active_error = sys.exception()
        try:
            try:
                temporary.close()
            finally:
                temp.unlink(missing_ok=True)
        except OSError:
            if active_error is None:
                raise
