"""Times the requests given on stdin. Runs in a container on the stack's own network, like the ML service."""
import http.client
import json
import socket
import sys
import time


def no_ack_delay():
    # Without this, TCP adds 40 ms to every response under 64 KB
    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)


conn = http.client.HTTPConnection("data-storage", 8000, timeout=120)
conn.connect()
for rep, mode, windows, url in json.load(sys.stdin):
    no_ack_delay()
    began = time.perf_counter()
    conn.request("GET", url)
    response = conn.getresponse()
    no_ack_delay()
    body = response.read()
    ms = (time.perf_counter() - began) * 1000
    rows = len(json.loads(body))
    if response.status != 200 or rows != windows:
        sys.exit(f"{mode} {windows}: status {response.status}, {rows} rows")
    if rep >= 0:
        print(mode, windows, rep, f"{ms:.3f}", len(body), sep=",", flush=True)
