"""Serve an existing review and publish decision changes on the local computer."""
import argparse
import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

from review_publish import publish, read, write


def edit_manifest(spec, edits):
    """Validate every posted edit against the cases already in the release."""
    if not isinstance(edits, list) or not edits:
        raise ValueError("没有要发布的修改。")
    cases = {f"{track['slug']}/{case['id']}": case for track in spec["tracks"]
             for case in track["cases"] if case.get("label")}
    seen = set()
    for pair in edits:
        if (not isinstance(pair, list) or len(pair) != 2 or
                not all(isinstance(v, str) for v in pair)):
            raise ValueError("审核修改格式无效。")
        key, choice = pair
        if key not in cases or key in seen or choice not in {"apply", "keep", "unresolved"}:
            raise ValueError("审核项目或状态无效。")
        seen.add(key)
    for key, choice in edits:
        cases[key]["status"] = choice
    return spec


def serve(bundle, port):
    root = bundle.resolve()
    if not (root / "review-manifest.json").is_file():
        raise ValueError("请选择 review_publish.py 生成的完整目录。")
    revisions = {root.name: root}
    lock = Lock()

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root.parent), **kwargs)

        def translate_path(self, path):
            resolved = Path(super().translate_path(path)).resolve()
            if any(revision == resolved or revision in resolved.parents
                   for revision in tuple(revisions.values())) and resolved.is_file():
                return str(resolved)
            return str(root / ".missing")

        def send_json(self, status, data):
            value = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(value)))
            self.end_headers()
            self.wfile.write(value)

        def do_POST(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if (self.path != "/publish-review" or self.headers.get("Origin") != f"http://{host}" or
                    self.headers.get("Host") != host):
                self.send_json(403, {"error": "请从本机审核页发布修订。"})
                return
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= 65536:
                    raise ValueError("无效的请求长度。")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict) or not isinstance(body.get("path"), str):
                    raise ValueError("无效的审核请求。")
                parts = unquote(urlsplit(body["path"]).path).strip("/").split("/")
                if len(parts) != 2 or parts[0] not in revisions or parts[1] != "index.html":
                    raise ValueError("找不到要编辑的版本。")
                previous = revisions[parts[0]]
                with lock, TemporaryDirectory(dir=root.parent) as temp:
                    spec = edit_manifest(read(previous / "review-manifest.json"), body.get("edits"))
                    name = f"{root.name}-edit-{uuid4().hex[:10]}"
                    spec["parent_revision"] = spec["revision"]
                    spec["revision"] = name
                    manifest = Path(temp) / "review-manifest.json"
                    write(manifest, spec)
                    publish(manifest, root.parent / name)
                    revisions[name] = root.parent / name
                self.send_json(200, {"url": f"/{quote(name)}/index.html"})
            except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
                self.send_json(400, {"error": str(exc)})

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/{quote(root.name)}/index.html", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        serve(args.bundle, args.port)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
