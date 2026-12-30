#!/usr/bin/env python3
import http.server
import socketserver
import os

PORT = int(os.environ.get("M3U_HTTP_PORT", "8097"))
DIRECTORY = os.environ.get("IPTV_M3U_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "m3u"))

class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DIRECTORY, **kwargs)

with socketserver.TCPServer(("", PORT), Handler) as httpd:
    print(f"Serving m3u on port {PORT}")
    httpd.serve_forever()
