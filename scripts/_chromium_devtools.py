"""Minimal localhost-only Chrome DevTools Protocol transport."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
from typing import Any
from urllib.parse import urlsplit


DEVTOOLS_TIMEOUT_SECONDS = 60


def _read_exact(connection: socket.socket, length: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < length:
        chunk = connection.recv(length - len(chunks))
        if not chunk:
            raise RuntimeError("Chromium closed the DevTools connection unexpectedly.")
        chunks.extend(chunk)
    return bytes(chunks)


def _read_http_headers(connection: socket.socket) -> bytes:
    response = bytearray()
    while b"\r\n\r\n" not in response:
        chunk = connection.recv(4096)
        if not chunk:
            raise RuntimeError("Chromium closed the DevTools handshake unexpectedly.")
        response.extend(chunk)
    return bytes(response)


def _send_text_frame(connection: socket.socket, payload: bytes) -> None:
    mask = os.urandom(4)
    length = len(payload)
    if length < 126:
        header = bytes((0x81, 0x80 | length))
    elif length < 65536:
        header = bytes((0x81, 0x80 | 126)) + length.to_bytes(2, "big")
    else:
        header = bytes((0x81, 0x80 | 127)) + length.to_bytes(8, "big")
    masked_payload = bytes(
        value ^ mask[index % len(mask)] for index, value in enumerate(payload)
    )
    connection.sendall(header + mask + masked_payload)


def _read_frame(connection: socket.socket) -> tuple[int, bytes]:
    first, second = _read_exact(connection, 2)
    opcode = first & 0x0F
    length = second & 0x7F
    if length == 126:
        length = int.from_bytes(_read_exact(connection, 2), "big")
    elif length == 127:
        length = int.from_bytes(_read_exact(connection, 8), "big")
    mask = _read_exact(connection, 4) if second & 0x80 else None
    payload = _read_exact(connection, length)
    if mask is not None:
        payload = bytes(
            value ^ mask[index % len(mask)] for index, value in enumerate(payload)
        )
    return opcode, payload


def send_command(
    websocket_url: str,
    method: str,
    parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send one command to a localhost DevTools target and return its reply."""
    target = urlsplit(websocket_url)
    if target.scheme != "ws" or target.hostname not in {"127.0.0.1", "localhost"}:
        raise ValueError("Only localhost ws:// DevTools endpoints are allowed.")

    key = base64.b64encode(os.urandom(16)).decode("ascii")
    expected_accept = base64.b64encode(
        hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
        ).digest()
    ).decode("ascii")
    port = target.port or 80
    path = target.path or "/"

    with socket.create_connection(
        (target.hostname, port), timeout=DEVTOOLS_TIMEOUT_SECONDS
    ) as connection:
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {target.hostname}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        connection.sendall(request.encode("ascii"))
        response = _read_http_headers(connection).decode("latin-1")
        if not response.startswith("HTTP/1.1 101 "):
            raise RuntimeError(
                f"Chromium rejected the DevTools WebSocket handshake: {response}"
            )
        accept_header = f"Sec-WebSocket-Accept: {expected_accept}".lower()
        if accept_header not in response.lower():
            raise RuntimeError("Chromium returned an invalid WebSocket accept value.")

        command = json.dumps(
            {"id": 1, "method": method, "params": parameters or {}}
        ).encode()
        _send_text_frame(connection, command)
        while True:
            opcode, payload = _read_frame(connection)
            if opcode == 0x8:
                raise RuntimeError("Chromium closed DevTools before replying.")
            if opcode != 0x1:
                continue
            message = json.loads(payload)
            if message.get("id") == 1:
                return message
