#!/usr/bin/env python3
"""netbox-catalog: NetBox is the service catalog; the status page and the launcher are generated from it.

A service is in the catalog when its NetBox service record carries the catalog tag. The catalog facts sit in
custom fields on that record (see README.md). This script reads them over the REST API with a read-only token
and writes generated blocks into the consumers' own files. Every write is a dry run with a diff first.

Commands:
  catalog   print the normalised catalog as JSON
  portal    rewrite the marked blocks in a TOML status-page file (dry run unless --write)

Standard library only (Python 3.11+). GET requests only.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import tempfile
import tomllib
import urllib.parse
import urllib.request

PREFIX = "catalog_"
AUTH_LABELS = {
    "authentik-forward-auth": "SSO gate",
    "authentik-oidc": "SSO login",
    "local-login": "local login",
    "api-token": "API token",
    "none": "no login",
}
TIER_ORDER = {"core": 0, "standard": 1, "best-effort": 2}


class CatalogError(Exception):
    pass


# ---------------------------------------------------------------- NetBox

def read_token(cfg: dict) -> str:
    tok = os.environ.get("NETBOX_TOKEN", "")
    if not tok:
        path = os.path.expanduser(cfg["netbox"].get("token_file", ""))
        if not path:
            raise CatalogError("no token: set NETBOX_TOKEN or netbox.token_file")
        st = os.stat(path)
        if st.st_mode & 0o077:
            raise CatalogError(f"token file {path} must not be readable by group or others (chmod 600)")
        with open(path, encoding="utf-8") as fh:
            tok = fh.read().strip()
    if not tok:
        raise CatalogError("token is empty")
    return tok


def fetch_services(cfg: dict) -> list[dict]:
    base = cfg["netbox"]["url"].rstrip("/")
    tag = cfg["netbox"].get("tag", "catalog")
    tok = read_token(cfg)
    url = f"{base}/api/ipam/services/?" + urllib.parse.urlencode({"tag": tag, "limit": 250})
    out: list[dict] = []
    while url:
        req = urllib.request.Request(url, headers={"Authorization": f"Token {tok}", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 (config URL, or a next link checked against it)
            data = json.load(resp)
        out.extend(data["results"])
        url = data.get("next")
        if url and not url.startswith(base + "/"):
            raise CatalogError(f"paging link leaves the configured NetBox ({base}); token not sent")
    return out


# ---------------------------------------------------------------- model

def _val(v):
    """Select fields come back as {"value": ..., "label": ...}; plain fields as the value."""
    if isinstance(v, dict) and "value" in v:
        return v["value"]
    return v


def normalise(raw: list[dict], cfg: dict) -> tuple[list[dict], list[str]]:
    """Turn NetBox service records into catalog entries. Returns (entries, problems)."""
    host_labels = cfg.get("hosts", {})
    entries, problems = [], []
    for s in raw:
        cf = {k[len(PREFIX):]: _val(v) for k, v in (s.get("custom_fields") or {}).items() if k.startswith(PREFIX)}
        parent = (s.get("parent") or {}).get("name") or ""
        e = {
            "id": s["id"],
            "title": cf.get("title") or "",
            "url": cf.get("url") or "",
            "purpose": (s.get("comments") or "").strip().splitlines()[0] if (s.get("comments") or "").strip() else "",
            "host": parent,
            "host_label": host_labels.get(parent, ""),
            "ports": s.get("ports") or [],
            "auth": cf.get("auth") or "",
            "backup_marker": cf.get("backup_marker") or "",
            "health_url": cf.get("health_url") or "",
            "monitoring": cf.get("monitoring") or "",
            "tier": cf.get("tier") or "",
            "section": cf.get("portal_section") or "",
            "launcher": cf.get("launcher") is not False,
            "owner": (s.get("owner") or {}).get("name") or "",
        }
        missing = [k for k in ("title", "url") if not e[k]]
        if missing:
            problems.append(f"service {s['id']} ({s.get('name')}): missing {', '.join(missing)}; skipped")
            continue
        entries.append(e)
    seen: dict[str, int] = {}
    for e in entries:
        if e["title"] in seen:
            problems.append(f"services {seen[e['title']]} and {e['id']} share the title {e['title']!r}; page keys apply to both")
        seen.setdefault(e["title"], e["id"])
    entries.sort(key=lambda e: (TIER_ORDER.get(e["tier"], 9), e["title"].lower()))
    return entries, problems


# ---------------------------------------------------------------- portal (TOML rows between markers)

BEGIN = re.compile(r"^(?P<indent>[ \t]*)# BEGIN netbox-catalog (?P<section>[\w-]+)\s*$")
END = "# END netbox-catalog {section}"


def toml_str(v: str) -> str:
    return json.dumps(v, ensure_ascii=False)


def toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(toml_value(x) for x in v) + "]"
    return toml_str(str(v))


def portal_desc(e: dict) -> str:
    parts = [e["purpose"]] if e["purpose"] else []
    if e["auth"]:
        parts.append(AUTH_LABELS.get(e["auth"], e["auth"]))
    if e["backup_marker"] and e["backup_marker"] != "none":
        if e["backup_marker"].endswith("LAST_OK"):
            parts.append("backup " + os.path.basename(os.path.dirname(e["backup_marker"])))
        else:
            parts.append("backup")
    return " · ".join(parts)


def portal_rows(entries: list[dict], section: str, extras: dict, indent: str) -> list[str]:
    lines: list[str] = []
    for e in entries:
        if e["section"] != section:
            continue
        row = {"name": e["title"], "url": e["url"], "desc": portal_desc(e)}
        if e["host_label"]:
            row["host"] = e["host_label"]
        if e["health_url"]:
            row["check"] = e["health_url"]
        for k, v in (extras.get(e["title"]) or {}).items():
            row[k] = v
        if lines:
            lines.append("")
        lines.append(f"{indent}[[page.section.row]]")
        lines.append(f"{indent}# netbox service {e['id']}; edit it in NetBox, not here")
        lines += [f"{indent}{k} = {toml_value(v)}" for k, v in row.items()]
    return lines


def render_portal(text: str, entries: list[dict], extras: dict) -> tuple[str, list[str]]:
    """Replace every marked block. Returns (new text, problems)."""
    src = text.splitlines()
    out: list[str] = []
    problems: list[str] = []
    seen: set[str] = set()
    i = 0
    while i < len(src):
        m = BEGIN.match(src[i])
        if not m:
            out.append(src[i])
            i += 1
            continue
        indent, section = m["indent"], m["section"]
        end = indent + END.format(section=section)
        j = i + 1
        while j < len(src) and src[j].rstrip() != end:
            j += 1
        if j == len(src):
            raise CatalogError(f"marker for section {section!r} has no matching end line")
        out.append(src[i])
        out += portal_rows(entries, section, extras, indent)
        out.append(src[j])
        seen.add(section)
        i = j + 1
    for sec in sorted({e["section"] for e in entries if e["section"]} - seen):
        problems.append(f"section {sec!r} has catalog entries but no marker in the file; not rendered")
    new = "\n".join(out) + ("\n" if text.endswith("\n") else "")
    try:
        tomllib.loads(new)
    except tomllib.TOMLDecodeError as exc:
        raise CatalogError(f"generated file is not valid TOML: {exc}") from exc
    return new, problems


def write_atomic(path: str, text: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".netbox-catalog-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------- CLI

def load_config(path: str) -> dict:
    with open(path, "rb") as fh:
        cfg = tomllib.load(fh)
    if not isinstance(cfg.get("netbox"), dict) or not cfg["netbox"].get("url"):
        raise CatalogError("config needs [netbox] url")
    for table in ("hosts", "portal"):
        if not isinstance(cfg.get(table, {}), dict):
            raise CatalogError(f"config: [{table}] must be a table")
    if not isinstance(cfg.get("portal", {}).get("rows", {}), dict):
        raise CatalogError("config: [portal.rows] must be a table")
    return cfg


def load_entries(args, cfg) -> tuple[list[dict], list[str]]:
    if args.from_json:
        with open(args.from_json, encoding="utf-8") as fh:
            raw = json.load(fh)
        raw = raw.get("results", raw) if isinstance(raw, dict) else raw
    else:
        raw = fetch_services(cfg)
    return normalise(raw, cfg)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", default="catalog.toml")
    ap.add_argument("--from-json", help="read service records from a saved API answer instead of NetBox (tests)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("catalog")
    p = sub.add_parser("portal")
    p.add_argument("--file", help="status-page TOML file (default: [portal] file in the config)")
    p.add_argument("--write", action="store_true", help="write the file; without it, print the diff only")
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
        entries, problems = load_entries(args, cfg)
        if args.cmd == "catalog":
            json.dump(entries, sys.stdout, indent=2, ensure_ascii=False)
            print()
        elif args.cmd == "portal":
            path = args.file or cfg.get("portal", {}).get("file")
            if not path:
                raise CatalogError("no portal file: pass --file or set [portal] file")
            with open(path, encoding="utf-8") as fh:
                old = fh.read()
            new, more = render_portal(old, entries, cfg.get("portal", {}).get("rows", {}))
            problems += more
            diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), path, path + " (generated)", lineterm=""))
            if not diff:
                print(f"{path}: no change ({len(entries)} catalog entries)", file=sys.stderr)
            elif args.write:
                write_atomic(path, new)
                print(f"{path}: written ({len(diff)} diff lines, {len(entries)} catalog entries)", file=sys.stderr)
            else:
                print("\n".join(diff))
                print(f"dry run: {path} not written; add --write", file=sys.stderr)
        for pr in problems:
            print("warning: " + pr, file=sys.stderr)
        return 0
    except (CatalogError, OSError, ValueError) as exc:
        print(f"netbox-catalog: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
