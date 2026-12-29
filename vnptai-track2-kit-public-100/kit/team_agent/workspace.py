"""Task-local Code Mode state. Never deserialize executable data from a checkpoint."""
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.error import HTTPError


class Workspace:
    def __init__(self, root, module):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.module = module

    def _path(self, name, suffix):
        if not isinstance(name, str) or not re.fullmatch(r"[\w-]{1,64}", name):
            raise ValueError("Use a short name without an extension or directory")
        return self.root / (name + suffix)

    def _write(self, path, text):
        with tempfile.NamedTemporaryFile(dir=self.root, mode="w", encoding="utf-8", delete=False) as out:
            out.write(text)
        os.replace(out.name, path)
        return str(path)

    def checkpoint(self, name, data):
        return self._write(self._path(name, ".json"), json.dumps(data, ensure_ascii=False, allow_nan=False))

    def restore(self, name, default=None):
        path = self._path(name, ".json")
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

    def save_script(self, name, source):
        path = self._path(name, ".py")
        compile(source, str(path), "exec")
        return self._write(path, source)

    def read_script(self, name):
        return self._path(name, ".py").read_text(encoding="utf-8")

    def patch_script(self, name, old, new):
        source = self.read_script(name)
        if not old or source.count(old) != 1:
            raise ValueError("Patch must match exactly once. Check tools.read_script(name)")
        return self.save_script(name, source.replace(old, new, 1))

    def run_script(self, name):
        path = self._path(name, ".py")
        import tools
        scope = {"__name__": "__main__", "__file__": str(path), "tools": tools}
        exec(compile(self.read_script(name), str(path), "exec"), scope)
        return scope

    def batch_html(self, *, page_url, hrefs, cookie_file=None, cache=None):
        """Snapshot distinct same-origin GETs. Cache only on explicit request."""
        if isinstance(hrefs, (str, bytes)):
            raise ValueError("Pass an iterable of links")
        urls = dict.fromkeys(self.module.same_origin_url(page_url, link) for link in hrefs)
        pages, failed = {}, {}
        # Keep one small metadata file per URL so an interrupted batch can resume.
        for url in urls:
            path = None
            if cache is not None:
                import hashlib
                key = hashlib.sha256(json.dumps([url, str(cookie_file)]).encode()).hexdigest()
                path = self._path(cache, f".{key}.snapshot")
                if path.exists():
                    saved = json.loads(path.read_text(encoding="utf-8"))
                    if Path(saved["output_path"]).is_file():
                        pages[url] = saved
                        continue
            try:
                meta = self.module.inspect_html({"url": url, "cookie_file": cookie_file}, follow_redirects=False)
            except (OSError, ValueError) as exc:
                failed[url] = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
                continue
            if path is not None:
                self._write(path, json.dumps(meta, ensure_ascii=False))
            pages[url] = meta
        return pages, failed
