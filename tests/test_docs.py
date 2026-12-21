"""Public documentation (plan task 39): the pages build, nothing users can call is undocumented, and every example runs.

Each guide in ``guide/`` is run like a reader would, its code blocks in order, in a fresh folder with the sources faked
(``tests/docs_sandbox``). Words after a block's language say how to run it:

``file=NAME``    (yaml) save it under that name, and check it is a valid radar
``background``   start it and leave it running; it must still be running when the page ends
``starts-job``   its answer is a scan job; wait for the job to finish
``ci="TEXT"``    not run here, because it installs software or starts Docker; TEXT must be in the block and in ``ci.yml``

``PAPER_ID``, ``RUN_ID``, and ``JOB_ID`` stand for real IDs, and are filled in. A page that uses the server needs
``CAROUSEL_TEST_DATABASE_URL``, as ``test_postgres.py`` does. It uses the Redis database at ``CAROUSEL_TEST_REDIS_URL``, which
it **flushes**, or else fakeredis.
"""

import argparse
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from carousel import cli
from carousel.core.config import load_radar

REPO = Path(__file__).resolve().parents[1]
GUIDE = REPO / "guide"
URL = os.environ.get("CAROUSEL_TEST_DATABASE_URL")
REDIS_URL = os.environ.get("CAROUSEL_TEST_REDIS_URL")
sys.path.insert(0, str(REPO))
try:
    from scripts import build_docs
except ImportError:  # markdown (the [dev] extra)
    build_docs = None
BLOCK = re.compile(r"^```(\w*)([^\n]*)\n(.*?)^```$", re.M | re.S)


