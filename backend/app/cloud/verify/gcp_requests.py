# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Request-shape verification of the Google Compute Engine provider. Makes NO call to Google.

Run: .venv/bin/python -m app.cloud.verify.gcp_requests

What it does: stands up a local fake OAuth token endpoint (it checks the RS256 JWT-bearer assertion against the public key
of a freshly generated RSA key) and a local fake Compute Engine API on 127.0.0.1 that records every request, drives
GcpProvider through every operation against them, and compares each recorded request with the official REST reference:
https://cloud.google.com/compute/docs/reference/rest/v1/instances/insert and .../firewalls/insert. The reference data
embedded below (method, path template, query parameters, request-body schema property names, enums, required fields)
was extracted from the Compute v1 discovery document https://www.googleapis.com/discovery/v1/apis/compute/v1/rest
(revision 20261007). Sockets to anything but loopback are refused while this runs.

It proves the requests this code builds match the documented shapes and that its responses/errors are handled as
documented. It does not prove that a real Google project accepts them: no real Google account, key, quota, org policy,
default network or image availability was involved.
"""
import base64
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.cloud.providers import gcp
from app.cloud.providers.base import LaunchSpec, ProviderError

os.environ.setdefault("LAKEHOUSE_FETCH_ALLOW_HOSTS", "127.0.0.1,localhost")  # the fake token endpoint is on loopback; netsafe refuses it otherwise

REF = json.loads(r'''{"AccessConfig":{"props":["externalIpv6","externalIpv6PrefixLength","kind","name","natIP","networkTier","publicPtrDomainName","securityPolicy","setPublicPtr","type"],"required":[]},"AttachedDisk":{"props":["architecture","autoDelete","boot","deviceName","diskEncryptionKey","diskSizeGb","forceAttach","guestOsFeatures","index","initializeParams","interface","kind","licenses","mode","savedState","shieldedInstanceInitialState","source","type"],"required":[]},"AttachedDiskInitializeParams":{"props":["architecture","description","diskName","diskSizeGb","diskType","enableConfidentialCompute","labels","licenses","onUpdateAction","provisionedIops","provisionedThroughput","replicaZones","resourceManagerTags","resourcePolicies","sourceImage","sourceImageEncryptionKey","sourceSnapshot","sourceSnapshotEncryptionKey","storagePool"],"required":[]},"Firewall":{"props":["allowed","creationTimestamp","denied","description","destinationRanges","direction","disabled","id","kind","logConfig","name","network","params","priority","selfLink","sourceRanges","sourceServiceAccounts","sourceTags","targetServiceAccounts","targetTags"],"required":["name"]},"FirewallAllowed":{"props":["IPProtocol","ports"],"required":[]},"Instance":{"props":["advancedMachineFeatures","canIpForward","confidentialInstanceConfig","cpuPlatform","creationTimestamp","deletionProtection","description","disks","displayDevice","fingerprint","guestAccelerators","hostname","id","instanceEncryptionKey","keyRevocationActionType","kind","labelFingerprint","labels","lastStartTimestamp","lastStopTimestamp","lastSuspendedTimestamp","localSsdEncryptionMode","machineType","metadata","minCpuPlatform","name","networkInterfaces","networkPerformanceConfig","params","privateIpv6GoogleAccess","reservationAffinity","resourcePolicies","resourceStatus","satisfiesPzi","satisfiesPzs","scheduling","selfLink","serviceAccounts","shieldedInstanceConfig","shieldedInstanceIntegrityPolicy","sourceMachineImage","sourceMachineImageEncryptionKey","startRestricted","status","statusMessage","tags","workloadIdentityConfig","zone"],"required":["name"]},"Metadata":{"props":["fingerprint","items","kind"],"required":[]},"MetadataItem":{"props":["key","value"],"required":[]},"NetworkInterface":{"props":["accessConfigs","aliasIpRanges","aliasIpv6Ranges","enableVpcScopedDns","fingerprint","igmpQuery","internalIpv6PrefixLength","ipv6AccessConfigs","ipv6AccessType","ipv6Address","kind","name","network","networkAttachment","networkIP","nicType","parentNicName","queueCount","serviceClassId","stackType","subnetwork","vlan"],"required":[]},"ShieldedInstanceConfig":{"props":["enableIntegrityMonitoring","enableSecureBoot","enableVtpm"],"required":[]},"Tags":{"props":["fingerprint","items"],"required":[]}}''')
METHODS = json.loads(r'''{"firewalls.delete":{"http":"DELETE","path":"projects/{project}/global/firewalls/{firewall}","query":["requestId"]},"firewalls.insert":{"http":"POST","path":"projects/{project}/global/firewalls","query":["requestId"]},"globalOperations.get":{"http":"GET","path":"projects/{project}/global/operations/{operation}","query":[]},"images.getFromFamily":{"http":"GET","path":"projects/{project}/global/images/family/{family}","query":[]},"instances.aggregatedList":{"http":"GET","path":"projects/{project}/aggregated/instances","query":["filter","includeAllScopes","maxResults","orderBy","pageToken","returnPartialSuccess","serviceProjectNumber"]},"instances.delete":{"http":"DELETE","path":"projects/{project}/zones/{zone}/instances/{instance}","query":["noGracefulShutdown","requestId"]},"instances.get":{"http":"GET","path":"projects/{project}/zones/{zone}/instances/{instance}","query":[]},"instances.insert":{"http":"POST","path":"projects/{project}/zones/{zone}/instances","query":["requestId","sourceInstanceTemplate","sourceMachineImage"]},"instances.list":{"http":"GET","path":"projects/{project}/zones/{zone}/instances","query":["filter","maxResults","orderBy","pageToken","returnPartialSuccess"]},"instances.reset":{"http":"POST","path":"projects/{project}/zones/{zone}/instances/{instance}/reset","query":["requestId"]},"instances.start":{"http":"POST","path":"projects/{project}/zones/{zone}/instances/{instance}/start","query":["requestId"]},"instances.stop":{"http":"POST","path":"projects/{project}/zones/{zone}/instances/{instance}/stop","query":["discardLocalSsd","noGracefulShutdown","requestId"]},"machineTypes.get":{"http":"GET","path":"projects/{project}/zones/{zone}/machineTypes/{machineType}","query":[]},"machineTypes.list":{"http":"GET","path":"projects/{project}/zones/{zone}/machineTypes","query":["filter","maxResults","orderBy","pageToken","returnPartialSuccess"]},"projects.get":{"http":"GET","path":"projects/{project}","query":[]},"zoneOperations.get":{"http":"GET","path":"projects/{project}/zones/{zone}/operations/{operation}","query":[]},"zones.list":{"http":"GET","path":"projects/{project}/zones","query":["filter","maxResults","orderBy","pageToken","returnPartialSuccess"]}}''')
ENUMS = json.loads(r'''{"AccessConfig.type":["DIRECT_IPV6","ONE_TO_ONE_NAT"],"AttachedDisk.mode":["READ_ONLY","READ_WRITE"],"AttachedDisk.type":["PERSISTENT","SCRATCH"],"Firewall.direction":["EGRESS","INGRESS"],"Instance.status":["DEPROVISIONING","PENDING","PENDING_STOP","PROVISIONING","REPAIRING","RUNNING","STAGING","STOPPED","STOPPING","SUSPENDED","SUSPENDING","TERMINATED"]}''')
# (schema, property) -> nested schema, for list properties the schema is that of the items
NESTED = {
    ("Instance", "disks"): "AttachedDisk", ("Instance", "networkInterfaces"): "NetworkInterface", ("Instance", "metadata"): "Metadata",
    ("Instance", "tags"): "Tags", ("Instance", "shieldedInstanceConfig"): "ShieldedInstanceConfig",
    ("AttachedDisk", "initializeParams"): "AttachedDiskInitializeParams", ("NetworkInterface", "accessConfigs"): "AccessConfig",
    ("Metadata", "items"): "MetadataItem", ("Firewall", "allowed"): "FirewallAllowed",
}
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
PROJECT = "proj-ok"
EMAIL = "lakehouse@proj-ok.iam.gserviceaccount.com"
BEARER = "Bearer tok-1"
RESULTS: list[tuple[bool, str]] = []
VIOLATIONS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    RESULTS.append((bool(cond), name))
    print(f"{'PASS' if cond else 'FAIL'} {name}" + ("" if cond else f": {detail}"), flush=True)
    return bool(cond)


# ---------------------------------------------------------------------- network guard

def guard_network() -> None:
    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def connect(self, address):  # noqa: ANN001
        host = address[0] if isinstance(address, tuple) else str(address)
        if host not in LOOPBACK:
            VIOLATIONS.append(f"connect {address}")
            raise ConnectionRefusedError(f"blocked by verify script: {address}")
        return real_connect(self, address)

    def getaddrinfo(host, *a, **k):  # noqa: ANN001
        if host not in LOOPBACK and host is not None:
            VIOLATIONS.append(f"resolve {host}")
            raise socket.gaierror(f"blocked by verify script: {host}")
        return real_getaddrinfo(host, *a, **k)

    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]


# ---------------------------------------------------------------------- fake servers

class Server:
    """Loopback HTTP server that records every request and answers through `dispatch`."""

    def __init__(self, dispatch: Callable[[str, str, dict[str, str], dict[str, str], bytes], tuple[int, Any]]):
        self.records: list[dict[str, Any]] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def _do(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                u = urllib.parse.urlsplit(self.path)
                query = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
                headers = {k.lower(): v for k, v in self.headers.items()}
                outer.records.append({"method": self.command, "path": u.path, "query": query, "headers": headers, "raw": raw})
                status, body = dispatch(self.command, u.path, query, headers, raw)
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = do_PUT = _do

            def log_message(self, *a: Any) -> None:
                pass

        self.httpd: ThreadingHTTPServer | None = None
        for port in range(5360, 5400):
            try:
                self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
                break
            except OSError:
                continue
        if self.httpd is None:
            raise RuntimeError("no free port in 5360-5399")
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def mark(self) -> int:
        return len(self.records)

    def since(self, mark: int) -> list[dict[str, Any]]:
        return self.records[mark:]

    def stop(self) -> None:
        assert self.httpd
        self.httpd.shutdown()
        self.httpd.server_close()


def b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class TokenService:
    """Fake https://oauth2.googleapis.com/token: validates the JWT-bearer assertion like Google does."""

    def __init__(self, public_keys: dict[str, Any]):
        self.public_keys = public_keys  # client_email -> RSA public key
        self.grants: list[dict[str, Any]] = []
        self.server = Server(self.dispatch)

    def dispatch(self, method: str, path: str, query: dict, headers: dict, raw: bytes) -> tuple[int, Any]:
        form = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
        grant = {"form": form, "content_type": headers.get("content-type"), "method": method, "path": path, "ok_signature": False}
        self.grants.append(grant)
        if form.get("grant_type") != "urn:ietf:params:oauth:grant-type:jwt-bearer" or "assertion" not in form:
            return 400, {"error": "unsupported_grant_type", "error_description": "Invalid grant_type"}
        try:
            head_b, claims_b, sig_b = form["assertion"].split(".")
            header, claims = json.loads(b64d(head_b)), json.loads(b64d(claims_b))
            grant.update(header=header, claims=claims)
            pub = self.public_keys[claims["iss"]]
            pub.verify(b64d(sig_b), f"{head_b}.{claims_b}".encode(), padding.PKCS1v15(), hashes.SHA256())
            grant["ok_signature"] = True
        except Exception:  # noqa: BLE001 - any parse or verification failure is an invalid grant, as at Google
            return 400, {"error": "invalid_grant", "error_description": "Invalid JWT Signature."}
        return 200, {"access_token": "tok-1", "expires_in": 3600, "token_type": "Bearer"}


