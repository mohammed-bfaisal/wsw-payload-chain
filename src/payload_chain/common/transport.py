"""Socket plumbing: framed TCP connections (server side and auto-reconnecting client side) and a framed UDP port.

Every socket has a timeout; every thread is a daemon with a stop event; nothing blocks forever.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable

from . import logs
from .framing import Frame, FrameError, StreamDecoder, decode, encode

log = logs.get("transport")
OnFrame = Callable[[Frame], None]


class FramedConn:
    """One TCP connection: thread-safe ``send``; a reader thread calls ``on_frame`` for every good frame."""

    def __init__(self, sock: socket.socket, on_frame: OnFrame, name: str,
                 on_close: Callable[[FramedConn], None] | None = None) -> None:
        self.sock, self.on_frame, self.name, self.on_close = sock, on_frame, name, on_close
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.settimeout(0.2)
        self.dec = StreamDecoder()
        self._lock = threading.Lock()
        self.closed = threading.Event()
        self.rx = self.tx = 0
        self._t = threading.Thread(target=self._read, name=f"rx-{name}", daemon=True)
        self._t.start()

    def send(self, f: Frame) -> bool:
        if self.closed.is_set():
            return False
        raw = encode(f)
        try:
            with self._lock:
                self.sock.settimeout(5.0)
                self.sock.sendall(raw)
                self.sock.settimeout(0.2)
            self.tx += 1
            return True
        except OSError as e:
            log.info("%s: send failed (%s)", self.name, e)
            self.close()
            return False

    def _read(self) -> None:
        while not self.closed.is_set():
            try:
                data = self.sock.recv(65536)
            except TimeoutError:
                continue
            except OSError:
                break
            if not data:
                break
            for f in self.dec.feed(data):
                self.rx += 1
                try:
                    self.on_frame(f)
                except Exception:  # noqa: BLE001 - a handler bug must not kill the link; it is logged
                    log.exception("%s: frame handler failed", self.name)
        self.close()

    def close(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        try:
            self.sock.close()
        except OSError:
            pass
        if self.on_close is not None:
            self.on_close(self)


class TcpServer:
    """Accepts connections; the newest one is ``conn`` (a reconnecting peer replaces its stale session)."""

    def __init__(self, host: str, port: int, on_frame: OnFrame, name: str) -> None:
        self.name, self.on_frame = name, on_frame
        self.lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.lsock.bind((host, port))
        self.lsock.listen(4)
        self.lsock.settimeout(0.2)
        self.port = self.lsock.getsockname()[1]
        self.conn: FramedConn | None = None
        self.connects = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._accept, name=f"accept-{name}", daemon=True)
        self._t.start()

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                s, addr = self.lsock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            old = self.conn
            self.conn = FramedConn(s, self.on_frame, f"{self.name}<-{addr[0]}:{addr[1]}")
            self.connects += 1
            if old is not None:
                old.close()
            log.info("%s: peer connected from %s:%d", self.name, *addr)

    def send(self, f: Frame) -> bool:
        c = self.conn
        return c.send(f) if c is not None and not c.closed.is_set() else False

    @property
    def connected(self) -> bool:
        return self.conn is not None and not self.conn.closed.is_set()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.lsock.close()
        except OSError:
            pass
        if self.conn is not None:
            self.conn.close()
        self._t.join(1.0)


class TcpClient:
    """Keeps one connection to ``host:port`` alive, reconnecting with backoff 0.25 .. 4 s."""

    def __init__(self, host: str, port: int, on_frame: OnFrame, name: str,
                 on_connect: Callable[[], None] | None = None) -> None:
        self.host, self.port, self.on_frame, self.name, self.on_connect = host, port, on_frame, name, on_connect
        self.conn: FramedConn | None = None
        self.connects = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, name=f"client-{name}", daemon=True)
        self._t.start()

    def _loop(self) -> None:
        backoff = 0.25
        while not self._stop.is_set():
            if self.conn is not None and not self.conn.closed.is_set():
                self._stop.wait(0.1)
                continue
            try:
                s = socket.create_connection((self.host, self.port), timeout=2.0)
            except OSError:
                self._stop.wait(backoff)
                backoff = min(4.0, backoff * 2)
                continue
            backoff = 0.25
            self.conn = FramedConn(s, self.on_frame, f"{self.name}->{self.host}:{self.port}")
            self.connects += 1
            log.info("%s: connected to %s:%d", self.name, self.host, self.port)
            if self.on_connect is not None:
                try:
                    self.on_connect()
                except Exception:  # noqa: BLE001
                    log.exception("%s: on_connect failed", self.name)

    def send(self, f: Frame) -> bool:
        c = self.conn
        return c.send(f) if c is not None and not c.closed.is_set() else False

    @property
    def connected(self) -> bool:
        return self.conn is not None and not self.conn.closed.is_set()

    def wait_connected(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.connected:
                return True
            time.sleep(0.02)
        return False

    def drop(self) -> None:
        """Simulate a WiFi drop: close the current session (the loop reconnects)."""
        if self.conn is not None:
            self.conn.close()

    def stop(self) -> None:
        self._stop.set()
        if self.conn is not None:
            self.conn.close()
        self._t.join(1.0)


class UdpPort:
    """One frame per datagram. ``send_to(frame, addr)``; received frames go to ``on_frame(frame, addr)``."""

    def __init__(self, host: str, port: int, on_frame: Callable[[Frame, tuple[str, int]], None], name: str) -> None:
        self.name, self.on_frame = name, on_frame
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, port))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.errors = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._read, name=f"udp-{name}", daemon=True)
        self._t.start()

    def _read(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(65536)
            except TimeoutError:
                continue
            except ConnectionResetError:          # Windows: ICMP port unreachable from an earlier send
                continue
            except OSError:
                break
            try:
                f = decode(data)
            except FrameError:
                self.errors += 1
                continue
            try:
                self.on_frame(f, addr)
            except Exception:  # noqa: BLE001
                log.exception("%s: frame handler failed", self.name)

    def send_to(self, f: Frame, addr: tuple[str, int]) -> bool:
        try:
            self.sock.sendto(encode(f), addr)
            return True
        except OSError:
            return False

    def stop(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._t.join(1.0)
