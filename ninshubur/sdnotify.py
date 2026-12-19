# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The part of systemd's notify protocol the daemon uses: one datagram to the socket systemd names in ``NOTIFY_SOCKET``
(``WATCHDOG=1`` after a tick that was not a lost cycle; ``WATCHDOG_USEC=`` to fit the wait to the tick). Outside systemd,
or on a system without Unix sockets, nothing is sent and nothing fails. Standard library only: no ``libsystemd``."""
from __future__ import annotations

import os
import socket


def notify(message: str) -> bool:
    """Send ``message`` to systemd. True if it went out; False outside systemd or when the socket is not there."""
    addr = os.environ.get("NOTIFY_SOCKET", "")
    family = getattr(socket, "AF_UNIX", None)
    if not addr or family is None or addr[0] not in "/@":
        return False
    if addr[0] == "@":  # an abstract socket (Linux): the name starts with a NUL byte
        addr = "\0" + addr[1:]
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(message.encode("ascii"))
        return True
    except OSError:
        return False