def blocks(text):
    """(language, options, code) for each fenced block."""
    for lang, info, code in BLOCK.findall(text):
        yield lang, dict((w.split("=", 1) + [""])[:2] for w in shlex.split(info)), code


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(what, check, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with contextlib.suppress(OSError):
            if check():
                return
        time.sleep(0.3)
    raise AssertionError(f"timed out waiting for {what}")


@contextlib.contextmanager
def fake_redis():
    from fakeredis import TcpFakeServer
    from redis import Redis

    server = TcpFakeServer(("127.0.0.1", free_port()), server_type="redis")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"redis://127.0.0.1:{server.server_address[1]}/0"
    try:
        with Redis.from_url(url) as r:
            try:
                r.client_info()  # a worker asks this first; redis-py 8.1 (the newest for Python 3.10) can't read the fake's answer
            except ValueError:
                raise unittest.SkipTest("this redis-py can't use fakeredis for a worker: set CAROUSEL_TEST_REDIS_URL") from None
        yield url
    finally:
        server.shutdown()
        server.server_close()


class Reader:
    """Runs a page's blocks in order, keeping the folder and the exported variables between them."""

    def __init__(self, home: Path) -> None:
        self.home = self.cwd = home
        self.files = home / ".docs-test"
        self.files.mkdir()
        self.port, self.job, self.procs = free_port(), "", []
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("CAROUSEL_", "OPENALEX_", "NCBI_", "ZOTERO_"))}
        self.env.update({
            "PATH": os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]]),
            "PYTHONPATH": str(REPO / "tests" / "docs_sandbox"), "CAROUSEL_EMBEDDER": "hashing", "HF_HUB_OFFLINE": "1",
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{REPO}.insteadOf",  # cloning takes this checkout
            "GIT_CONFIG_VALUE_0": "https://github.com/aglucaci/Carousel.git"})

    def _id(self, sql):
        with contextlib.closing(sqlite3.connect(self.cwd / "carousel.db")) as db:
            return db.execute(sql).fetchone()[0]

    def fill(self, code):
        for word, get in (
                ("PAPER_ID", lambda: self._id("SELECT paper_id FROM recommendation_items ORDER BY run_id, rank")),
                ("RUN_ID", lambda: self._id("SELECT run_id FROM recommendation_runs ORDER BY started_at DESC")),
                ("JOB_ID", lambda: self.job)):
            if word in code:
                code = code.replace(word, get())
        code = code.replace("127.0.0.1:8000", f"127.0.0.1:{self.port}")
        code = code.replace("carousel api serve", f"carousel api serve --port {self.port}")
        code = code.replace("postgresql://user:pass@localhost/carousel", shlex.quote(URL or ""))
        return code.replace("redis://localhost:6379/0", getattr(self, "redis", ""))

    def run(self, lang, opts, code):
        if lang == "yaml":
            path = self.cwd / opts["file"]
            path.write_text(code, encoding="utf-8")
            load_radar(path)
            return ""
        code = self.fill(code)
        if lang == "python":
            args = [sys.executable, "-c", code]
        elif "background" in opts:
            log = open(self.files / f"{len(self.procs)}.log", "w+")
            self.procs.append((code, subprocess.Popen(shlex.split(code), cwd=self.cwd, env=self.env, stdout=log, stderr=log), log))
            if "api serve" in code:
                wait_for("the API", lambda: self.alive() and urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/v1/health"))
            return ""
        else:
            keep = self.files / "state"
            args = ["bash", "-euo", "pipefail", "-c", f"{code}\npwd > {shlex.quote(str(keep))}\nenv -0 >> {shlex.quote(str(keep))}"]
        r = subprocess.run(args, cwd=self.cwd, env=self.env, capture_output=True, text=True, timeout=300)
        if r.returncode:
            raise AssertionError(f"exit {r.returncode} from\n{code}\n{r.stdout[-2000:]}\n{r.stderr[-3000:]}")
        if lang == "bash":
            cwd, _, env = keep.read_text().partition("\n")
            self.cwd, self.env = Path(cwd), dict(x.split("=", 1) for x in env.split("\0") if "=" in x)
        if "starts-job" in opts:
            self.job = json.loads(r.stdout)["job_id"]
            url = f"http://127.0.0.1:{self.port}{json.loads(r.stdout)['status_url']}"

            def finished():
                self.alive()
                job = json.load(urllib.request.urlopen(url))
                if job["status"] == "failed":
                    raise AssertionError(job["error"])
                return job["status"] == "finished"
            wait_for("the scan", finished, 120)
        return r.stdout

    def alive(self):
        for code, p, log in self.procs:
            if p.poll() is not None:
                log.seek(0)
                raise AssertionError(f"stopped with {p.returncode}: {code}\n{log.read()[-3000:]}")
        return True

    def close(self):
        for _, p, log in self.procs:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            log.close()


class ExampleTests(unittest.TestCase):
    def read(self, name, **attrs):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d).resolve()
            for part in ("examples", "benchmarks", "openapi", "scripts", "guide"):
                shutil.copytree(REPO / part, home / part)
            shutil.copytree(REPO / "tests" / "fixtures", home / "tests" / "fixtures")
            shutil.copy(REPO / "CHANGELOG.md", home)
            reader = Reader(home)
            vars(reader).update(attrs)
            try:
                for i, (lang, opts, code) in enumerate(blocks((GUIDE / name).read_text(encoding="utf-8")), 1):
                    if "ci" in opts or lang == "text":
                        continue
                    self.assertIn(lang, ("bash", "python", "yaml"), f"{name}, block {i}: say what language it is")
                    try:
                        reader.run(lang, opts, code)
                    except Exception as exc:  # later blocks build on this one
                        self.fail(f"{name}, block {i}: {exc}")
                reader.alive()
            finally:
                reader.close()

    def test_every_guide(self) -> None:
        for path in sorted(GUIDE.glob("*.md")):
            if path.name != "server.md":
                with self.subTest(page=path.name):
                    self.read(path.name)

    @unittest.skipUnless(URL, "set CAROUSEL_TEST_DATABASE_URL to run the server guide")
    def test_server_guide(self) -> None:
        from redis import Redis

        from carousel.database import postgres

        postgres.downgrade(URL)
        try:
            with contextlib.nullcontext(REDIS_URL) if REDIS_URL else fake_redis() as redis_url:
                with Redis.from_url(redis_url) as r:
                    r.flushdb()
                self.read("server.md", redis=redis_url)
        finally:
            postgres.downgrade(URL)

    def test_blocks_not_run_here_are_run_by_ci(self) -> None:
        ci = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        for path in sorted(GUIDE.glob("*.md")):
            for _, opts, code in blocks(path.read_text(encoding="utf-8")):
                if "ci" in opts:
                    self.assertTrue(opts["ci"] in code and opts["ci"] in ci, f"{path.name}: {code}")

    def test_readme_commands_parse(self) -> None:
        """The README's examples may need files a reader has, so check only that each command and option exists."""
        n = 0
        for page in ("README.md", "examples/README.md"):
            for lang, _, code in blocks((REPO / page).read_text(encoding="utf-8")):
                for line in code.splitlines() if lang == "bash" else ():
                    for part in re.split(r"&&|\|", line.split(" #")[0]):
                        words = shlex.split(part)
                        if words[:1] == ["carousel"]:
                            n += 1
                            with self.subTest(page=page, command=part.strip()), contextlib.redirect_stderr(io.StringIO()) as err:
                                try:
                                    cli.build_parser().parse_args(words[1:])
                                except SystemExit:
                                    self.fail(err.getvalue())
        self.assertGreater(n, 15)