def gerr(status: int, reason: str, message: str, state: str) -> tuple[int, Any]:
    return status, {"error": {"code": status, "message": message, "errors": [{"message": message, "domain": "global", "reason": reason}], "status": state}}


class Cloud:
    """Fake Compute Engine v1 for a handful of projects."""

    def __init__(self) -> None:
        self.n = 0
        self.ops: dict[str, dict[str, Any]] = {}
        self.firewalls: dict[str, dict[str, Any]] = {"lakehouse-dup-vm": {"name": "lakehouse-dup-vm"}, "lakehouse-fwfail-vm": {"name": "lakehouse-fwfail-vm"}}
        self.instances: dict[tuple[str, str], dict[str, Any]] = {}
        z = "us-central1-a"
        for name, status in [("vm-provisioning", "PROVISIONING"), ("vm-staging", "STAGING"), ("vm-running", "RUNNING"), ("vm-stopping", "STOPPING"),
                             ("vm-stopped", "STOPPED"), ("vm-suspended", "SUSPENDED"), ("vm-terminated", "TERMINATED"), ("vm-repairing", "REPAIRING"),
                             ("vm-deprovisioning", "DEPROVISIONING")]:
            self.instances[(z, name)] = self.fixture(z, name, status, managed=name == "vm-running")
        self.instances[(z, "fwfail-vm")] = self.fixture(z, "fwfail-vm", "RUNNING", managed=True)
        self.instances[("europe-west4-b", "other-vm")] = self.fixture("europe-west4-b", "other-vm", "RUNNING", managed=False, bare=True)

    @staticmethod
    def fixture(zone: str, name: str, status: str, managed: bool, bare: bool = False) -> dict[str, Any]:
        base = "https://www.googleapis.com/compute/v1/projects/proj-ok"
        inst: dict[str, Any] = {
            "kind": "compute#instance", "id": str(abs(hash(name))), "name": name, "status": status,
            "zone": f"{base}/zones/{zone}", "machineType": f"{base}/zones/{zone}/machineTypes/e2-medium",
            "creationTimestamp": "2026-01-02T03:04:05.123-08:00",
            "disks": [{"boot": True, "autoDelete": True, "diskSizeGb": "30", "type": "PERSISTENT"}],
            "networkInterfaces": [{"networkIP": "10.128.0.5", "accessConfigs": [{"type": "ONE_TO_ONE_NAT", "name": "External NAT", "natIP": "34.9.8.7"}]}],
        }
        if status in ("STOPPED", "TERMINATED"):
            inst["networkInterfaces"][0]["accessConfigs"] = [{"type": "ONE_TO_ONE_NAT", "name": "External NAT"}]
        if not bare:
            inst["labels"] = {"owner": "lakehouse"} if managed else {"team": "data"}
            inst["tags"] = {"items": [f"lh-{name}"] if managed else []}
        return inst

    def op(self, scope: str, kind: str, name: str, polls: int, error: dict | None = None) -> dict[str, Any]:
        self.n += 1
        op_name = f"operation-{self.n}"
        body = {"kind": "compute#operation", "name": op_name, "operationType": kind, "targetLink": name, "status": "RUNNING" if polls else "DONE"}
        self.ops[op_name] = {"scope": scope, "polls": polls, "error": error, "body": body}
        if not polls and error:
            body.update(error)
        return body

    def dispatch(self, method: str, path: str, query: dict, headers: dict, raw: bytes) -> tuple[int, Any]:
        m = re.fullmatch(r"/compute/v1/projects/([^/]+)(/.*)?", path)
        if not m:
            return gerr(404, "notFound", f"no route {path}", "NOT_FOUND")
        project, rest = m.group(1), m.group(2) or ""
        if headers.get("authorization") != BEARER:
            return gerr(401, "authError", "Request had invalid authentication credentials. Expected OAuth 2 access token, login cookie or other valid authentication credential.", "UNAUTHENTICATED")
        if project == "proj-401":
            return gerr(401, "authError", "Invalid Credentials", "UNAUTHENTICATED")
        if project == "proj-403":
            return gerr(403, "forbidden", "Required 'compute.projects.get' permission for 'projects/proj-403'", "PERMISSION_DENIED")
        if project == "proj-quota":
            return gerr(403, "quotaExceeded", "Quota exceeded for quota metric 'Read requests' and limit 'Read requests per minute'", "RESOURCE_EXHAUSTED")
        if project == "proj-404":
            return gerr(404, "notFound", "The resource 'projects/proj-404' was not found", "NOT_FOUND")
        if project == "proj-disabled":
            return gerr(403, "accessNotConfigured", "Compute Engine API has not been used in project 123 before or it is disabled.", "PERMISSION_DENIED")
        body = json.loads(raw) if raw else None
        return self.route(method, project, rest, query, body)

    def route(self, method: str, project: str, rest: str, query: dict, body: Any) -> tuple[int, Any]:
        base = "https://www.googleapis.com/compute/v1"
        if rest == "" and method == "GET":
            return 200, {"kind": "compute#project", "name": project, "id": "1234"}
        if project == "ubuntu-os-cloud":
            fam = re.fullmatch(r"/global/images/family/(.+)", rest)
            images = {"ubuntu-2404-lts-amd64": ("ubuntu-2404-noble-amd64-v20260101", "X86_64"), "ubuntu-2404-lts-arm64": ("ubuntu-2404-noble-arm64-v20260101", "ARM64"),
                      "ubuntu-2204-lts": ("ubuntu-2204-jammy-v20260101", "X86_64")}
            if fam and fam.group(1) in images:
                n, arch = images[fam.group(1)]
                return 200, {"kind": "compute#image", "name": n, "family": fam.group(1), "architecture": arch, "diskSizeGb": "10",
                             "description": f"Canonical, Ubuntu, {n}", "selfLink": f"{base}/projects/ubuntu-os-cloud/global/images/{n}"}
            return gerr(404, "notFound", f"The resource 'projects/ubuntu-os-cloud/global/images/family/{fam.group(1) if fam else ''}' was not found", "NOT_FOUND")
        if rest == "/zones":
            if query.get("pageToken") == "z2":
                return 200, {"items": [{"name": "europe-west4-b", "status": "UP", "region": f"{base}/projects/{project}/regions/europe-west4"}]}
            return 200, {"items": [{"name": "us-central1-a", "status": "UP", "region": f"{base}/projects/{project}/regions/us-central1"},
                                   {"name": "us-central1-b", "status": "DOWN", "region": f"{base}/projects/{project}/regions/us-central1"}], "nextPageToken": "z2"}
        mt = re.fullmatch(r"/zones/([^/]+)/machineTypes(?:/([^/]+))?", rest)
        if mt:
            if mt.group(2):
                arm = mt.group(2).startswith("t2a")
                return 200, {"name": mt.group(2), "guestCpus": 1, "memoryMb": 4096, "architecture": "ARM64" if arm else "X86_64"}
            if query.get("pageToken") == "mt2":
                return 200, {"items": [{"name": "t2a-standard-1", "guestCpus": 1, "memoryMb": 4096, "architecture": "ARM64", "description": "1 vCPU, 4 GB RAM"}]}
            return 200, {"items": [{"name": "e2-medium", "guestCpus": 2, "memoryMb": 4096, "architecture": "X86_64", "description": "2 vCPUs 4 GB RAM"},
                                   {"name": "e2-micro", "guestCpus": 2, "memoryMb": 1024, "architecture": "X86_64", "description": "2 vCPUs 1 GB RAM"},
                                   {"name": "n1-old", "guestCpus": 1, "memoryMb": 3840, "deprecated": {"state": "DEPRECATED"}}], "nextPageToken": "mt2"}
        if rest == "/aggregated/instances":
            return 200, {"items": {
                "zones/us-central1-a": {"instances": [i for (z, _), i in self.instances.items() if z == "us-central1-a"]},
                "zones/europe-west4-b": {"instances": [i for (z, _), i in self.instances.items() if z == "europe-west4-b"]},
                "zones/asia-east1-a": {"warning": {"code": "NO_RESULTS_ON_PAGE", "message": "no results"}}}}
        om = re.fullmatch(r"/(?:zones/([^/]+)|global)/operations/(.+)", rest)
        if om and method == "GET":
            op = self.ops.get(om.group(2))
            if not op:
                return gerr(404, "notFound", f"operation {om.group(2)} not found", "NOT_FOUND")
            if op["polls"] > 0:
                op["polls"] -= 1
            if op["polls"] == 0:
                op["body"]["status"] = "DONE"
                if op["error"]:
                    op["body"].update(op["error"])
            return 200, op["body"]
        if rest == "/global/firewalls" and method == "POST":
            assert isinstance(body, dict)
            if body["name"] in self.firewalls:
                return gerr(409, "alreadyExists", f"The resource 'projects/{project}/global/firewalls/{body['name']}' already exists", "ALREADY_EXISTS")
            self.firewalls[body["name"]] = body
            return 200, self.op("global", "insert", body["name"], polls=1)
        fw = re.fullmatch(r"/global/firewalls/([^/]+)", rest)
        if fw and method == "DELETE":
            if fw.group(1) == "lakehouse-fwfail-vm":
                return gerr(403, "forbidden", "Required 'compute.firewalls.delete' permission for 'projects/proj-ok/global/firewalls/lakehouse-fwfail-vm'", "PERMISSION_DENIED")
            if fw.group(1) not in self.firewalls:
                return gerr(404, "notFound", f"The resource 'projects/{project}/global/firewalls/{fw.group(1)}' was not found", "NOT_FOUND")
            del self.firewalls[fw.group(1)]
            return 200, self.op("global", "delete", fw.group(1), polls=0)
        zi = re.fullmatch(r"/zones/([^/]+)/instances(?:/([^/]+)(?:/(start|stop|reset))?)?", rest)
        if zi:
            zone, name, verb = zi.groups()
            if name is None and method == "GET":
                return 200, {"items": [i for (z, _), i in self.instances.items() if z == zone]}
            if name is None and method == "POST":
                assert isinstance(body, dict)
                if body["name"] == "quota-vm":
                    err = {"error": {"errors": [{"code": "QUOTA_EXCEEDED", "message": "Quota 'CPUS' exceeded. Limit: 8.0 in region us-central1."}]},
                           "httpErrorStatusCode": 403, "httpErrorMessage": "FORBIDDEN"}
                    return 200, self.op(f"zones/{zone}", "insert", body["name"], polls=1, error=err)
                inst = self.fixture(zone, body["name"], "STAGING", managed=False)
                inst.update({"labels": body.get("labels", {}), "tags": body.get("tags", {}),
                             "machineType": f"{base}/projects/{project}/{body['machineType']}",
                             "disks": [{"boot": True, "autoDelete": True, "diskSizeGb": body["disks"][0]["initializeParams"]["diskSizeGb"]}]})
                self.instances[(zone, body["name"])] = inst
                return 200, self.op(f"zones/{zone}", "insert", body["name"], polls=1)
            inst = self.instances.get((zone, name))
            if inst is None:
                return gerr(404, "notFound", f"The resource 'projects/{project}/zones/{zone}/instances/{name}' was not found", "NOT_FOUND")
            if method == "GET":
                return 200, inst
            if method == "DELETE":
                del self.instances[(zone, name)]
                return 200, self.op(f"zones/{zone}", "delete", name, polls=1)
            if method == "POST" and verb:
                inst["status"] = {"start": "RUNNING", "stop": "TERMINATED", "reset": "RUNNING"}[verb]
                return 200, self.op(f"zones/{zone}", verb, name, polls=0)
        return gerr(404, "notFound", f"no fake route for {method} {rest}", "NOT_FOUND")


