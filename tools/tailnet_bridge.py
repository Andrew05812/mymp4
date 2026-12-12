"""tailnet_bridge.py — minimal stdlib TCP relay for the VPS-fallback leg.

Binds 0.0.0.0:8090 and source-filters: only tailnet peers
(100.64.0.0/10, fd7a::/48) and loopback may connect. Relays to
127.0.0.1:8080 (the local FastAPI). The Wi-Fi LAN is unreachable to
this port from other LAN clients (verified 2026-12-12: 10.192.25.20:8091
unreachable from a LAN client), and no public interface exposes it
directly — the VPS reaches it via the tailnet.

Purpose: second independent public entry for the Mini App
(VPS 84.54.56.81 nginx -> this bridge -> app), used when the Tailscale
Funnel edge range (185.40.234.0/24) is interfered on the client path.
Run under: mymp4-tailnet-bridge.service (P1, low priority).

NOTE: binding to the tailnet IP only (100.116.158.118) was empirically
NOT delivered on this node (timeouts local+remote, 2026-12-12);
0.0.0.0 bind works. Keep 0.0.0.0 + source filter.
"""
import ipaddress
import socket
import socketserver
import threading
import logging

LOG = logging.getLogger("tailnet-bridge")
LISTEN_IP = "0.0.0.0"
LISTEN_PORT = 8090
BACKEND = ("127.0.0.1", 8080)
BUF = 65536
# Defense in depth: accept connections only from tailnet ranges + loopback.
ALLOWED_NETS = [ipaddress.ip_network(n) for n in
                ("100.64.0.0/10", "127.0.0.0/8", "fd7a:115c:a1e0::/48")]


def is_allowed(src):
    try:
        addr = ipaddress.ip_address(src)
    except ValueError:
        return False
    return any(addr in net for net in ALLOWED_NETS)


class RelayHandler(socketserver.StreamRequestHandler):
    def handle(self):
        src = self.client_address[0]
        if not is_allowed(src):
            LOG.warning("rejected non-tailnet connection from %s", src)
            self.close_connection = True
            return
        try:
            with socket.create_connection(BACKEND, timeout=10) as dst:
                self.request.settimeout(300)
                dst.settimeout(300)
                for a, b in ((self.request, dst), (dst, self.request)):
                    def pump(src=a, sink=b):
                        try:
                            while True:
                                data = src.recv(BUF)
                                if not data:
                                    break
                                sink.sendall(data)
                        except OSError:
                            pass
                        finally:
                            try:
                                sink.shutdown(socket.SHUT_WR)
                            except OSError:
                                pass
                    t = threading.Thread(target=pump, daemon=True)
                    t.start()
                    t.join()
        except OSError as e:
            LOG.warning("relay: %s", e)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    srv = Server((LISTEN_IP, LISTEN_PORT), RelayHandler)
    LOG.info("tailnet bridge listening on %s:%s -> %s:%s (tailnet-only clients)",
             LISTEN_IP, LISTEN_PORT, *BACKEND)
    srv.serve_forever()


if __name__ == "__main__":
    main()
