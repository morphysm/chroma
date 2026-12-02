"""A16 — offline operation: no network code, no network calls."""

from __future__ import annotations

import ast
import socket
from pathlib import Path

import pytest

from chroma.controller import Controller
from chroma.session import OwnerSession

SRC = Path(__file__).resolve().parents[1] / "src" / "chroma"
FORBIDDEN_MODULES = {"urllib", "http", "requests", "ssl", "ftplib", "smtplib", "xmlrpc",
                     "asyncio", "aiohttp", "httpx", "telnetlib", "poplib", "imaplib"}


def test_no_network_imports():
    offenders = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for n in names:
                if n.split(".")[0] in FORBIDDEN_MODULES:
                    offenders.append(f"{path.name}: {n}")
    assert not offenders


def test_socket_use_is_local_socketpair_only():
    import re

    for path in SRC.rglob("*.py"):
        text = path.read_text()
        for bad in ("AF_INET", "create_connection", "getaddrinfo", "gethostbyname", "SOCK_DGRAM"):
            assert bad not in text, f"{path.name} uses {bad}"
        assert not re.search(r"sock\w*\.connect\(", text), f"{path.name} connects a socket"
        # socket objects are only socketpairs or wrap an inherited socketpair fd
        for m in re.finditer(r"socket\.socket\(([^)]*)\)", text):
            assert m.group(1).startswith("fileno="), f"{path.name}: {m.group(0)}"


def test_runtime_lifecycle_makes_no_network_calls(monkeypatch, mock, journal_dir):
    calls = []

    def deny(*a, **k):
        calls.append(a)
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    c = Controller(OwnerSession(mock, journal_dir, supervised=True), transition_seconds=0)
    c.start()
    c.select_preset("amber")
    c.set_strength(0.7)
    c.reset()
    c.shutdown()
    assert calls == []
