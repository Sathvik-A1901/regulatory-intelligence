"""python -m api [--host 127.0.0.1] [--port 8000]   (HOST and PORT env vars set the defaults, e.g. on Cloud Run)"""

import argparse
import logging
import os

import uvicorn

ap = argparse.ArgumentParser()
ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
args = ap.parse_args()
# Access decisions (retrieval/entitlements.py, logger regintel.audit) as one JSON line each, to stdout.
logging.basicConfig(level=logging.INFO, format="%(message)s")
uvicorn.run("api.app:app", host=args.host, port=args.port, proxy_headers=True, forwarded_allow_ips="*")
