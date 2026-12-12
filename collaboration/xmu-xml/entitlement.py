"""One read-only Elsevier entitlement check. Never fetch or print article content."""
import argparse
import http.client
import json
import os
import re
import sys
from urllib.parse import urlencode

DOIS = (
    "10.1006/jaer.1999.0423",
    "10.1006/jaer.2000.0698",
    "10.1016/j.aeolia.2012.02.002",
    "10.1016/j.apsoil.2016.01.017",
    "10.1016/j.fcr.2017.11.011",
)


def summary(code, payload):
    """Map by requested DOI, never by response position or a missing flag."""
    found = {doi: [] for doi in DOIS}
    if code == 200 and isinstance(payload, dict):
        root = payload.get("entitlement-response", {})
        docs = root.get("document-entitlement", []) if isinstance(root, dict) else []
        for doc in docs if isinstance(docs, list) else [docs]:
            if not isinstance(doc, dict):
                continue
            doi = str(doc.get("prism:doi", "")).strip().lower()
            if doi not in found:
                continue
            status = str(doc.get("@status", "")).strip().lower()
            value = str(doc.get("entitled", "")).strip().lower()
            if status == "found":
                answer = value if value in ("true", "false") else "unknown"
                found[doi].append(("found", answer))
            elif status in ("not_found", "notfound", "not found"):
                found[doi].append(("not_found", "unknown"))
    lines = ["XMU AUTH-01 RESULT", f"HTTP {code}"]
    for doi, matches in found.items():
        status, flag = matches[0] if len(matches) == 1 else ("unknown", "unknown")
        lines.append(f"{doi} {status} {flag}")
    return "\n".join(lines)


def valid_report(body):
    lines = body.strip().splitlines()
    if len(lines) != len(DOIS) + 2 or lines[0] != "XMU AUTH-01 RESULT":
        return False
    if not re.fullmatch(r"HTTP (?:[1-5][0-9]{2}|no_response)", lines[1]):
        return False
    for doi, line in zip(DOIS, lines[2:]):
        if line == doi + " unknown unknown":
            continue
        if lines[1] != "HTTP 200" or not re.fullmatch(
                re.escape(doi) + r" (?:found (?:true|false|unknown)|not_found unknown)", line):
            return False
    return True


def probe(key):
    # Fixed host, no automatic redirects, retries, request logging or body dumps.
    host = http.client.HTTPSConnection("api.elsevier.com", timeout=30)
    code, data = "no_response", None
    try:
        path = "/content/article/entitlement/?" + urlencode({"doi": ",".join(DOIS)}, safe="/,")
        host.request("GET", path, headers={"Accept": "application/json", "X-ELS-APIKey": key})
        response = host.getresponse()
        code = response.status
        if code == 200:
            raw = response.read(1024 * 1024 + 1)
            if len(raw) <= 1024 * 1024:
                data = json.loads(raw)
        if code == 429:
            print("请求限额已到。按服务端等待时间暂停同一配额的请求。", file=sys.stderr)
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        print("连接或响应解析异常，保留未知状态。", file=sys.stderr)
    finally:
        host.close()
    return summary(code, data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", action="store_true", help="Send one authorized request from this computer")
    if not parser.parse_args().query:
        print("仅预览，无网络请求。", *DOIS, sep="\n")
    else:
        key = os.environ.get("ELSEVIER_API_KEY", "").strip()
        if not key or not key.isascii() or not key.isprintable():
            sys.exit("未配置有效的本机 ELSEVIER_API_KEY，未发送请求。")
        print(probe(key))
