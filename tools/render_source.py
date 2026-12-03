#!/usr/bin/env python3
"""Render a local, site-configured source tree. Never installs or starts services."""
import argparse
import ipaddress
import json
import math
import re
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKER = re.compile(r"@@([A-Z][A-Z0-9_]*)@@")
PRIVATE = tuple(ipaddress.ip_network(x) for x in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
KEYS = {"edge_ipv4", "server_ipv4", "trusted_lan", "site_slug", "site_name",
        "zip_code", "region_name", "region_abbr", "map_longitude", "map_latitude",
        "solar_latitude", "legacy_latitude", "legacy_longitude", "service_namespace",
        "capacity_ah", "monthly_peak_sun_hours", "mppt_instances"}


def checked_text(v, pattern, name):
    if not isinstance(v, str) or not re.fullmatch(pattern, v):
        raise ValueError("Invalid profile field: " + name)
    return v


def number(v, low, high, name):
    if type(v) not in (int, float) or not math.isfinite(v) or not low <= v <= high:
        raise ValueError("Invalid profile number: " + name)
    return str(v)


def values(p):
    if not isinstance(p, dict) or set(p) != KEYS:
        raise ValueError("Profile must contain exactly the documented fields")
    edge, server = [ipaddress.IPv4Address(p[k]) for k in ("edge_ipv4", "server_ipv4")]
    if edge == server or not all(any(a in n for n in PRIVATE) for a in (edge, server)):
        raise ValueError("Distinct private IPv4 endpoints required")
    lan = ipaddress.IPv4Network(p["trusted_lan"], strict=True)
    if lan.prefixlen < 24 or not any(lan.subnet_of(n) for n in PRIVATE):
        raise ValueError("Explicit private /24 or narrower operator subnet required")
    label = checked_text(p["site_name"], r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}", "site_name")
    v = {
        "EDGE_IPV4": str(edge), "SERVER_IPV4": str(server),
        "SITE_SLUG": checked_text(p["site_slug"], r"[a-z0-9][a-z0-9-]{0,47}", "site_slug"),
        "SITE_NAME": label, "SITE_NAME_UPPER": label.upper(),
        "ZIP_CODE": checked_text(p["zip_code"], r"[0-9]{5}", "zip_code"),
        "REGION_NAME": checked_text(p["region_name"], r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}", "region_name"),
        "REGION_ABBR": checked_text(p["region_abbr"], r"[A-Z]{2}", "region_abbr"),
        "SERVICE_NAMESPACE": checked_text(p["service_namespace"], r"[a-z][a-z0-9-]{0,47}", "service_namespace"),
        "CAPACITY_AH": number(p["capacity_ah"], 1, 10000, "capacity_ah"),
    }
    for key, low, high in (("map_longitude", -176, 176), ("map_latitude", -87.6, 87.6),
                           ("solar_latitude", -90, 90), ("legacy_latitude", -90, 90),
                           ("legacy_longitude", -180, 180)):
        v[key.upper()] = number(p[key], low, high, key)
    hours = p["monthly_peak_sun_hours"]
    if not isinstance(hours, list) or len(hours) != 12:
        raise ValueError("Twelve monthly peak sun hour reference values required")
    v["MONTHLY_PSH"] = "{" + ", ".join(str(i+1)+": "+number(x, 0, 24, "monthly_peak_sun_hours") for i, x in enumerate(hours)) + "}"
    ids = p["mppt_instances"]
    if not isinstance(ids, list) or len(ids) != 4 or any(type(x) is not int or not 0 <= x <= 65535 for x in ids) or len(set(ids)) != 4:
        raise ValueError("This source preview requires four distinct MPPT instance IDs")
    v.update({"MPPT_"+str(i+1): str(x) for i,x in enumerate(ids)})
    env = {"SF_OPERATOR_ORIGIN": "http://%s:8080" % edge,
           "SF_ANALYTICS_ORIGIN": "http://%s:9190" % server,
           "SF_ANALYTICS_PEER": str(server), "SF_TRUSTED_LAN": str(lan)}
    return v, env


def substitute(raw, v):
    def replace(match):
        name = match.group(1)
        if name not in v:
            raise ValueError("Unknown template token: " + name)
        return v[name]
    result = MARKER.sub(replace, raw)
    if "@@" in result:
        raise ValueError("Unresolved template marker")
    return result


def build(profile, output):
    v, env = values(profile)
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError("Choose a new output directory")
    for component in ("edge", "server", "protocol"):
        if output.is_relative_to(ROOT / component):
            raise ValueError("Output cannot be inside a source component")
    output.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".solar-render-", dir=output.parent))
    try:
        for component in ("edge", "server", "protocol"):
            for src in sorted((ROOT / component).rglob("*")):
                if src.is_symlink():
                    raise ValueError("Unexpected source symlink")
                if not src.is_file():
                    continue
                rel = src.relative_to(ROOT)
                parts = [x.replace("solar-node", v["SERVICE_NAMESPACE"], 1)
                         if x.startswith("solar-node-") else x for x in rel.parts]
                dst = work.joinpath(*parts)
                if src.suffix == ".in":
                    dst = dst.with_suffix("")
                    data = substitute(src.read_bytes().decode("utf-8"), v).encode("utf-8")
                else:
                    data = src.read_bytes()
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    raise ValueError("Duplicate rendered path: " + str(dst))
                dst.write_bytes(data)
                shutil.copymode(src, dst)
        ns = v["SERVICE_NAMESPACE"]
        copies = [
            ("protocol/storm_protocol.py", "edge/src/storm_protocol.py"),
            ("protocol/storm_protocol.py", "server/workers/"+ns+"-storm/storm_protocol.py"),
            ("protocol/map_assets.py", "edge/src/map_assets.py"),
            ("protocol/map_assets.py", "server/studio/map_assets.py"),
            ("protocol/map_assets.py", "server/workers/"+ns+"-map-v4/map_assets.py"),
            ("server/studio/mode_accounting.py", "server/workers/"+ns+"-mode-materialized.py"),
        ]
        for src, dst in copies:
            if (work / dst).exists():
                raise ValueError("Duplicate packaged shared module: " + dst)
            shutil.copy2(work / src, work / dst)
        (work / "edge" / "network.env").write_text("".join(k+"="+x+"\n" for k,x in env.items()), encoding="utf-8")
        count = 0
        for path in work.rglob("*.py"):
            compile(path.read_bytes(), str(path.relative_to(work)), "exec")
            count += 1
        work.rename(output)
        return count
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    count = build(json.loads(args.profile.read_text(encoding="utf-8")), args.output)
    print("Rendered and syntax-checked", count, "Python files. No services installed or started.")


if __name__ == "__main__":
    main()
