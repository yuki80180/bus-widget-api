"""One direct, verified GET of the monitor's entry page. No retries or redirects."""
from contextlib import closing
from http.client import HTTPSConnection, HTTPException
import socket
import ssl
import time

HOST = "arj.hokutetsu.co.jp"
PATH = "/timetable/pathway.php"
TIMEOUT = 15


def diagnose():
    stage = "dns"
    start = time.monotonic()

    def log(result):
        elapsed = time.monotonic() - start
        print(f"official stage={stage} elapsed={elapsed:.3f}s {result}", flush=True)

    try:
        addresses = socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)
        if not addresses:
            raise socket.gaierror()
        family, kind, proto, _, address = addresses[0]
        log(f"ok records={len(addresses)} selected={family.name}")
        stage = "tcp"
        start = time.monotonic()
        with socket.socket(family, kind, proto) as raw:
            raw.settimeout(TIMEOUT)
            raw.connect(address)
            log("ok port=443")
            stage = "tls"
            start = time.monotonic()
            context = ssl.create_default_context()
            with context.wrap_socket(raw, server_hostname=HOST) as secure:
                log(f"ok verified={secure.version()}")
                stage = "https"
                start = time.monotonic()
                with closing(HTTPSConnection(HOST, timeout=TIMEOUT, context=context)) as conn:
                    conn.sock = secure
                    conn.request("GET", PATH, headers={"User-Agent": "bus-widget-api schedule monitor"})
                    with conn.getresponse() as response:
                        log(f"status={response.status}")
                        if response.status != 200:
                            return 1
                        body = response.read(512 * 1024)
                        if b"diaseq" not in body:
                            log("failed missing timetable form")
                            return 1
                        log("ok timetable form found")
        return 0
    except (OSError, HTTPException) as exc:
        log(f"failed error={type(exc).__name__}")
        # Only an actual TCP timeout warrants comparing a different runner.
        return 2 if stage == "tcp" and isinstance(exc, TimeoutError) else 1


if __name__ == "__main__":
    raise SystemExit(diagnose())