# ---------------------------------------------------------------------- reference comparison

def conform(schema: str, obj: Any, path: str = "") -> list[str]:
    """Problems of `obj` against the embedded REST reference schema (unknown properties, missing required, bad enums)."""
    if not isinstance(obj, dict):
        return [f"{path or schema}: expected an object"]
    ref = REF[schema]
    out = [f"{path}{k}: not a property of {schema}" for k in obj if k not in ref["props"]]
    out += [f"{path}{k}: required by the {schema} reference" for k in ref["required"] if k not in obj]
    for k, v in obj.items():
        nested = NESTED.get((schema, k))
        if nested:
            for i, item in enumerate(v if isinstance(v, list) else [v]):
                out += conform(nested, item, f"{path}{k}[{i}]." if isinstance(v, list) else f"{path}{k}.")
        enum = ENUMS.get(f"{schema}.{k}")
        if enum and v not in enum:
            out.append(f"{path}{k}={v!r}: not in {enum}")
    return out


def request_matches(rec: dict[str, Any], key: str, **vars: str) -> list[str]:
    """Problems of a recorded request against the discovery method (HTTP verb, path template, query parameter names)."""
    ref = METHODS[key]
    out = []
    if rec["method"] != ref["http"]:
        out.append(f"method {rec['method']} != {ref['http']}")
    expected = "/compute/v1/" + ref["path"].format(**vars)
    if rec["path"] != expected:
        out.append(f"path {rec['path']} != {expected}")
    out += [f"query parameter {q} is not documented for {key}" for q in rec["query"] if q not in ref["query"]]
    if rec["headers"].get("authorization") != BEARER:
        out.append(f"Authorization header is {rec['headers'].get('authorization')!r}")
    if rec["method"] == "POST" and rec["raw"] and rec["headers"].get("content-type", "").split(";")[0] != "application/json":
        out.append("JSON body without content-type application/json")
    return out


