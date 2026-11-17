"""Modo local: escolha do llama.cpp, recomendação de modelos, download com retomada e o llama-server gerenciado."""
import io
import json
import os
import sys
import tarfile
import tempfile
import textwrap
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from harness import catalog as K  # noqa: E402
from harness import hardware as HW  # noqa: E402
from harness import local as L  # noqa: E402
from harness.agent import Runner  # noqa: E402
from harness.server import App  # noqa: E402

RELEASE = ["llama-b9000-bin-macos-arm64.tar.gz", "llama-b9000-bin-macos-x64.tar.gz",
           "llama-b9000-bin-ubuntu-x64.tar.gz", "llama-b9000-bin-ubuntu-arm64.tar.gz",
           "llama-b9000-bin-ubuntu-vulkan-x64.tar.gz", "llama-b9000-bin-ubuntu-cuda-12.8-x64.tar.gz",
           "cudart-llama-b9000-bin-ubuntu-cuda-12.8-x64.tar.gz", "llama-b9000-bin-ubuntu-cuda-13.5-x64.tar.gz",
           "cudart-llama-b9000-bin-ubuntu-cuda-13.5-x64.tar.gz", "llama-b9000-bin-win-cpu-x64.zip",
           "llama-b9000-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-12.4-x64.zip",
           "llama-b9000-bin-win-cuda-13.5-x64.zip", "cudart-llama-bin-win-cuda-13.5-x64.zip",
           "llama-b9000-bin-win-vulkan-x64.zip", "llama-b9000-bin-win-rocm-10.0-x64.zip"]


class ChooseAssetsTests(unittest.TestCase):
    def pick(self, **hw):
        return L.choose_assets(RELEASE, dict({"arch": "x64", "driver": "560.1", "gpu": ""}, **hw))

    def test_windows(self):
        self.assertEqual(self.pick(os="windows", vendor="nvidia", gpu="NVIDIA GeForce RTX 4060 Ti"),
                         ["llama-b9000-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-12.4-x64.zip"])
        self.assertEqual(self.pick(os="windows", vendor="nvidia", gpu="NVIDIA GeForce RTX 5070")[0],
                         "llama-b9000-bin-win-cuda-13.5-x64.zip")  # Blackwell precisa do CUDA 13
        self.assertEqual(self.pick(os="windows", vendor="amd"), ["llama-b9000-bin-win-vulkan-x64.zip"])
        self.assertEqual(self.pick(os="windows", vendor=None), ["llama-b9000-bin-win-cpu-x64.zip"])

    def test_linux_and_mac(self):
        self.assertEqual(self.pick(os="linux", vendor="nvidia", driver="590.2")[0],
                         "llama-b9000-bin-ubuntu-cuda-13.5-x64.tar.gz")
        self.assertEqual(self.pick(os="linux", vendor="nvidia")[1], "cudart-llama-b9000-bin-ubuntu-cuda-12.8-x64.tar.gz")
        self.assertEqual(self.pick(os="linux", vendor="amd"), ["llama-b9000-bin-ubuntu-vulkan-x64.tar.gz"])
        self.assertEqual(self.pick(os="linux", vendor=None, arch="arm64"), ["llama-b9000-bin-ubuntu-arm64.tar.gz"])
        self.assertEqual(self.pick(os="macos", vendor="apple", arch="arm64"), ["llama-b9000-bin-macos-arm64.tar.gz"])


class PickReleaseTests(unittest.TestCase):
    def test_skips_release_still_uploading(self):
        mac = {"os": "macos", "arch": "arm64", "vendor": "apple", "gpu": "Apple M6"}
        releases = [
            {"tag_name": "b9002", "assets": [{"name": "cudart-llama-bin-win-cuda-12.4-x64.zip"}]},  # recém-criada
            {"tag_name": "b9001", "draft": True, "assets": [{"name": "llama-b9001-bin-macos-arm64.tar.gz"}]},
            {"tag_name": "b9000", "prerelease": True, "assets": [{"name": n} for n in RELEASE]},  # como no GitHub
        ]
        tag, assets, options = L.pick_release(releases, mac)
        self.assertEqual((tag, options), ("b9000", [["llama-b9000-bin-macos-arm64.tar.gz"]]))
        self.assertEqual(L.pick_release(releases[:1], mac), (None, {}, []))

    def test_gpu_build_then_cpu_fallback(self):
        hw = {"os": "linux", "arch": "x64", "vendor": "amd"}
        _, _, options = L.pick_release({"tag_name": "b9000", "assets": [{"name": n} for n in RELEASE]}, hw)
        self.assertEqual(options, [["llama-b9000-bin-ubuntu-vulkan-x64.tar.gz"], ["llama-b9000-bin-ubuntu-x64.tar.gz"]])


