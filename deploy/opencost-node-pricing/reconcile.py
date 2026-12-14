#!/usr/bin/env python3
"""Apply OpenCost node CPU rates for fixed monthly node prices."""
import json
import os
import ssl
import urllib.parse
import urllib.request

API = os.environ.get("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
PORT = os.environ.get("KUBERNETES_SERVICE_PORT_HTTPS", "443")
ROOT = f"https://{API}:{PORT}"
TOKEN_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/token"
CA_PATH = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
HOURS_PER_MONTH = 730.0


def request(path, method="GET", payload=None):
    with open(TOKEN_PATH, encoding="utf-8") as token_file:
        token = token_file.read().strip()
    body = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        ROOT + path,
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/merge-patch+json",
        },
    )
    context = ssl.create_default_context(cafile=CA_PATH)
    with urllib.request.urlopen(req, context=context, timeout=20) as response:
        return json.load(response)


def cpu_cores(quantity):
    value = str(quantity)
    return float(value[:-1]) / 1000.0 if value.endswith("m") else float(value)


nodes = request("/api/v1/nodes").get("items", [])
for node in nodes:
    name = node["metadata"]["name"]
    labels = node["metadata"].get("labels", {})
    capacity = cpu_cores(node.get("status", {}).get("allocatable", {}).get("cpu", "0"))
    if capacity <= 0:
        print(f"skip {name}: no allocatable CPU reported")
        continue
    control_plane = (
        "node-role.kubernetes.io/control-plane" in labels
        or "node-role.kubernetes.io/master" in labels
    )
    monthly = 12.0 if control_plane else 10.0
    hourly_per_vcpu = monthly / HOURS_PER_MONTH / capacity
    wanted = {
        "opencost.io/node-cpu-hourly-cost": f"{hourly_per_vcpu:.12f}",
        "opencost.io/node-ram-hourly-cost": "0",
    }
    current = node["metadata"].get("annotations", {})
    if all(current.get(key) == value for key, value in wanted.items()):
        print(f"unchanged {name}: ${monthly:.2f}/month ({capacity:g} allocatable vCPU)")
        continue
    request(
        "/api/v1/nodes/" + urllib.parse.quote(name, safe=""),
        method="PATCH",
        payload={
            "metadata": {
                "annotations": wanted
            }
        },
    )
    print(f"priced {name}: ${monthly:.2f}/month ({capacity:g} allocatable vCPU)")

print(f"reconciled {len(nodes)} node records")
