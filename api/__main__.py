"""python -m api [--host 127.0.0.1] [--port 8000]"""

import argparse

import uvicorn

ap = argparse.ArgumentParser()
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int, default=8000)
args = ap.parse_args()
uvicorn.run("api.app:app", host=args.host, port=args.port)
