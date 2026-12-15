"""In-process paramiko SSH server + echo backend for tunnel integration tests (fake credentials only)."""

from __future__ import annotations

import socket
import threading

import paramiko


class _Iface(paramiko.ServerInterface):
    def __init__(self, owner: "FakeSSHServer"):
        self.owner = owner
        self.dest: dict[int, tuple[str, int]] = {}

    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
        self.owner.auth_attempts += 1
        if username == self.owner.user and password == self.owner.password:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "direct-tcpip" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_direct_tcpip_request(self, chanid, origin, destination):
        if destination[1] in self.owner.refuse_ports:
            return paramiko.OPEN_FAILED_CONNECT_FAILED
        self.dest[chanid] = (self.owner.backend_host, self.owner.backend_port)
        return paramiko.OPEN_SUCCEEDED


class FakeSSHServer:
    def __init__(self, user="tester", password="not-a-real-pw-123", backend_port=0, backend_host="127.0.0.1"):
        self.user, self.password = user, password
        self.backend_port, self.backend_host = backend_port, backend_host
        self.host_key = paramiko.ECDSAKey.generate(bits=256)
        self.auth_attempts = 0
        self.refuse_ports: set[int] = set()
        self.transports: list[paramiko.Transport] = []
        self._stop = threading.Event()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.sock.settimeout(0.2)
        self.accepting = True
        threading.Thread(target=self._accept, daemon=True).start()

    def known_hosts_line(self, label: str | None = None) -> str:
        label = label or (f"[127.0.0.1]:{self.port}")
        return f"{label} {self.host_key.get_name()} {self.host_key.get_base64()}\n"

    def _accept(self):
        while not self._stop.is_set():
            try:
                c, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            if not self.accepting:
                c.close()
                continue
            t = paramiko.Transport(c)
            t.add_server_key(self.host_key)
            iface = _Iface(self)
            self.transports.append(t)
            try:
                t.start_server(server=iface)
            except Exception:
                continue
            threading.Thread(target=self._channels, args=(t, iface), daemon=True).start()

    def _channels(self, t, iface):
        while t.is_active():
            chan = t.accept(0.5)
            if chan is None:
                continue
            dest = iface.dest.get(chan.get_id())
            threading.Thread(target=self._pump, args=(chan, dest), daemon=True).start()

    @staticmethod
    def _pump(chan, dest):
        try:
            s = socket.create_connection(dest, timeout=5)
        except Exception:
            chan.close()
            return

        def a():
            try:
                while (d := chan.recv(8192)):
                    s.sendall(d)
            except Exception:
                pass
            finally:
                s.close()

        threading.Thread(target=a, daemon=True).start()
        try:
            while (d := s.recv(8192)):
                chan.sendall(d)
        except Exception:
            pass
        finally:
            chan.close()

    def kill_connections(self):
        for t in self.transports:
            try:
                t.close()
            except Exception:
                pass
        self.transports.clear()

    def close(self):
        self._stop.set()
        self.kill_connections()
        self.sock.close()


class EchoServer:
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(c,), daemon=True).start()

    @staticmethod
    def _echo(c):
        try:
            while (d := c.recv(4096)):
                c.sendall(d)
        except OSError:
            pass
        finally:
            c.close()

    def close(self):
        self.sock.close()


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p
