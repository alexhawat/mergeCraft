"""Queue or collect the 13 issue #859 reviews on the operator's HITL deployment."""

import argparse
import http.client
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("queue", "status", "export"))
    args = parser.parse_args()
    base = os.environ.get("HITL_URL", "").rstrip("/")
    url = urlsplit(base)
    if not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
        parser.exit(2, "Set HITL_URL to the server origin (scheme, hostname and port).\n")
    if url.scheme == "https":
        connection = http.client.HTTPSConnection(url.hostname, url.port, timeout=30)
    elif url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"):
        connection = http.client.HTTPConnection(url.hostname, url.port, timeout=30)
    else:
        parser.exit(2, "Use HTTPS for the remote HITL deployment.\n")

    headers = {"Accept": "application/json"}
    if token := os.environ.get("HITL_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"

    def request(method, path, body=None, allowed=()):
        payload = json.dumps(body).encode() if body is not None else None
        connection.request(
            method, "/api/v1/" + path, payload, {**headers, "Content-Type": "application/json"}
        )
        response = connection.getresponse()
        data = response.read()
        if response.status in allowed:
            return None
        if not 200 <= response.status < 300:
            sys.exit(f"HITL returned HTTP {response.status} for {method} {path}.")
        return json.loads(data)

    source = json.loads(Path(__file__).with_name("source.json").read_text())
    source_id = source["source_id"]
    workflow = source["workflow"]
    path = "sources/" + source_id
    expected = {item["case_id"]: item for item in source["items"]}
    if args.action == "queue":
        outcome = request("POST", "sources/upload?if_exists=refuse", source, allowed=(409,))
        if outcome is not None and outcome["rejected"]:
            sys.exit("HITL rejected items. Inspect the source before retrying.")

    info = request("GET", path)
    if info["archived"] or (info["workflow_id"], info["workflow_version"]) != (
        workflow["id"],
        workflow["version"],
    ):
        sys.exit("Source is archived or uses a different workflow.")
    pinned = request("GET", f"workflows/{workflow['id']}?version={workflow['version']}")
    if pinned != workflow:
        sys.exit("The pinned HITL workflow differs from this checkout.")
    page = request("GET", f"items?source_id={source_id}&state=all&limit=500")
    actual = {item["external_id"]: item["payload"] for item in page["items"]}
    if page["next"] is not None or len(page["items"]) != len(expected) or actual != expected:
        sys.exit("The live queue differs from source.json. Resolve the mismatch before continuing.")
    stats = request("GET", path + "/stats")["counts"]
    if args.action == "export":
        if stats["answered"] != len(expected) or stats["remaining"] or stats["flagged"]:
            sys.exit(f"Human review is incomplete or flagged: {stats}")
        export = request("GET", path + "/export?shape=workflow&format=json")
        cases = export["cases"]
        if len(cases) != len(expected) or {row["case_id"] for row in cases} != expected.keys():
            sys.exit("The export does not contain one decision per case.")
        for row in cases:
            if row["trajectory_sha256"] != expected[row["case_id"]]["trajectory_sha256"]:
                sys.exit("A decision refers to different trajectory evidence.")
        sys.stdout.write(json.dumps(export, indent=2) + "\n")
    else:
        sys.stdout.write(json.dumps(stats) + "\n")
        sys.stdout.write(f"{base}/#/work/{source_id}\n")
    connection.close()


if __name__ == "__main__":
    main()
