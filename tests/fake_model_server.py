"""Stands in for llama-server or `ollama serve` in test_llm.py: answers /health, /api/version and /props (the
context it was started with, -c), nothing else. FAKE_SERVER_NO_SPEC: exits when started with --spec-type, like an
older llama-server. The port comes from --port (llama-server) or OLLAMA_HOST
(ollama serve), as with the real ones."""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse

if os.environ.get("FAKE_SERVER_EXIT"):  # a server that can't start, for example a GPU it doesn't support
    sys.exit(int(os.environ["FAKE_SERVER_EXIT"]))
args = sys.argv[1:]
context = int(args[args.index("-c") + 1]) if "-c" in args else 0
if context > int(os.environ.get("FAKE_SERVER_MAX_CONTEXT") or context):  # not enough memory for that context
    sys.exit(1)
if os.environ.get("FAKE_SERVER_NO_SPEC") and "--spec-type" in args:
    sys.exit(1)
port = int(args[args.index("--port") + 1]) if "--port" in args else urlparse(os.environ["OLLAMA_HOST"]).port


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/props" and context:
            body = json.dumps({"default_generation_settings": {"n_ctx": context}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200 if self.path in ("/health", "/api/version") else 404)
        self.end_headers()

    def log_message(self, *args):
        pass


HTTPServer(("127.0.0.1", port), Handler).serve_forever()