def body_of(rec: dict[str, Any]) -> Any:
    return json.loads(rec["raw"]) if rec["raw"] else None


# ---------------------------------------------------------------------- main

def make_key() -> tuple[str, Any]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    return pem, key.public_key()


def sa_json(pem: str, token_uri: str, project_id: str | None = PROJECT, **over: Any) -> str:
    data = {"type": "service_account", "project_id": project_id, "private_key_id": "kid-123", "private_key": pem, "client_email": EMAIL,
            "client_id": "111", "token_uri": token_uri, "auth_uri": "https://accounts.google.com/o/oauth2/auth"}
    data.update(over)
    return json.dumps({k: v for k, v in data.items() if v is not None})


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def main() -> int:
    guard_network()
    gcp.POLL_SECONDS = 0.01
    pem, pub = make_key()
    wrong_pem, _ = make_key()
    tokens = TokenService({EMAIL: pub})
    cloud = Cloud()
    compute = Server(cloud.dispatch)
    key_json = sa_json(pem, f"{tokens.server.url}/token")

    class Fake(gcp.GcpProvider):
        endpoint = f"{compute.url}/compute/v1"

    def provider(project: str = "", zone: str = "europe-west4-b", key: str | None = None, cls: type = Fake) -> gcp.GcpProvider:
        return cls({"service_account_json": key or key_json, "project": project, "zone": zone})

    def raises(fn: Callable[[], Any]) -> ProviderError | None:
        try:
            fn()
        except ProviderError as e:
            return e
        return None

    try:
        # ---- constructor and static validation make no network call
        before = (compute.mark(), len(tokens.server.records))
        p = provider()
        check("constructor does not touch the network", (compute.mark(), len(tokens.server.records)) == before and not VIOLATIONS)
        check("info: location label Zone, fields and permissions",
              gcp.GcpProvider.info.location_label == "Zone"
              and [(f.key, f.secret, f.required, f.type) for f in gcp.GcpProvider.info.fields]
              == [("service_account_json", True, True, "textarea"), ("project", False, False, "string"), ("zone", False, True, "string")]
              and next(f for f in gcp.GcpProvider.info.fields if f.key == "zone").default == "us-central1-a"
              and all(x in gcp.GcpProvider.info.permissions for x in ("compute.instances.create", "compute.firewalls.create", "compute.zones.list")))
        for label, raw, needle in [
            ("authorized_user key", json.dumps({"type": "authorized_user", "client_id": "x"}), "not a service account key"),
            ("not JSON", "this is not json", "not valid JSON"),
            ("missing private_key", json.dumps({"type": "service_account", "client_email": EMAIL, "token_uri": "http://x", "project_id": PROJECT}), "missing private_key"),
            ("empty", "", "empty"),
        ]:
            v = gcp.GcpProvider({"service_account_json": raw}).validate()
            check(f"validate: {label} -> ok False with a truthful reason", not v.ok and needle in v.detail, v.detail)
        v = provider(key=sa_json(pem, "http://x", project_id=None)).validate()
        check("validate: no project in config or key -> ok False", not v.ok and "no project" in v.detail, v.detail)
        label = "PRIVATE KEY"
        garbage = f"-----BEGIN {label}-----\nSECRETGARBAGE123\n-----END {label}-----\n"
        v = provider(key=sa_json(garbage, f"{tokens.server.url}/token")).validate()
        check("validate: unusable private key -> ok False, key material not echoed", not v.ok and "SECRETGARBAGE123" not in v.detail and "private key" in v.detail, v.detail)

        # ---- token grant
        m = compute.mark()
        tm = len(tokens.server.records)
        v = p.validate()
        reqs = compute.since(m)
        check("validate: ok with identity '<client_email> @ <project>'", v.ok and v.identity == f"{EMAIL} @ {PROJECT}", repr(v))
        check("validate: exactly one request, GET projects.get, no query, Bearer token",
              len(reqs) == 1 and not request_matches(reqs[0], "projects.get", project=PROJECT) and reqs[0]["query"] == {} and not reqs[0]["raw"],
              str([request_matches(r, "projects.get", project=PROJECT) for r in reqs]))
        check("token endpoint hit exactly once, POST /token", len(tokens.server.records) - tm == 1 and tokens.server.records[tm]["method"] == "POST" and tokens.server.records[tm]["path"] == "/token")
        g = tokens.grants[-1]
        form, claims, header = g["form"], g.get("claims", {}), g.get("header", {})
        check("token: form-encoded body with grant_type urn:ietf:params:oauth:grant-type:jwt-bearer",
              g["content_type"] == "application/x-www-form-urlencoded" and form.get("grant_type") == "urn:ietf:params:oauth:grant-type:jwt-bearer" and set(form) == {"grant_type", "assertion"}, str(form.keys()))
        check("token: assertion RS256 signature verifies against the generated public key (kid = private_key_id)",
              g["ok_signature"] and header.get("alg") == "RS256" and header.get("typ") == "JWT" and header.get("kid") == "kid-123", str(header))
        check("token: claims iss=client_email, scope=compute, exp=iat+3600, iat is now",
              claims.get("iss") == EMAIL and claims.get("scope") == "https://www.googleapis.com/auth/compute"
              and claims.get("exp") - claims.get("iat") == 3600 and abs(claims.get("iat") - time.time()) < 60, str(claims))
        check("token: aud is Google's standard token endpoint (what google-auth puts there; token_uri only decides where it is POSTed)", claims.get("aud") == TOKEN_ENDPOINT, str(claims.get("aud")))
        m = compute.mark()
        tm = len(tokens.server.records)
        p.regions()
        check("token is cached across calls on one provider", len(tokens.server.records) == tm)

        # ---- catalogs
        m = compute.mark()
        regions = p.regions()
        reqs = compute.since(m)
        check("zones.list: two pages, GET /projects/<p>/zones maxResults=500 then pageToken",
              len(reqs) == 2 and all(not request_matches(r, "zones.list", project=PROJECT) for r in reqs)
              and reqs[0]["query"] == {"maxResults": "500"} and reqs[1]["query"] == {"maxResults": "500", "pageToken": "z2"})
        check("zones.list: only UP zones, region in location, sorted",
              [(r.id, r.name, r.location) for r in regions] == [("europe-west4-b", "europe-west4-b", "europe-west4"), ("us-central1-a", "us-central1-a", "us-central1")], str(regions))
        m = compute.mark()
        types = p.machine_types("us-central1-a")
        reqs = compute.since(m)
        check("machineTypes.list: GET /projects/<p>/zones/us-central1-a/machineTypes paginated",
              len(reqs) == 2 and all(not request_matches(r, "machineTypes.list", project=PROJECT, zone="us-central1-a") for r in reqs)
              and reqs[1]["query"].get("pageToken") == "mt2")
        check("machineTypes: vcpus, memory_gb, arch, no prices, deprecated skipped, sorted",
              [(t.id, t.vcpus, t.memory_gb, t.arch, t.price_hourly) for t in types]
              == [("t2a-standard-1", 1.0, 4.0, "arm64", None), ("e2-micro", 2.0, 1.0, "x86_64", None), ("e2-medium", 2.0, 4.0, "x86_64", None)], str(types))
        m = compute.mark()
        check("price_hourly is None and makes no request", p.price_hourly("us-central1-a", "e2-medium") is None and compute.mark() == m)
        m = compute.mark()
        images = p.images("us-central1-a")
        reqs = compute.since(m)
        families = ["ubuntu-2404-lts-amd64", "ubuntu-2404-lts-arm64", "ubuntu-2204-lts", "ubuntu-2204-lts-arm64"]
        check("images.getFromFamily: one GET per family in project ubuntu-os-cloud, Bearer token",
              [r["path"] for r in reqs] == [f"/compute/v1/projects/ubuntu-os-cloud/global/images/family/{f}" for f in families]
              and all(not request_matches(r, "images.getFromFamily", project="ubuntu-os-cloud", family=f) for r, f in zip(reqs, families)))
        check("images: selfLink ids, 24.04 amd64 default, missing family skipped, min_disk_gb",
              [(i.version, i.default, i.min_disk_gb) for i in images] == [("24.04", True, 10), ("24.04", False, 10), ("22.04", False, 10)]
              and images[0].id == "https://www.googleapis.com/compute/v1/projects/ubuntu-os-cloud/global/images/ubuntu-2404-noble-amd64-v20260101", str(images))

        # ---- listing
        m = compute.mark()
        listed = p.list_instances("us-central1-a")
        reqs = compute.since(m)
        check("instances.list: GET /projects/<p>/zones/us-central1-a/instances maxResults=500",
              len(reqs) == 1 and not request_matches(reqs[0], "instances.list", project=PROJECT, zone="us-central1-a") and reqs[0]["query"] == {"maxResults": "500"})
        states = {i.name: i.state for i in listed}
        check("state mapping", states == {"vm-provisioning": "pending", "vm-staging": "pending", "vm-running": "running", "vm-stopping": "stopping", "vm-stopped": "stopped",
                                          "vm-suspended": "stopped", "vm-terminated": "stopped", "vm-repairing": "unknown", "vm-deprovisioning": "unknown", "fwfail-vm": "running"}, str(states))
        r = next(i for i in listed if i.name == "vm-running")
        check("instance fields: natIP -> public_ip, networkIP, labels -> tags, managed, zone, type, disk, UTC created_at, ssh_user",
              (r.public_ip, r.private_ip, r.tags, r.managed, r.region, r.machine_type, r.disk_gb, r.created_at, r.ssh_user, r.id)
              == ("34.9.8.7", "10.128.0.5", {"owner": "lakehouse"}, True, "us-central1-a", "e2-medium", 30, "2026-01-02T11:04:05.123000+00:00", "ubuntu", "vm-running"), str(r))
        check("stopped instance has no public ip; unmanaged instance has ssh_user None", next(i for i in listed if i.name == "vm-stopped").public_ip is None and next(i for i in listed if i.name == "vm-stopped").ssh_user is None)
        m = compute.mark()
        p.list_instances(None)
        check("list_instances(None) uses the configured default zone", compute.since(m)[0]["path"] == f"/compute/v1/projects/{PROJECT}/zones/europe-west4-b/instances")
        check("managed_only keeps owner=lakehouse only", {i.name for i in p.list_instances("us-central1-a", managed_only=True)} == {"vm-running", "fwfail-vm"})
        m = compute.mark()
        agg = p.list_instances("*")
        reqs = compute.since(m)
        check("aggregatedList: GET /projects/<p>/aggregated/instances maxResults=500",
              len(reqs) == 1 and not request_matches(reqs[0], "instances.aggregatedList", project=PROJECT) and reqs[0]["query"] == {"maxResults": "500"})
        check("aggregatedList: instances from every zone, zone-only-warning scope ignored",
              {(i.region, i.name) for i in agg} >= {("europe-west4-b", "other-vm"), ("us-central1-a", "vm-running")} and len(agg) == 11 and next(i for i in agg if i.name == "other-vm").tags == {}, str(len(agg)))
        m = compute.mark()
        one = p.get_instance("us-central1-a", "vm-running")
        check("instances.get: GET .../zones/us-central1-a/instances/vm-running", one.name == "vm-running" and not request_matches(compute.since(m)[0], "instances.get", project=PROJECT, zone="us-central1-a", instance="vm-running"))

        # ---- launch (default image, polling of both operations)
        spec = LaunchSpec(name="demo-vm", region="us-central1-a", machine_type="e2-medium", image=None, disk_gb=50, ssh_public_key="ssh-ed25519 AAAATESTKEY lakehouse",
                          allowed_cidr="203.0.113.7/32", extra_ports=[8080, 5432, 22])
        m = compute.mark()
        inst = p.launch(spec)
        reqs = compute.since(m)
        ops = [r["path"].rsplit("/", 1)[-1] for r in reqs if "/operations/" in r["path"]]
        check("launch: exact request sequence (machineType, image family, firewall insert + poll, instance insert + poll, get)",
              [(r["method"], r["path"].replace("/compute/v1/projects/", "")) for r in reqs] == [
                  ("GET", "proj-ok/zones/us-central1-a/machineTypes/e2-medium"),
                  ("GET", "ubuntu-os-cloud/global/images/family/ubuntu-2404-lts-amd64"),
                  ("POST", "proj-ok/global/firewalls"),
                  ("GET", f"proj-ok/global/operations/{ops[0]}"),
                  ("POST", "proj-ok/zones/us-central1-a/instances"),
                  ("GET", f"proj-ok/zones/us-central1-a/operations/{ops[1]}"),
                  ("GET", "proj-ok/zones/us-central1-a/instances/demo-vm")], str([(r["method"], r["path"]) for r in reqs]))
        fw_req, ins_req = reqs[2], reqs[4]
        check("launch: firewalls.insert method/path/query/auth", not request_matches(fw_req, "firewalls.insert", project=PROJECT) and fw_req["query"] == {})
        fw_body = body_of(fw_req)
        check("launch: firewall body matches the REST reference schema", not conform("Firewall", fw_body), str(conform("Firewall", fw_body)))
        check("launch: firewall body values (INGRESS, tcp 22 + extra ports sorted, only allowed_cidr, targetTags, default network)",
              fw_body == {"name": "lakehouse-demo-vm", "description": "Lakehouse Studio: SSH and chosen ports for demo-vm", "network": "global/networks/default",
                          "direction": "INGRESS", "priority": 1000, "allowed": [{"IPProtocol": "tcp", "ports": ["22", "5432", "8080"]}],
                          "sourceRanges": ["203.0.113.7/32"], "targetTags": ["lh-demo-vm"]}, str(fw_body))
        check("launch: instances.insert method/path/query/auth", not request_matches(ins_req, "instances.insert", project=PROJECT, zone="us-central1-a") and ins_req["query"] == {})
        ins_body = body_of(ins_req)
        check("launch: instance body matches the REST reference schema (properties, required name, enums)", not conform("Instance", ins_body), str(conform("Instance", ins_body)))
        img = "https://www.googleapis.com/compute/v1/projects/ubuntu-os-cloud/global/images/ubuntu-2404-noble-amd64-v20260101"
        check("launch: instance body values (boot disk autoDelete, size, pd-balanced, sourceImage; machineType; ONE_TO_ONE_NAT; ssh-keys; block-project-ssh-keys; labels; tags; shielded)",
              ins_body == {
                  "name": "demo-vm", "machineType": "zones/us-central1-a/machineTypes/e2-medium",
                  "disks": [{"boot": True, "autoDelete": True, "type": "PERSISTENT", "mode": "READ_WRITE",
                             "initializeParams": {"sourceImage": img, "diskSizeGb": "50", "diskType": "zones/us-central1-a/diskTypes/pd-balanced"}}],
                  "networkInterfaces": [{"network": "global/networks/default", "accessConfigs": [{"type": "ONE_TO_ONE_NAT", "name": "External NAT"}]}],
                  "metadata": {"items": [{"key": "ssh-keys", "value": "ubuntu:ssh-ed25519 AAAATESTKEY lakehouse"}, {"key": "block-project-ssh-keys", "value": "true"}]},
                  "labels": {"owner": "lakehouse"}, "tags": {"items": ["lh-demo-vm"]},
                  "shieldedInstanceConfig": {"enableSecureBoot": False, "enableVtpm": True, "enableIntegrityMonitoring": True}}, json.dumps(ins_body))
        check("launch: operation polls use globalOperations.get / zoneOperations.get",
              not request_matches(reqs[3], "globalOperations.get", project=PROJECT, operation=ops[0]) and not request_matches(reqs[5], "zoneOperations.get", project=PROJECT, zone="us-central1-a", operation=ops[1]))
        check("launch: returned Instance (pending, public ip, owner label, image, ssh_user, disk)",
              (inst.id, inst.state, inst.public_ip, inst.tags, inst.managed, inst.image, inst.ssh_user, inst.disk_gb, inst.region, inst.machine_type)
              == ("demo-vm", "pending", "34.9.8.7", {"owner": "lakehouse"}, True, img, "ubuntu", 50, "us-central1-a", "e2-medium"), str(inst))
        # arm machine type picks the arm64 family; explicit image skips the lookups
        m = compute.mark()
        p.launch(LaunchSpec(name="arm-vm", region="us-central1-a", machine_type="t2a-standard-1", image=None, disk_gb=20, ssh_public_key="ssh-ed25519 K x\n", allowed_cidr="198.51.100.0/24"))
        reqs = compute.since(m)
        check("launch: arm64 machine type selects family ubuntu-2404-lts-arm64", reqs[1]["path"].endswith("/global/images/family/ubuntu-2404-lts-arm64"))
        check("launch: ports default to 22 only", body_of(next(r for r in reqs if r["path"].endswith("/global/firewalls")))["allowed"] == [{"IPProtocol": "tcp", "ports": ["22"]}])
        m = compute.mark()
        p.launch(LaunchSpec(name="given-vm", region="us-central1-a", machine_type="e2-medium", image=img, disk_gb=20, ssh_public_key="ssh-ed25519 K", allowed_cidr="1.2.3.4/32",
                            tags={"owner": "lakehouse", "team": "data_1"}))
        reqs = compute.since(m)
        check("launch with explicit image: no machineType/image lookup, labels merged",
              reqs[0]["path"].endswith("/global/firewalls") and body_of(next(r for r in reqs if r["path"].endswith("/instances")))["labels"] == {"owner": "lakehouse", "team": "data_1"}
              and body_of(next(r for r in reqs if r["path"].endswith("/instances")))["disks"][0]["initializeParams"]["sourceImage"] == img)

        # ---- launch failures
        m = compute.mark()
        e = raises(lambda: p.launch(LaunchSpec(name="Bad_Name", region="us-central1-a", machine_type="e2-medium", image=img, disk_gb=20, ssh_public_key="k", allowed_cidr="1.2.3.4/32")))
        check("launch: invalid instance name rejected before any request", e is not None and e.code == "invalid" and compute.mark() == m, str(e))
        e = raises(lambda: p.launch(LaunchSpec(name="lbl-vm", region="us-central1-a", machine_type="e2-medium", image=img, disk_gb=20, ssh_public_key="k", allowed_cidr="1.2.3.4/32", tags={"Owner": "X"})))
        check("launch: invalid label rejected before any request", e is not None and e.code == "invalid" and compute.mark() == m, str(e))
        e = raises(lambda: p.launch(LaunchSpec(name="a" * 60, region="us-central1-a", machine_type="e2-medium", image=img, disk_gb=20, ssh_public_key="k", allowed_cidr="1.2.3.4/32")))
        check("launch: name whose firewall rule name exceeds 63 characters rejected", e is not None and e.code == "invalid" and compute.mark() == m, str(e))
        m = compute.mark()
        e = raises(lambda: p.launch(LaunchSpec(name="dup-vm", region="us-central1-a", machine_type="e2-medium", image=img, disk_gb=20, ssh_public_key="k", allowed_cidr="1.2.3.4/32")))
        reqs = compute.since(m)
        check("launch: existing firewall rule -> 409 mapped to invalid with Google's reason and message, no instance insert",
              e is not None and e.code == "invalid" and "alreadyExists" in str(e) and "already exists" in str(e) and len(reqs) == 1, str(e))
        m = compute.mark()
        e = raises(lambda: p.launch(LaunchSpec(name="quota-vm", region="us-central1-a", machine_type="e2-medium", image=img, disk_gb=20, ssh_public_key="k", allowed_cidr="1.2.3.4/32")))
        reqs = compute.since(m)
        check("launch: operation error QUOTA_EXCEEDED -> quota with Google's message",
              e is not None and e.code == "quota" and "QUOTA_EXCEEDED" in str(e) and "Quota 'CPUS' exceeded" in str(e), str(e))
        check("launch failure rolls the firewall rule back (DELETE firewalls/lakehouse-quota-vm) and reports nothing left over",
              reqs[-1]["method"] == "DELETE" and reqs[-1]["path"].endswith("/global/firewalls/lakehouse-quota-vm") and "lakehouse-quota-vm" not in cloud.firewalls and "could not be removed" not in str(e))

        # ---- power actions
        for action, verb, final in [("start", "start", "running"), ("stop", "stop", "stopped"), ("reboot", "reset", "running")]:
            m = compute.mark()
            getattr(p, action)("us-central1-a", "demo-vm")
            reqs = compute.since(m)
            key = {"start": "instances.start", "stop": "instances.stop", "reset": "instances.reset"}[verb]
            check(f"{action}: single POST .../instances/demo-vm/{verb}, no body, no query",
                  len(reqs) == 1 and not request_matches(reqs[0], key, project=PROJECT, zone="us-central1-a", instance="demo-vm") and reqs[0]["query"] == {} and not reqs[0]["raw"],
                  str([request_matches(r, key, project=PROJECT, zone="us-central1-a", instance="demo-vm") for r in reqs]))
            check(f"{action}: resulting state maps to {final}", p.get_instance("us-central1-a", "demo-vm").state == final)
        e = raises(lambda: p.start("us-central1-a", "no-such-vm"))
        check("start of a missing instance -> not_found with Google's message", e is not None and e.code == "not_found" and "was not found" in str(e), str(e))
        e = raises(lambda: p.stop("us-central1-a", "../etc"))
        check("path-unsafe instance id rejected before any request", e is not None and e.code == "invalid", str(e))

        # ---- terminate
        m = compute.mark()
        p.terminate("us-central1-a", "demo-vm")
        reqs = compute.since(m)
        dop = reqs[2]["path"].rsplit("/", 1)[-1]
        check("terminate: GET instance, DELETE instance, poll delete operation, DELETE firewall lakehouse-demo-vm",
              [(r["method"], r["path"].replace("/compute/v1/projects/", "")) for r in reqs] == [
                  ("GET", "proj-ok/zones/us-central1-a/instances/demo-vm"), ("DELETE", "proj-ok/zones/us-central1-a/instances/demo-vm"),
                  ("GET", f"proj-ok/zones/us-central1-a/operations/{dop}"), ("DELETE", "proj-ok/global/firewalls/lakehouse-demo-vm")], str([(r["method"], r["path"]) for r in reqs]))
        check("terminate: instances.delete and firewalls.delete requests match the reference, no body",
              not request_matches(reqs[1], "instances.delete", project=PROJECT, zone="us-central1-a", instance="demo-vm")
              and not request_matches(reqs[3], "firewalls.delete", project=PROJECT, firewall="lakehouse-demo-vm") and not reqs[1]["raw"] and not reqs[3]["raw"])
        check("terminate: instance and firewall rule are gone in the fake", ("us-central1-a", "demo-vm") not in cloud.instances and "lakehouse-demo-vm" not in cloud.firewalls)
        m = compute.mark()
        p.terminate("europe-west4-b", "other-vm")
        check("terminate of an instance this integration did not create leaves firewall rules alone",
              [r["method"] for r in compute.since(m)] == ["GET", "DELETE", "GET"] and not any("firewalls" in r["path"] for r in compute.since(m)))
        m = compute.mark()
        p.terminate("us-central1-a", "vm-running")
        check("terminate: firewall rule already gone (404) is not an error", compute.since(m)[-1]["path"].endswith("/global/firewalls/lakehouse-vm-running"))
        e = raises(lambda: p.terminate("us-central1-a", "fwfail-vm"))
        check("terminate: firewall removal failure is reported truthfully (leftover named, Google's reason, instance deleted)",
              e is not None and e.code == "permission" and "lakehouse-fwfail-vm" in str(e) and "forbidden" in str(e) and "was deleted" in str(e) and ("us-central1-a", "fwfail-vm") not in cloud.instances, str(e))

        # ---- error mapping
        for project, code, needles in [("proj-401", "auth", ["401", "authError", "Invalid Credentials"]), ("proj-403", "permission", ["403", "forbidden", "compute.projects.get"]),
                                       ("proj-404", "not_found", ["404", "notFound", "was not found"]), ("proj-quota", "quota", ["403", "quotaExceeded"]),
                                       ("proj-disabled", "permission", ["accessNotConfigured", "has not been used"])]:
            q = provider(project=project)
            v = q.validate()
            e = raises(q.regions)
            check(f"{project}: validate ok False and regions() raises code {code}, both carry Google's status, reason and message",
                  not v.ok and e is not None and e.code == code and all(n in v.detail and n in str(e) for n in needles), f"{v.detail!r} / {e}")
        check("errors never contain the private key or access token", all("PRIVATE KEY" not in x and "tok-1" not in x for x in [str(raises(provider(project="proj-403").regions) or "")]))
        dead = free_port()

        class Dead(gcp.GcpProvider):
            endpoint = f"http://127.0.0.1:{dead}/compute/v1"

        q = provider(cls=Dead)
        v, e = q.validate(), raises(q.regions)
        check("refused connection to the Compute endpoint -> network error naming the host", not v.ok and e is not None and e.code == "network" and "cannot reach 127.0.0.1" in str(e), f"{v.detail} / {e}")
        q = provider(key=sa_json(pem, f"http://127.0.0.1:{dead}/token"))
        v, e = q.validate(), raises(q.regions)
        check("refused connection to the token endpoint -> network error", not v.ok and e is not None and e.code == "network" and "token endpoint" in str(e), f"{v.detail} / {e}")
        before = len(compute.records)
        q = provider(key=sa_json(wrong_pem, f"{tokens.server.url}/token"))
        v, e = q.validate(), raises(q.regions)
        check("key signed with the wrong private key -> auth error with Google's invalid_grant text, no Compute request",
              not v.ok and e is not None and e.code == "auth" and "invalid_grant: Invalid JWT Signature." in v.detail and len(compute.records) == before, f"{v.detail} / {e}")
        bad = Server(lambda *a: (200, {"access_token": "wrong-token", "expires_in": 3600}))
        q = provider(key=sa_json(pem, f"{bad.url}/token"))
        v = q.validate()
        check("compute rejects a token it did not issue -> 401 mapped to auth", not v.ok and "401" in v.detail and "authError" in v.detail, v.detail)
        bad.stop()
        e = raises(lambda: p.machine_types("US CENTRAL"))
        check("invalid zone id rejected before any request", e is not None and e.code == "invalid", str(e))

        # ---- everything went to loopback with a bearer token
        every = compute.records
        check("every Compute request carried a Bearer token (Bearer tok-1 except the one deliberately wrong-token probe) and went to 127.0.0.1",
              all(r["headers"].get("authorization") in (BEARER, "Bearer wrong-token") and r["headers"]["host"].startswith("127.0.0.1") for r in every)
              and sum(1 for r in every if r["headers"].get("authorization") == "Bearer wrong-token") == 1)
        check("no socket to anything but loopback was attempted (no real Google call)", not VIOLATIONS, str(VIOLATIONS))
    finally:
        compute.stop()
        tokens.server.stop()
    failed = [n for ok, n in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)} passed, {len(failed)} failed")
    for n in failed:
        print(f"  FAILED: {n}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
