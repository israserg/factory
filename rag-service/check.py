"""Smoke test of the running service. Usage: python3 check.py ["your own query"]"""
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

URL = "http://127.0.0.1:8766/mcp"
TOKEN = (pathlib.Path(__file__).parent / ".env").read_text().split("RAG_TOKEN=")[1].split()[0]


def call(tool, token=TOKEN, **arguments):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    request = urllib.request.Request(URL, json.dumps(body).encode(), {
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(request, timeout=60) as reply:
        return json.load(reply)["result"]


for query in sys.argv[1:] or ["products below the minimum of their reordering rule",
                              "scheduled date of a late delivery", "how is the forecasted quantity computed"]:
    start = time.time()
    result = call("search_code", query=query, limit=5)
    hits = result["structuredContent"]["result"]
    print(f"\n{query}  ({time.time() - start:.2f}s)")
    for hit in hits:
        print(f"  {hit['path']}:{hit['line']}")

if not sys.argv[1:]:
    text = call("read_source", path=hits[0]["path"], start=hits[0]["line"], lines=3)["content"][0]["text"]
    print("\nread_source:", text[:200], sep="\n")
    print("outside the index refused:", call("read_source", path="../server.py").get("isError"))
    try:
        call("search_code", token="wrong", query="x")
    except urllib.error.HTTPError as error:
        print("wrong token:", error.code)
