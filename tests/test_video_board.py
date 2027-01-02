"""Run: python -m unittest discover -s tests (requires PyYAML and kubectl)."""
import base64
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
FOLDER = ROOT / "manifests" / "video-board"
sys.dont_write_bytecode = True
sys.path.insert(0, str(FOLDER))
import server  # noqa: E402


class ApiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = f"{folder.name}/board.db"
        self.http = server.serve(self.database, FOLDER / "index.html", 0)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(server.Handler.store.db.close)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def call(self, method, path, body=None, headers={"X-Board": "1"}):
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.http.server_port}{path}", data, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as answer:
                text = answer.read()
                return answer.status, json.loads(text) if text and path != "/" else text
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.loads(error.read())

    def test_a_document_is_written_changed_and_kept(self):
        self.assertEqual(self.call("PUT", "/api/videos/a", {"id": "x", "title": "Æble", "taste": 1})[0], 200)
        self.assertEqual(self.call("PATCH", "/api/videos/a", {"state": "idea", "taste": None})[0], 200)
        self.assertEqual(self.call("GET", "/api/videos/a"), (200, {"title": "Æble", "state": "idea"}))
        self.assertEqual(server.Store(self.database).get("videos", "a")["title"], "Æble")

    def test_the_board_answers_only_when_something_changed(self):
        self.call("PUT", "/api/videos/a", {"title": "A"})
        self.call("PUT", "/api/scripts/a", {"why": "long"})
        status, board = self.call("GET", "/api/board")
        self.assertEqual(status, 200)
        self.assertEqual((board["videos"], board["research"], board["posts"]), ([{"title": "A", "id": "a"}], [], []))
        self.assertEqual(self.call("GET", f"/api/board?rev={board['rev']}")[0], 204)
        self.call("PATCH", "/api/videos/a", {"title": "B"})
        self.assertEqual(self.call("GET", f"/api/board?rev={board['rev']}")[0], 200)

    def test_deleting_a_video_takes_its_script_and_thread_along(self):
        self.call("PUT", "/api/videos/a", {"title": "A"})
        self.call("PUT", "/api/scripts/a", {"why": "x"})
        self.call("PUT", "/api/posts/p1", {"video": "a"})
        self.call("PUT", "/api/posts/p2", {"video": "b"})
        self.assertEqual(self.call("DELETE", "/api/videos/a")[0], 204)
        self.assertEqual(self.call("GET", "/api/scripts/a")[0], 404)
        self.assertEqual([p["id"] for p in self.call("GET", "/api/board")[1]["posts"]], ["p2"])

    def test_a_picture_is_served_as_an_image_and_stays_out_of_the_board(self):
        picture = {"type": "image/png", "data": base64.b64encode(b"\x89PNG bytes").decode()}
        self.call("PUT", "/api/videos/a", {"title": "A", "picture": True})
        self.assertEqual(self.call("PUT", "/api/pictures/a", picture)[0], 200)
        with urllib.request.urlopen(f"http://127.0.0.1:{self.http.server_port}/pictures/a", timeout=5) as answer:
            self.assertEqual((answer.headers["Content-Type"], answer.read()), ("image/png", b"\x89PNG bytes"))
        self.assertNotIn(picture["data"], json.dumps(self.call("GET", "/api/board")[1]))
        self.assertEqual(self.call("DELETE", "/api/videos/a")[0], 204)
        self.assertEqual(self.call("GET", "/pictures/a")[0], 404)

    def test_only_a_picture_is_taken_as_a_picture(self):
        data = base64.b64encode(b"<script>").decode()
        for doc in ({"type": "text/html", "data": data}, {"type": "image/svg+xml", "data": data}, {"type": "image/png"},
                    {"type": "image/png", "data": "not base64"}, {"type": "image/png", "data": 1}, {"type": ["image/png"], "data": data}):
            self.assertEqual(self.call("PUT", "/api/pictures/a", doc)[0], 400, doc)
        self.call("PUT", "/api/pictures/a", {"type": "image/png", "data": data})
        self.assertEqual(self.call("PATCH", "/api/pictures/a", {"type": "text/html"})[0], 400)
        self.assertEqual(self.call("GET", "/api/pictures/a")[1]["type"], "image/png")

    def test_a_discarded_item_leaves_the_board_with_its_thread_and_comes_back(self):
        self.call("PUT", "/api/videos/a", {"title": "A"})
        self.call("PUT", "/api/scripts/a", {"why": "x"})
        self.call("PUT", "/api/research/r", {"title": "R"})
        self.call("PUT", "/api/posts/p1", {"video": "a"})
        self.call("PUT", "/api/posts/p2", {"video": "r"})
        ids = lambda path: {kind: [d["id"] for d in docs] for kind, docs in self.call("GET", path)[1].items() if kind != "rev"}
        everything, nothing = {"videos": ["a"], "research": ["r"], "posts": ["p1", "p2"]}, {"videos": [], "research": [], "posts": []}
        self.assertEqual((ids("/api/board"), ids("/api/discarded")), (everything, nothing))
        self.call("PATCH", "/api/videos/a", {"discarded": "2026-12-30T08:00:00Z", "discardReason": "Been done"})
        self.assertEqual(ids("/api/board"), {"videos": [], "research": ["r"], "posts": ["p2"]})
        self.assertEqual(ids("/api/discarded"), {"videos": ["a"], "research": [], "posts": ["p1"]})
        self.assertEqual(self.call("GET", "/api/scripts/a"), (200, {"why": "x"}))
        self.call("PATCH", "/api/research/r", {"discarded": "2026-12-30T08:00:00Z"})
        self.assertEqual((ids("/api/board"), ids("/api/discarded")), (nothing, everything))
        for path in ("videos/a", "research/r"):
            self.call("PATCH", f"/api/{path}", {"discarded": None, "discardReason": None})
        self.assertEqual((ids("/api/board"), ids("/api/discarded")), (everything, nothing))

    def test_not_for_me_from_the_first_page_counts_as_discarded(self):
        self.call("PUT", "/api/videos/a", {"title": "A", "taste": -1})
        self.assertEqual(self.call("GET", "/api/board")[1]["videos"], [])
        self.assertEqual([v["id"] for v in self.call("GET", "/api/discarded")[1]["videos"]], ["a"])

    def test_bad_requests_change_nothing(self):
        before = self.call("GET", "/api/board")
        self.assertEqual(self.call("PUT", "/api/videos/a", {"title": "A"}, headers={})[0], 403)
        self.assertEqual(self.call("DELETE", "/api/videos/a", headers={})[0], 403)
        self.assertEqual(self.call("PUT", "/api/videos/a", b"{")[0], 400)
        self.assertEqual(self.call("PUT", "/api/videos/a", [1])[0], 400)
        self.assertEqual(self.call("PATCH", "/api/videos/missing", {"title": "A"})[0], 404)
        self.assertEqual(self.call("PUT", "/api/other/a", {})[0], 404)
        self.assertEqual(self.call("GET", "/../server.py")[0], 404)
        self.assertEqual(self.call("GET", "/api/board"), before)

    def test_the_page_is_served(self):
        status, page = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"video board</title>", page)


class ManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = subprocess.check_output(["kubectl", "kustomize", str(FOLDER)], text=True)
        cls.objects = {obj["kind"]: obj for obj in yaml.safe_load_all(text)}

    def test_app_registration(self):
        app = yaml.safe_load((ROOT / "apps" / "video-board.yaml").read_text())
        self.assertEqual(app["spec"]["source"]["path"], "manifests/video-board")
        self.assertEqual(app["spec"]["destination"]["namespace"], self.objects["Namespace"]["metadata"]["name"])

    def test_the_data_outlives_the_app_and_has_one_writer(self):
        claim, deployment = self.objects["PersistentVolumeClaim"], self.objects["Deployment"]
        self.assertEqual(claim["spec"]["storageClassName"], "local-path-retain")
        self.assertEqual(claim["metadata"]["annotations"]["argocd.argoproj.io/sync-options"], "Prune=false,Delete=false")
        self.assertEqual((deployment["spec"]["replicas"], deployment["spec"]["strategy"]["type"]), (1, "Recreate"))

    def test_only_the_tailscale_proxy_gets_in_and_nothing_gets_out(self):
        policy = self.objects["NetworkPolicy"]["spec"]
        self.assertEqual(policy["policyTypes"], ["Ingress", "Egress"])
        self.assertFalse(policy.get("egress"))
        peers = [peer for rule in policy["ingress"] for peer in rule["from"]]
        self.assertEqual(peers, [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "tailscale"}}}])
        self.assertEqual(self.objects["Ingress"]["spec"]["ingressClassName"], "tailscale")

    def test_the_image_is_pinned_by_digest(self):
        (container,) = self.objects["Deployment"]["spec"]["template"]["spec"]["containers"]
        self.assertRegex(container["image"], r":[\w.-]+@sha256:[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
