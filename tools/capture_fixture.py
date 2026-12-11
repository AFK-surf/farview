"""Exercise the opt-in capture host with a synthetic local page."""
import http.server
import json
import os
import pathlib
import secrets
import socket
import subprocess
import sys
import tempfile
import threading


def integer(value):
    value <<= 1
    output = bytearray()
    while value >= 128:
        output.append((value & 127) | 128)
        value >>= 7
    output.append(value)
    return bytes(output)


def action(verb, token):
    body = integer(18)
    for value in (verb, token, ""):
        encoded = value.encode()
        body += integer(len(encoded)) + encoded
    return len(body).to_bytes(4, "big") + body


class Fixture(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            self.server.navigation_started.set()
            if not self.server.viewer_probe_done.wait(timeout=15):
                self.send_error(504)
                return
        body = b"<title>Capture fixture</title><h1 style='font-family:Arial,sans-serif'>Capture fixture</h1><script>localStorage.setItem('fixture', 'storage')</script>"
        self.send_response(200)
        self.send_header("Set-Cookie", "fixture=synthetic; HttpOnly; SameSite=Lax; Path=/")
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def capture(binary, url, profile, verb, site, app=None, screenshot=None):
    site.navigation_started.clear()
    site.viewer_probe_done.clear()
    token = secrets.token_hex(32)
    with socket.create_server(("127.0.0.1", 0)) as results:
        results.settimeout(15)
        with subprocess.Popen(
            [binary, "--capture-tab", "0", str(results.getsockname()[1]), str(profile), url],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as host:
            try:
                host.stdin.write(token + "\n")
                host.stdin.close()
                status = json.loads(host.stdout.readline())
                assert status["agent"] <= 0 and status["frame"] <= 0, status
                port = status["port"]
                channel, _ = results.accept()
                with channel:
                    channel.settimeout(15)
                    assert site.navigation_started.wait(timeout=15), "host never requested the page"
                    # The page cannot respond until the host handles this socket.
                    with socket.create_connection(("127.0.0.1", port), timeout=5) as wrong:
                        wrong.sendall(b"X" * 64)
                        assert wrong.recv(1) == b""
                    site.viewer_probe_done.set()
                    if app:
                        script = profile.parent / "capture-ux.txt"
                        commands = f"shot {screenshot}\n"
                        if verb == "save":
                            commands += "click_xy 882 -24 save\n"
                        script.write_text(commands)
                        env = dict(os.environ, FV_APP_PORT=str(port), FV_APP_UX=str(script),
                                   FV_APP_SHOT=str(screenshot), FV_APP_W="960", FV_APP_H="640",
                                   FV_PROFILE_DIR=str(profile), FV_STATE_DIR=str(profile))
                        window = subprocess.Popen([app, "--capture-window"], env=env, stdin=subprocess.PIPE, text=True)
                        try:
                            window.stdin.write(token + "\n")
                            window.stdin.close()
                            with channel.makefile("rb") as result:
                                raw = result.read().decode()
                            assert window.wait(timeout=15) == 0
                        finally:
                            if window.poll() is None:
                                window.terminate()
                                window.wait(timeout=15)
                    else:
                        with socket.create_connection(("127.0.0.1", port), timeout=15) as viewer:
                            viewer.sendall(token.encode())
                            assert viewer.recv(1) == b"1"
                            viewer.sendall(action("capture_" + verb, token))
                            with channel.makefile("rb") as result:
                                raw = result.read().decode()
                    assert host.wait(timeout=15) == 0
                if app and verb == "cancel":
                    assert raw == "", "closing the capture window must not return state"
                    return None
                proof, kind, payload = raw.split("\n", 2)
                assert proof == token and kind == verb
                return json.loads(payload) if payload else None
            finally:
                site.viewer_probe_done.set()
                if host.poll() is None:
                    host.terminate()
                    host.wait(timeout=15)


def main():
    binary = str(pathlib.Path(sys.argv[1]).resolve())
    app = str(pathlib.Path(sys.argv[2]).resolve()) if len(sys.argv) > 2 else None
    screenshot = pathlib.Path(sys.argv[3]).resolve() if app else None
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as site:
        site.navigation_started = threading.Event()
        site.viewer_probe_done = threading.Event()
        worker = threading.Thread(target=site.serve_forever)
        worker.start()
        try:
            url = f"http://127.0.0.1:{site.server_port}/"
            print(f"Fixture URL {url}", flush=True)
            with tempfile.TemporaryDirectory(prefix="farview-capture-fixture-") as root:
                saved = capture(binary, url, pathlib.Path(root) / "save", "save", site, app, screenshot)
                assert any(cookie["value"] == "synthetic" and cookie["httpOnly"] for cookie in saved["cookies"]), saved
                assert saved["origins"] == [{"origin": url.rstrip("/"), "localStorage": [{"name": "fixture", "value": "storage"}]}], saved
                assert capture(binary, url, pathlib.Path(root) / "cancel", "cancel", site, app, screenshot) is None
                print("Native isolated capture authenticated both channels, exported state once, and cancelled without state")
        finally:
            site.shutdown()
            worker.join()


if __name__ == "__main__":
    main()
