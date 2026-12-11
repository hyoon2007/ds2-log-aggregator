"""Loopback Moto S3 with server-side timestamps for completed test PUT responses."""
import datetime as dt
import json
import sys
from threading import Lock

from moto.server import create_backend_app
from werkzeug.serving import run_simple


if __name__ == "__main__":
    app = create_backend_app("s3")
    lock = Lock()

    def observe(environ, start_response):
        status = []
        def start(value, headers, exc_info=None):
            status.append(value)
            return start_response(value, headers, exc_info)
        result = app(environ, start)
        try:
            yield from result
        finally:
            if hasattr(result, "close"):
                result.close()
        if environ["REQUEST_METHOD"] == "PUT" and status[0].startswith("2"):
            record = {"path": environ["PATH_INFO"], "completed": dt.datetime.now(dt.timezone.utc).isoformat()}
            with lock, open(sys.argv[2], "a") as audit:
                audit.write(json.dumps(record) + "\n")

    run_simple("127.0.0.1", int(sys.argv[1]), observe, threaded=True)