class CatalogTests(unittest.TestCase):
    def test_recommendations_by_machine(self):
        top = lambda **hw: K.rank(dict({"gpu_bandwidth": 288}, **hw))[0]  # noqa: E731
        self.assertEqual(top(vram_gb=16, ram_gb=32)["id"], "qwen3.6-35b-a3b")  # 4060 Ti 16 GB: MoE
        self.assertEqual(top(vram_gb=24, ram_gb=64, gpu_bandwidth=936)["id"], "qwen3.8-27b")  # 3090: denso 27B
        mac = top(vram_gb=21.4, ram_gb=32, gpu_bandwidth=HW.apple_bandwidth("Apple M6"), unified_memory=True)
        self.assertEqual(mac["id"], "qwen3.6-35b-a3b")  # Mac de 32 GB: o MoE de 35B cabe na memória unificada
        small = top(vram_gb=0, ram_gb=16, gpu_bandwidth=0)
        self.assertEqual(small["id"], "qwen3.5-4b")
        self.assertTrue(small["recommended"])

    def test_tiers(self):
        rows = K.rank({"vram_gb": 16, "ram_gb": 32, "gpu_bandwidth": 288})
        tiers = [r["tier"] for r in rows]
        self.assertEqual(tiers, sorted(tiers))
        flash = next(r for r in rows if r["id"] == "qwen3.8-flash-next")
        self.assertFalse(flash["fits"])

    def test_dense_slow_when_offloaded(self):
        est = K.estimate(K.BY_ID["qwen3.8-27b"], {"vram_gb": 16, "ram_gb": 32, "gpu_bandwidth": 288})
        self.assertTrue(est["fits"])
        self.assertLess(est["speed"], K.GOOD_SPEED)


class HardwareTests(unittest.TestCase):
    def test_parse_nvidia_smi(self):
        g = HW.parse_nvidia_smi("NVIDIA GeForce RTX 4060 Ti, 16380, 15200, 572.16\n")[0]
        self.assertEqual((g["name"], g["vram_gb"], g["driver"]), ("NVIDIA GeForce RTX 4060 Ti", 16.0, "572.16"))
        self.assertEqual(HW.bandwidth_of(g["name"]), 288)
        self.assertEqual(HW.vendor_of("AMD Radeon RX 580 Series"), "amd")

    def test_detect_runs(self):
        hw = HW.detect()
        self.assertIn(hw["os"], ("linux", "windows", "macos"))
        self.assertGreater(hw["ram_gb"], 0)


class ModelFilesTests(unittest.TestCase):
    def test_split_and_mmproj(self):
        tree = [{"path": "UD-Q4_K_XL/M-UD-Q4_K_XL-00001-of-00002.gguf", "size": 5},
                {"path": "UD-Q4_K_XL/M-UD-Q4_K_XL-00002-of-00002.gguf", "size": 7},
                {"path": "MTP/mtp-M-Q4_K_M.gguf", "size": 1}, {"path": "M-Q8_0.gguf", "size": 9},
                {"path": "mmproj-F16.gguf", "size": 2}, {"path": "README.md", "size": 1}]
        files = L.model_files({"quants": ["UD-Q4_K_XL"], "vision": True}, tree)
        self.assertEqual([p for p, _ in files], ["UD-Q4_K_XL/M-UD-Q4_K_XL-00001-of-00002.gguf",
                                                 "UD-Q4_K_XL/M-UD-Q4_K_XL-00002-of-00002.gguf", "mmproj-F16.gguf"])
        self.assertEqual(L.model_files({"quants": ["Q4_K_M"], "vision": False}, tree), [])  # só o MTP tinha Q4_K_M


