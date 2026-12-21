#!/usr/bin/env python3
"""Query a Trino row count and print JSON (polls Trino's nextUri protocol).

Usage: trino_count.py <trino_url> <schema> <table> [user]
Prints {"table": ..., "rows": N} on success, {"table": ..., "error": ...} with
exit code 1 on a Trino error. Standard library only (runs inside Semaphore).
"""
import json
import sys
import time
import urllib.error
import urllib.request


def main() -> int:
    if len(sys.argv) < 4:
        print(json.dumps({"error": "usage: trino_count.py <url> <schema> <table> [user]"}))
        return 2
    trino_url, schema, table = sys.argv[1], sys.argv[2], sys.argv[3]
    user = sys.argv[4] if len(sys.argv) > 4 else "svc_ansible"
    sql = "SELECT count(*) AS n FROM lakehouse.%s.%s" % (schema, table)
    req = urllib.request.Request(
        trino_url.rstrip("/") + "/v1/statement",
        data=sql.encode(),
        headers={
            "X-Trino-User": user,
            "X-Trino-Catalog": "lakehouse",
            "X-Trino-Schema": schema,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
    except urllib.error.URLError as exc:
        print(json.dumps({"table": table, "error": "trino unreachable: %s" % exc}))
        return 1
    rows = []
    while True:
        if "error" in data:
            print(json.dumps({"table": table, "error": data["error"].get("message")}))
            return 1
        rows.extend(data.get("data", []))
        nxt = data.get("nextUri")
        if not nxt:
            break
        time.sleep(0.2)
        try:
            with urllib.request.urlopen(nxt, timeout=30) as resp:
                data = json.load(resp)
        except urllib.error.URLError as exc:
            print(json.dumps({"table": table, "error": "trino poll failed: %s" % exc}))
            return 1
    count = int(rows[0][0]) if rows else 0
    print(json.dumps({"table": table, "rows": count}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
