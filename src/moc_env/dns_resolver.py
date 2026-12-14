"""DNS lookups for `dns-check`: the system resolver and `dig`.

Only `dns_check.py` may call these. Every name, record type and server is
validated before it reaches a subprocess argument list; nothing here sends a
zone transfer or an update.
"""

from __future__ import annotations

import math
import re
import shutil
import socket
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Any, Protocol

from .dns_names import valid_dns_name

RECORD_TYPES = frozenset({"A", "AAAA", "NS", "SOA", "CNAME"})
DIG_TIMEOUT_EXIT = 9
DIG_MISSING = ("moc-env: dns-check requires dig (macOS: built in; RHEL/Fedora: dnf install bind-utils; "
               "Debian/Ubuntu: apt install dnsutils)")


@dataclass(frozen=True)
class Lookup:
    status: str                         # "ok" | "nxdomain" | "no_data" | "timeout" | "error"
    addresses: tuple[str, ...] = ()
    detail: str | None = None


@dataclass(frozen=True)
class DigAnswer:
    rcode: str                          # NOERROR, NXDOMAIN, SERVFAIL, REFUSED, TIMEOUT or ERROR
    records: tuple[tuple[str, str, str], ...] = ()   # (owner, type, data)
    authoritative: bool = False
    server: str = "default"
    detail: str | None = None


class Resolver(Protocol):
    def addresses(self, name: str) -> Lookup: ...


class Dig(Protocol):
    def query(self, name: str, rtype: str, server: str | None, recurse: bool = True) -> DigAnswer: ...


def find_dig() -> str | None:
    return shutil.which("dig")


def valid_server(value: Any) -> str | None:
    """An IP address or a host name; anything else (including a leading `-`) is rejected."""
    if not isinstance(value, str):
        return None
    try:
        return str(ip_address(value))
    except ValueError:
        return valid_dns_name(value)


def dig_argv(dig: str, name: str, rtype: str, server: str | None, recurse: bool, timeout: float) -> list[str]:
    """The validated argument list; raises ValueError for any input that is not a plain name, type or server."""
    checked_name = valid_dns_name(name)
    if checked_name is None:
        raise ValueError(f"invalid DNS name: {name!r}")
    if rtype not in RECORD_TYPES:
        raise ValueError(f"unsupported record type: {rtype!r}")
    checked_server = None
    if server is not None:
        checked_server = valid_server(server)
        if checked_server is None:
            raise ValueError(f"invalid DNS server: {server!r}")
    argv = [dig, f"+time={max(1, math.ceil(timeout))}", "+tries=1", "+noall", "+answer", "+comments"]
    if not recurse:
        argv.append("+norecurse")
    if checked_server is not None:
        argv.append(f"@{checked_server}")
    return [*argv, checked_name, rtype]


STATUS = re.compile(r"status:\s*([A-Z]+)")
FLAGS = re.compile(r"^;;\s*flags:\s*([^;]*);", re.MULTILINE)


def parse_dig(output: str, server: str | None) -> DigAnswer:
    """Parse `+noall +answer +comments` output; the answer is always attributed to `server`."""
    label = server or "default"
    status = STATUS.search(output)
    if status is None:
        timed_out = "timed out" in output or "no servers could be reached" in output
        return DigAnswer("TIMEOUT" if timed_out else "ERROR", server=label,
                         detail=output.strip().splitlines()[-1] if output.strip() else None)
    flags = FLAGS.search(output)
    records = []
    for line in output.splitlines():
        parts = line.split(None, 4)
        if line.startswith(";") or len(parts) < 5 or parts[2].upper() != "IN":
            continue
        records.append((parts[0].rstrip(".").lower(), parts[3].upper(), parts[4].strip().rstrip(".")))
    return DigAnswer(status.group(1), tuple(records), bool(flags and "aa" in flags.group(1).split()), label)


class DigResolver:
    def __init__(self, dig: str, timeout: float = 3.0,
                 run: Callable[..., Any] = subprocess.run) -> None:
        self.dig, self.timeout, self._run = dig, timeout, run

    def query(self, name: str, rtype: str, server: str | None, recurse: bool = True) -> DigAnswer:
        label = server or "default"
        try:
            argv = dig_argv(self.dig, name, rtype, server, recurse, self.timeout)
        except ValueError as exc:
            # A live answer can name a server or zone this module cannot pass to
            # dig; report it as evidence instead of aborting the whole run.
            return DigAnswer("ERROR", server=label, detail=f"not queried: {exc}")
        try:
            completed = self._run(argv, capture_output=True, text=True, timeout=self.timeout + 2, check=False)
        except subprocess.TimeoutExpired:
            return DigAnswer("TIMEOUT", server=label, detail="dig did not finish")
        except OSError as exc:
            return DigAnswer("ERROR", server=label, detail=str(exc))
        output = completed.stdout + completed.stderr
        if completed.returncode == DIG_TIMEOUT_EXIT:
            return DigAnswer("TIMEOUT", server=label, detail="no servers could be reached")
        return parse_dig(output, server)

    def version(self) -> str | None:
        try:
            completed = self._run([self.dig, "-v"], capture_output=True, text=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        text = (completed.stdout + completed.stderr).strip()
        return text.splitlines()[0] if text else None


NO_DATA = getattr(socket, "EAI_NODATA", None)


class SystemResolver:
    """`getaddrinfo`: what `oc` and browsers see, including VPN split DNS."""

    def __init__(self, timeout: float = 3.0,
                 getaddrinfo: Callable[..., Any] = socket.getaddrinfo) -> None:
        self.timeout, self._getaddrinfo = timeout, getaddrinfo

    def addresses(self, name: str) -> Lookup:
        checked = valid_dns_name(name)
        if checked is None:
            return Lookup("error", (), f"invalid DNS name: {name!r}")
        box: dict[str, Any] = {}

        def work() -> None:
            try:
                box["infos"] = self._getaddrinfo(checked, None, type=socket.SOCK_STREAM)
            except socket.gaierror as exc:
                box["gaierror"] = exc
            except OSError as exc:
                box["oserror"] = exc

        # getaddrinfo has no timeout and cannot be cancelled; a daemon thread lets a hung lookup be abandoned.
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(self.timeout)
        if thread.is_alive():
            return Lookup("timeout", (), f"no answer within {self.timeout:g}s")
        if "gaierror" in box:
            return self._failure(box["gaierror"])
        if "oserror" in box:
            return Lookup("error", (), str(box["oserror"]))
        found = set()
        for info in box["infos"]:
            address = str(info[4][0]).partition("%")[0]
            try:
                found.add(str(ip_address(address)))
            except ValueError:
                continue
        return Lookup("ok", tuple(sorted(found))) if found else Lookup("no_data")

    @staticmethod
    def _failure(exc: socket.gaierror) -> Lookup:
        code = exc.args[0] if exc.args else None
        detail = exc.args[1] if len(exc.args) > 1 else str(exc)
        if code == socket.EAI_NONAME:
            return Lookup("nxdomain", (), detail)
        if NO_DATA is not None and code == NO_DATA:
            return Lookup("no_data", (), detail)
        if code == socket.EAI_AGAIN:
            return Lookup("timeout", (), detail)
        return Lookup("error", (), detail)