FAKE_SERVER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, sys
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    if "--version" in sys.argv:
        print("version: 9000 (fake)"); sys.exit(0)
    port = int(sys.argv[sys.argv.index("--port") + 1])
    ctx = int(sys.argv[sys.argv.index("-c") + 1])
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _json(self, d):
            b = json.dumps(d).encode(); self.send_response(200)
            self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
            self.end_headers(); self.wfile.write(b)
        def do_GET(self):
            if self.path == "/health": return self._json({"status": "ok"})
            if self.path == "/props": return self._json({"build_info": "b9000", "modalities": {"vision": False},
                                                         "default_generation_settings": {"n_ctx": ctx}})
            if self.path == "/v1/models": return self._json({"data": [{"id": "fake"}]})
            self.send_response(404); self.end_headers()
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            text = "argv=" + " ".join(sys.argv[1:]) if "argv" in body["messages"][-1]["content"] else "olá do modelo local"
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            for e in ({"choices": [{"index": 0, "delta": {"content": text}}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                      {"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": 5}}):
                self.wfile.write(b"data: " + json.dumps(e).encode() + b"\\n\\n")
            self.wfile.write(b"data: [DONE]\\n\\n")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
''')


def _tar(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeHub:
    """GitHub (versões do llama.cpp) e Hugging Face (modelos) falsos, com suporte a Range."""

    def __init__(self):
        self.blobs = {"/dl/llama-b9000-bin-ubuntu-x64.tar.gz": _tar({"llama-b9000/llama-server": FAKE_SERVER.encode()}),
                      "/test/model/resolve/main/T-Q4_K_M.gguf": os.urandom(300_000)}
        self.hits = []
        self.ignore_range = False
        self.fail_once = {"/test/model/resolve/main/T-Q4_K_M.gguf"}  # corta no meio na primeira vez
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                hub.hits.append((self.path, self.headers.get("Range")))
                base = f"http://127.0.0.1:{hub.server.server_address[1]}"
                if self.path == "/releases":
                    assets = [{"name": n[4:], "size": len(b), "browser_download_url": base + n}
                              for n, b in hub.blobs.items() if n.startswith("/dl/")]
                    return self._send(json.dumps({"tag_name": "b9000", "assets": assets}).encode())
                if self.path.startswith("/api/models/test/model/tree/main"):
                    return self._send(json.dumps([{"path": "T-Q4_K_M.gguf", "size": 300_000},
                                                  {"path": "README.md", "size": 3}]).encode())
                data = hub.blobs.get(self.path)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                start, end = 0, len(data) - 1
                rng = self.headers.get("Range")
                if rng and not hub.ignore_range:
                    a, b = rng.split("=")[1].split("-")
                    start, end = int(a), int(b) if b else len(data) - 1
                    self.send_response(206)
                else:
                    self.send_response(200)
                body = data[start:end + 1]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.path in hub.fail_once:
                    hub.fail_once.discard(self.path)
                    self.wfile.write(body[:100_000])  # a conexão "cai"
                    self.wfile.flush()
                    self.connection.close()
                    return
                self.wfile.write(body)

            def _send(self, body):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


class ParallelDownloadTests(unittest.TestCase):
    def setUp(self):
        self.hub = FakeHub()
        self.hub.fail_once = set()
        self.data = os.urandom(1_000_000)
        self.hub.blobs["/big.bin"] = self.data
        self.url = self.hub.url + "/big.bin"
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name) / "big.bin"
        self.old = (L.SEGMENT_MIN, L.CHUNK)
        L.SEGMENT_MIN, L.CHUNK = 100_000, 16_384

    def tearDown(self):
        L.SEGMENT_MIN, L.CHUNK = self.old
        self.hub.close()
        self.tmp.cleanup()

    def test_parallel_segments(self):
        got = []
        L.fetch_parallel(self.url, self.dest, len(self.data), got.append, parts=8)
        self.assertEqual(self.dest.read_bytes(), self.data)
        self.assertEqual(sum(got), len(self.data))
        ranges = [r for p, r in self.hub.hits if p == "/big.bin"]
        self.assertEqual(len(ranges), 8)  # 8 conexões, um pedaço cada
        self.assertFalse(self.dest.with_name("big.bin.part.json").exists())

    def test_resume_from_state_and_old_single_part(self):
        # um .part antigo, de uma conexão só (como o de quem atualizou no meio de um download)
        part = self.dest.with_name("big.bin.part")
        part.write_bytes(self.data[:300_000])
        self.assertEqual(L.partial_done(self.dest), 300_000)
        cancel = threading.Event()
        seen = []

        def on_bytes(n):
            seen.append(n)
            if sum(seen) > 200_000:
                cancel.set()  # interrompe no meio
        with self.assertRaises(L.LocalError):
            L.fetch_parallel(self.url, self.dest, len(self.data), on_bytes, cancel, parts=4)
        done = L.partial_done(self.dest)
        self.assertGreater(done, 300_000)
        self.assertLess(done, len(self.data))
        rest = []
        L.fetch_parallel(self.url, self.dest, len(self.data), rest.append, parts=4)
        self.assertEqual(self.dest.read_bytes(), self.data)
        self.assertEqual(done + sum(rest), len(self.data))  # nada baixado duas vezes

    def test_server_without_ranges_falls_back(self):
        self.hub.ignore_range = True
        got = []
        L.fetch_parallel(self.url, self.dest, len(self.data), got.append, parts=4)
        self.assertEqual(self.dest.read_bytes(), self.data)
        self.assertEqual(sum(got), len(self.data))


@unittest.skipIf(os.name == "nt", "o llama-server falso é um script com shebang")
class LocalFlowTests(unittest.TestCase):
    def setUp(self):
        self.hub = FakeHub()
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (L.RELEASES_URL, L.HF_URL)
        L.RELEASES_URL, L.HF_URL = self.hub.url + "/releases", self.hub.url
        self.model = {"id": "test-model", "name": "Teste", "repo": "test/model", "quants": ["Q4_K_M"], "size_gb": 0.0003,
                      "params_b": 1, "active_b": 1, "vision": False, "quality": 99, "ctx": 8192, "note": ""}
        K.CATALOG.append(self.model)
        K.BY_ID[self.model["id"]] = self.model
        self.work = Path(self.tmp.name) / "w"
        self.work.mkdir()
        self.app = App(Path(self.tmp.name) / "data", legacy_dir=None)
        self.app.local._hw = {"os": "linux", "arch": "x64", "vendor": None, "gpu": None, "vram_gb": 0,
                              "ram_gb": 16, "gpu_bandwidth": 0, "disk_free_gb": 100, "gpus": []}
        self.app.settings.update({"workdir": str(self.work), "mode": "auto", "num_ctx": 4096,
                                  "llama_server": ""})

    def tearDown(self):
        self.app.local.stop()
        K.CATALOG.remove(self.model)
        K.BY_ID.pop(self.model["id"], None)
        L.RELEASES_URL, L.HF_URL = self.old
        self.hub.close()
        self.tmp.cleanup()

    def wait_job(self, key):
        end = time.time() + 20
        while time.time() < end:
            job = self.app.local.jobs.get(key)
            if job and job["status"] != "running":
                return job
            time.sleep(0.05)
        self.fail("tarefa não terminou")

    def test_install_download_and_chat(self):
        self.assertEqual(self.app.settings["backend"], "local")  # instalação nova já vem no modo local
        m = self.app.local
        m.install()
        job = self.wait_job("llama.cpp")
        self.assertEqual(job["status"], "done", job["error"])
        self.assertTrue(m.llama_server().endswith("llama-server"))

        m.download("test-model")
        job = self.wait_job("test-model")
        self.assertEqual(job["status"], "error")  # a conexão caiu no meio
        part = m.model_dir("test-model") / "T-Q4_K_M.gguf.part"
        self.assertEqual(part.stat().st_size, 100_000)
        m.download("test-model")  # tenta de novo: continua de onde parou
        job = self.wait_job("test-model")
        self.assertEqual(job["status"], "done", job["error"])
        self.assertIn("bytes=100000-", [r for _, r in self.hub.hits if r])
        data = (m.model_dir("test-model") / "T-Q4_K_M.gguf").read_bytes()
        self.assertEqual(data, self.hub.blobs["/test/model/resolve/main/T-Q4_K_M.gguf"])

        self.app.pick_default_model()
        self.assertEqual(self.app.settings["local_model"], "test-model")
        s = self.app.store.create(str(self.work))
        r = Runner(s, self.app.settings, self.app.processes)
        s.runner = r
        r.start({"role": "user", "content": "mostre o argv"})
        end = time.time() + 30
        while s.runner is not None and time.time() < end:
            time.sleep(0.05)
        reply = s.messages[-1]["content"]
        self.assertIn("--jinja", reply)
        self.assertIn("-c 4096", reply)
        self.assertEqual(m.status()["state"], "ready")
        self.assertEqual(s.usage["num_ctx"], 4096)

        # trocar o contexto reinicia o servidor com o novo valor
        self.app.settings.update({"num_ctx": 8192})
        m.ensure_running("test-model", 8192)
        self.assertEqual(m.status()["ctx"], 8192)

    def test_clear_errors(self):
        with self.assertRaises(L.LocalError) as e:
            self.app.local.ensure_running("", 4096)
        self.assertIn("Modelos", str(e.exception))
        with self.assertRaises(L.LocalError):
            self.app.local.ensure_running("test-model", 4096)  # não baixado


if __name__ == "__main__":
    unittest.main()
