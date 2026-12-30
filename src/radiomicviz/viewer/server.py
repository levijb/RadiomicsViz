"""Run the viewer with Werkzeug's threaded server until interrupted."""

from __future__ import annotations

import logging
import secrets
import signal
import socket
import sys
import threading
import webbrowser
from contextlib import contextmanager, suppress
from pathlib import Path

from werkzeug.serving import WSGIRequestHandler, make_server

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
CLOSE_WAIT_SECONDS = 30


class ViewerStartError(Exception):
    """The viewer cannot start; the message names the next step."""


class RequestHandler(WSGIRequestHandler):
    def finish(self) -> None:
        """Let the browser close the connection, which it does as soon as it has the whole answer.

        Antivirus software can inspect web traffic even inside one computer. It may lose the end of a large answer
        when the server closes first, and the browser then waits in vain until the connection is reset.
        """
        super().finish()
        with suppress(OSError):
            self.connection.settimeout(CLOSE_WAIT_SECONDS)
            while self.connection.recv(65536):
                pass


@contextmanager
def stop_on_signals():
    """End as after Ctrl+C when the terminal is closed or the program is asked to stop, so that it can clean up."""
    changed = []
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
            number = getattr(signal, name, None)
            # nohup has the program ignore a closed terminal. That stays.
            if number is not None and signal.getsignal(number) == signal.SIG_DFL:
                signal.signal(number, signal.default_int_handler)
                changed.append(number)
    try:
        yield
    finally:
        # A program that calls serve() goes on with something else.
        for number in changed:
            signal.signal(number, signal.SIG_DFL)


def create_server(host: str, port: int, app):
    return make_server(host, port, app, threaded=True, request_handler=RequestHandler)


def run_server(
    manifest_path: str | Path | None,
    *,
    image: Path | None = None,
    masks: tuple[Path, ...] = (),
    labels: tuple[Path, ...] = (),
    maps: tuple[Path, ...] = (),
    dataset: Path | None = None,
    results: Path | None = None,
    source_roots: dict[str, Path] | None = None,
    host: str = "127.0.0.1",
    port: int = 0,
    open_browser: bool = True,
    variant: str = "b32",
    cache_mb: int = 512,
    verify_integrity: bool = False,
    blind: bool = False,
    allow_remote: bool = False,
    simple: bool = False,
    out=None,
) -> None:
    out = out or sys.stdout
    if host not in LOOPBACK and not allow_remote:
        raise ViewerStartError(
            f"refusing to bind to {host}: use the default 127.0.0.1 with SSH port forwarding, "
            "or add --allow-remote"
        )
    if host not in LOOPBACK and all(source is None for source in (manifest_path, image, dataset, results)):
        raise ViewerStartError("The desktop file picker requires a loopback host. Choose an explicit viewer source for remote access.")
    from radiomicviz.viewer._dropped import delete_abandoned
    from radiomicviz.viewer._volumes import VolumeError
    from radiomicviz.viewer.app import build_app

    delete_abandoned()
    token = secrets.token_urlsafe(32)
    try:
        app = build_app(
            manifest_path,
            image=image, masks=masks, labels=labels, maps=maps, dataset=dataset, results=results,
            source_roots=source_roots,
            variant=variant,
            cache_mb=cache_mb,
            verify_integrity=verify_integrity,
            blind=blind,
            access_token=token,
            # An explicit remote bind may be reached through a hostname or any address on the
            # selected interface. The unguessable token still gates every request.
            allowed_hosts=("*",) if host not in LOOPBACK and allow_remote else (host,),
            # An image opens in the Multi viewer unless the plain page is asked for.
            full=not simple,
            # A file dialog opens on this computer, which a user at another one does not see.
            dialogs=host in LOOPBACK,
        )
    except VolumeError as error:
        # A file named on the command line cannot be shown.
        raise ViewerStartError(str(error)) from None
    unavailable = ViewerStartError(
        f"port {port} is not available on {host}; choose another --port or use --port 0"
    )
    if port:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((host, port))
            except OSError:
                raise unavailable from None
    try:
        server = create_server(host, port, app)
    except (OSError, SystemExit):  # Werkzeug exits the process itself when bind fails
        raise unavailable from None
    bound = int(server.server_port)
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    url_host = "127.0.0.1" if host in {"127.0.0.1", "localhost"} else (f"[{host}]" if ":" in host else host)
    url = f"http://{url_host}:{bound}/?token={token}"
    print(f"RadiomicsViz viewer (read-only): {url}", file=out)
    print(
        f"On a remote machine, forward the port first: ssh -L {bound}:localhost:{bound} <cluster-login>",
        file=out,
    )
    print("Press Ctrl+C to stop.", file=out, flush=True)
    if host not in LOOPBACK:
        print(
            f"WARNING: listening on {host}; anyone who can reach this port and has the URL can read the data.",
            file=sys.stderr,
        )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    timer = None
    if open_browser:
        timer = threading.Timer(0.8, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()
    with stop_on_signals():
        try:
            while thread.is_alive():
                thread.join(timeout=0.5)
        except KeyboardInterrupt:
            print("Viewer stopped.", file=out)
        finally:
            if timer is not None:
                timer.cancel()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5.0)
            if "radiomicviz_dropped" in app.extensions:
                app.extensions["radiomicviz_dropped"].close()
