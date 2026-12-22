#!/usr/bin/env python3
"""One-process supervisor for the RPC, private local cover server, and Quick Tunnel."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request

HERE = Path(__file__).resolve().parent
HOME = Path.home()
ART_DIR = Path(os.environ.get("MPD_DISCORD_RPC_ART_DIR", str(HOME / ".cache/mpd-discord-rpc-art"))).expanduser()
RPC_BIN = Path(os.environ.get("MPD_DISCORD_RPC_BIN", str(HOME / ".local/bin/mpd-discord-rpc"))).expanduser()
# Holds the public address of the working tunnel; the RPC reads it for each cover.
URL_FILE = ART_DIR / "tunnel-url"
SERVER_PORT = int(os.environ.get("MPD_DISCORD_RPC_ART_SERVER_PORT", "8765"))
# api.trycloudflare.com is Cloudflare's own address; it shows up in error messages.
TUNNEL_PATTERN = re.compile(r"https://(?!api\.)[a-zA-Z0-9-]+\.trycloudflare\.com")
# cloudflared keeps retrying forever after Cloudflare drops a quick tunnel
# (e.g. after suspend), so watch for it instead of waiting for an exit.
TUNNEL_GONE_PATTERN = re.compile(r"Tunnel not found|Unauthorized", re.IGNORECASE)
HEALTH_INTERVAL = 30      # seconds between public reachability checks
HEALTH_FAILURES = 3       # consecutive failures before the tunnel is replaced
READY_TIMEOUT = 90        # max wait for a new tunnel to work before it is replaced
STOP = threading.Event()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s mpd-discord-art-supervisor: %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("mpd-discord-art-supervisor")


def request_stop(signum, _frame):
    log.info("Received signal %s; shutting down child processes", signum)
    STOP.set()


for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(sig, request_stop)


def stop_process(proc: subprocess.Popen | None, name: str, timeout: float = 5.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    log.info("Stopping %s", name)
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        log.warning("%s did not stop in %.1fs; killing it", name, timeout)
        proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass


def start_streamed(label: str, command: list[str], env: dict[str, str], notifications=None):
    log.info("Starting %s: %s", label, " ".join(command))
    proc = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
        env=env,
    )

    def pump():
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.rstrip("\r\n")
                log.info("[%s] %s", label, line)
                if notifications is not None:
                    notifications.put((proc.pid, line))
        except (OSError, ValueError) as exc:
            log.debug("Output reader for %s ended: %s", label, exc)

    threading.Thread(target=pump, name=f"log-{label}", daemon=True).start()
    return proc


class TunnelHealth(threading.Thread):
    """Check the public tunnel URL in the background.

    Discord fetches each cover URL once and remembers a failure, so covers must
    only be published while the tunnel actually answers from the internet.
    """

    def __init__(self, public_url: str):
        super().__init__(name="tunnel-health", daemon=True)
        self.url = f"{public_url}/healthz"
        self.ready = threading.Event()
        self.dead = threading.Event()
        self.done = threading.Event()

    def check(self) -> bool:
        try:
            with urllib.request.urlopen(self.url, timeout=10) as response:
                return response.status == 200
        except Exception:
            return False

    def run(self) -> None:
        # New quick-tunnel hostnames can take a few seconds to become routable.
        deadline = time.monotonic() + READY_TIMEOUT
        while not (STOP.is_set() or self.done.is_set()):
            if time.monotonic() >= deadline:
                self.dead.set()
                return
            if self.check():
                log.info("Quick Tunnel reachable from the internet")
                self.ready.set()
                break
            if self.done.wait(3):
                return
        failures = 0
        while not (STOP.is_set() or self.done.wait(HEALTH_INTERVAL)):
            if self.check():
                failures = 0
                continue
            failures += 1
            log.warning("Quick Tunnel health check failed (%s/%s)", failures, HEALTH_FAILURES)
            if failures >= HEALTH_FAILURES:
                self.dead.set()
                return


def wait_for_tunnel(cloudflared: str, base_env: dict[str, str]):
    """Start a Quick Tunnel and return it once its public URL appears in logs."""
    delay = 3
    while not STOP.is_set():
        notices: queue.Queue = queue.Queue()
        tunnel = start_streamed(
            "cloudflared",
            [cloudflared, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{SERVER_PORT}"],
            base_env,
            notices,
        )
        deadline = time.monotonic() + 90
        public_url = None
        while not STOP.is_set() and tunnel.poll() is None and time.monotonic() < deadline:
            try:
                pid, line = notices.get(timeout=0.5)
            except queue.Empty:
                continue
            if pid == tunnel.pid:
                match = TUNNEL_PATTERN.search(line)
                if match:
                    public_url = match.group(0)
                    break
        if public_url and tunnel.poll() is None:
            log.info("Quick Tunnel ready: %s", public_url)
            return tunnel, public_url, notices

        if not STOP.is_set():
            if tunnel.poll() is None:
                log.warning("Timed out waiting for Cloudflare Quick Tunnel URL")
            else:
                log.warning("cloudflared exited before publishing a URL (code %s)", tunnel.returncode)
        stop_process(tunnel, "cloudflared")
        if STOP.wait(delay):
            break
        delay = min(delay * 2, 30)
    return None, None, None


def keep_rpc_running(env: dict[str, str]) -> None:
    """Run the RPC whether or not there is a tunnel, restarting it if it exits."""
    while not STOP.is_set():
        rpc = start_streamed("mpd-discord-rpc", [str(RPC_BIN)], env)
        while rpc.poll() is None and not STOP.wait(1):
            pass
        if not STOP.is_set():
            log.warning("mpd-discord-rpc exited (code %s); retrying in 2 seconds", rpc.returncode)
            STOP.wait(2)
        stop_process(rpc, "mpd-discord-rpc")


def main() -> int:
    cloudflared = shutil.which("cloudflared")
    if not cloudflared:
        log.error("cloudflared was not found in PATH. Install it and restart this service.")
        return 127
    if not RPC_BIN.is_file() or not os.access(RPC_BIN, os.X_OK):
        log.error("Patched RPC binary is missing or not executable: %s", RPC_BIN)
        return 127

    ART_DIR.mkdir(parents=True, exist_ok=True)
    base_env = os.environ.copy()
    base_env["MPD_DISCORD_RPC_ART_DIR"] = str(ART_DIR)
    base_env["MPD_DISCORD_RPC_ART_SERVER_PORT"] = str(SERVER_PORT)
    base_env["PYTHONUNBUFFERED"] = "1"

    server = start_streamed(
        "art-server",
        [sys.executable, str(HERE / "art-server.py")],
        base_env,
    )
    time.sleep(0.6)
    if server.poll() is not None:
        log.error("Artwork HTTP server exited immediately; is port %s already in use?", SERVER_PORT)
        return 1

    URL_FILE.unlink(missing_ok=True)
    rpc_thread = threading.Thread(target=keep_rpc_running, args=(base_env,), name="rpc")
    rpc_thread.start()

    try:
        while not STOP.is_set():
            tunnel, public_url, notices = wait_for_tunnel(cloudflared, base_env)
            if STOP.is_set():
                break
            if tunnel is None or public_url is None:
                continue

            health = TunnelHealth(public_url)
            health.start()
            published = False
            while not STOP.is_set():
                gone = False
                while True:
                    try:
                        _pid, line = notices.get_nowait()
                    except queue.Empty:
                        break
                    if TUNNEL_GONE_PATTERN.search(line):
                        gone = True
                if gone:
                    log.warning("Cloudflare dropped the Quick Tunnel; starting a new one")
                    break
                if health.dead.is_set():
                    log.warning("Quick Tunnel is not answering; starting a new one")
                    break
                if server.poll() is not None:
                    log.error("Artwork HTTP server exited (code %s)", server.returncode)
                    stop_process(tunnel, "cloudflared")
                    return 1
                if tunnel.poll() is not None:
                    log.warning("Cloudflare tunnel ended (code %s); starting a new one", tunnel.returncode)
                    break
                # Don't hand Discord a URL it can't fetch yet.
                if not published and health.ready.is_set():
                    URL_FILE.write_text(public_url)
                    published = True
                STOP.wait(0.5)

            health.done.set()
            URL_FILE.unlink(missing_ok=True)
            stop_process(tunnel, "cloudflared")
            if not STOP.is_set():
                STOP.wait(2)

    finally:
        STOP.set()
        rpc_thread.join()
        URL_FILE.unlink(missing_ok=True)
        stop_process(server, "art-server")
    log.info("Supervisor stopped cleanly")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        STOP.set()
        raise SystemExit(0)