@unittest.skipUnless(build_docs, 'needs the [dev] extra: pip install -e ".[dev]"')
class BuildTests(unittest.TestCase):
    def test_site_builds_with_everything_in_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "index.html").write_text("the dashboard")
            written = build_docs.build(Path(d))
            self.assertEqual({p.stem for p in written}, {s for _, group in build_docs.PAGES for s, _ in group})
            self.assertEqual((Path(d) / "index.html").read_text(), "the dashboard")
            text = {p.stem: p.read_text(encoding="utf-8") for p in written}
        self.assertEqual({p.stem for p in GUIDE.glob("*.md")} - set(text), set())  # no guide is left out
        spec = json.loads(build_docs.OPENAPI.read_text(encoding="utf-8"))
        for method, path, _ in build_docs.operations(spec):
            self.assertIn(f'id="{build_docs.anchor(method + " " + path)}"', text["api"])
        for parser, _ in build_docs.commands(cli.build_parser()):
            self.assertIn(f'id="{build_docs.anchor(parser.prog)}"', text["cli"])
        for page in text.values():
            self.assertNotIn("{: #", page)

    def test_anything_undocumented_fails_the_build(self) -> None:
        spec = {"paths": {"/api/v1/new": {"get": {"summary": "New"}}}}
        parser = argparse.ArgumentParser(prog="carousel")
        sub = parser.add_subparsers()
        sub.add_parser("bare")
        sub.add_parser("half", help="Half documented").add_argument("--flag")
        self.assertEqual(build_docs.undocumented(spec, parser), [
            "route GET /api/v1/new: no docstring", "command carousel bare: no help",
            "command carousel half: --flag FLAG has no help"])
        with mock_openapi(spec), self.assertRaisesRegex(build_docs.DocsError, "GET /api/v1/new"):
            build_docs.build(Path("/nonexistent"))

    def test_broken_links_are_found(self) -> None:
        pages = {"a": '<h2 id="x"></h2><a href="b.html#y"></a><a href="#x"></a>', "b": '<a href="c.html"></a>'}
        self.assertEqual(build_docs.broken_links(pages), ["a: broken link to b.html#y", "b: broken link to c.html"])


@contextlib.contextmanager
def mock_openapi(spec):
    with tempfile.TemporaryDirectory() as d:
        path, old = Path(d) / "openapi.json", build_docs.OPENAPI
        path.write_text(json.dumps(spec))
        build_docs.OPENAPI = path
        try:
            yield
        finally:
            build_docs.OPENAPI = old


if __name__ == "__main__":
    unittest.main()
