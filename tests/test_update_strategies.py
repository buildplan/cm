import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urljoin, urlparse

from backend.versioning import (
    ParsedTag,
    get_latest_tag,
    is_version_prefix_of,
    parse_image_registry,
    parse_tag,
    parse_version,
    resolve_update_strategy,
    split_image_ref,
)


class TestTagParsing(unittest.TestCase):
    def test_parse_tag_suffixes_and_prefixes(self):
        cases = {
            "18-alpine": ParsedTag("", (18,), "-alpine"),
            "18.3-alpine": ParsedTag("", (18, 3), "-alpine"),
            "18-alpine3.21": ParsedTag("", (18,), "-alpine3.21"),
            "18.3-alpine3.21": ParsedTag("", (18, 3), "-alpine3.21"),
            "3.12-slim-bookworm": ParsedTag("", (3, 12), "-slim-bookworm"),
            "1.2.3_alpine": ParsedTag("", (1, 2, 3), "_alpine"),
            "ee-20": ParsedTag("ee-", (20,), ""),
            "ee-1.10.2": ParsedTag("ee-", (1, 10, 2), ""),
            "ee-1.10.2-alpine": ParsedTag("ee-", (1, 10, 2), "-alpine"),
            "ee-v1.10.2-alpine": ParsedTag("ee-v", (1, 10, 2), "-alpine"),
            "v1.2.3": ParsedTag("v", (1, 2, 3), ""),
            "v1.2.3-alpine": ParsedTag("v", (1, 2, 3), "-alpine"),
            "amd64-1.2.3-alpine": ParsedTag("amd64-", (1, 2, 3), "-alpine"),
            "pg16-1.2.3-alpine3.21": ParsedTag("pg16-", (1, 2, 3), "-alpine3.21"),
            "release.1.2.3": ParsedTag("release.", (1, 2, 3), ""),
            "alpine3.21": ParsedTag("alpine", (3, 21), ""),
            "dev1.2.3": ParsedTag("dev", (1, 2, 3), ""),
            "1.2.3-rc.1": ParsedTag("", (1, 2, 3), "-rc.1"),
            "v1.2.3-rc.1": ParsedTag("v", (1, 2, 3), "-rc.1"),
            "18beta1-alpine": ParsedTag("", (18,), "beta1-alpine"),
            "1.2.3beta": ParsedTag("", (1, 2, 3), "beta"),
            "20": ParsedTag("", (20,), ""),
            "1.2.3.4": ParsedTag("", (1, 2, 3, 4), ""),
        }
        for tag, expected in cases.items():
            with self.subTest(tag=tag):
                self.assertEqual(parse_tag(tag), expected)

    def test_parse_tag_non_version_tags(self):
        for tag in ["latest", "alpine", "ee-latest", "stable"]:
            with self.subTest(tag=tag):
                self.assertIsNone(parse_tag(tag))
                self.assertEqual(parse_version(tag), (-1,))

    def test_parse_version_normalization_and_ordering(self):
        self.assertEqual(parse_version("18"), (18,))
        self.assertEqual(parse_version("18.0"), (18,))
        self.assertEqual(parse_version("18.0.0"), (18,))
        self.assertLess(parse_version("18.2"), parse_version("18.10"))
        self.assertEqual(parse_version("0"), parse_version("0.0"))
        self.assertLess(parse_version("0.0"), parse_version("0.0.1"))
        self.assertLess(parse_version("0.0.1"), parse_version("0.1"))
        self.assertLess(parse_version("0.1"), parse_version("1"))


class TestGetLatestTag(unittest.TestCase):
    def test_postgres_major_lock_with_alpine_suffix(self):
        tags = [
            "18-alpine",
            "18.1-alpine",
            "18.3-alpine",
            "18.3",
            "18.3-bookworm",
            "18.3-alpine3.21",
            "18.4-rc1-alpine",
            "18beta1-alpine",
            "19-alpine",
            "19.0-alpine",
        ]
        self.assertEqual(get_latest_tag(tags, "18-alpine", "major-lock"), "18.3-alpine")
        self.assertEqual(
            get_latest_tag(tags, "18.1-alpine", "major-lock"), "18.3-alpine"
        )

    def test_postgres_semver_with_alpine_suffix_and_date_guard(self):
        tags = [
            "18-alpine",
            "18.3-alpine",
            "19-alpine",
            "19.2-alpine",
            "19.9",
            "20.0-bookworm",
            "20250312-alpine",
        ]
        self.assertEqual(get_latest_tag(tags, "18-alpine", "semver"), "19.2-alpine")

    def test_prefixed_tags_pangolin_ee(self):
        tags = [
            "ee-1.10.2",
            "ee-1.10.5",
            "ee-1.11.0",
            "ee-1.10.6-rc1",
            "ee-2.0.0",
            "1.12.0",
            "2.5.0",
        ]
        self.assertEqual(get_latest_tag(tags, "ee-1.10.2", "major-lock"), "ee-1.11.0")
        self.assertEqual(get_latest_tag(tags, "ee-1.10.2", "minor-lock"), "ee-1.10.5")
        self.assertEqual(get_latest_tag(tags, "ee-1.10.2", "semver"), "ee-2.0.0")

    def test_prefixed_single_segment_and_precision_tiebreaker(self):
        tags = ["ee-20", "ee-20.2", "ee-21", "ee-21.0", "22.0"]
        self.assertEqual(get_latest_tag(tags, "ee-20", "major-lock"), "ee-20.2")
        self.assertEqual(get_latest_tag(tags, "ee-20", "semver"), "ee-21")

    def test_plain_single_segment_ee_pangolin(self):
        tags = ["20", "20.2", "21", "21.0", "20250312", "ee-22"]
        self.assertEqual(get_latest_tag(tags, "20", "major-lock"), "20.2")
        self.assertEqual(get_latest_tag(tags, "20", "semver"), "21")

    def test_minor_lock_variants(self):
        tags = [
            "1.2-alpine",
            "1.2.3-alpine",
            "1.2.9-alpine",
            "1.2.9",
            "1.3.0-alpine",
            "1.27-alpine",
            "1.27.3-alpine",
            "1.28.0-alpine",
        ]
        self.assertEqual(
            get_latest_tag(tags, "1.2.3-alpine", "minor-lock"), "1.2.9-alpine"
        )
        self.assertEqual(
            get_latest_tag(tags, "1.27-alpine", "minor-lock"), "1.27.3-alpine"
        )
        self.assertEqual(
            get_latest_tag(
                ["18-alpine", "18.3-alpine", "19-alpine"], "18-alpine", "minor-lock"
            ),
            "18.3-alpine",
        )

    def test_backwards_compatibility_and_v_prefix(self):
        self.assertEqual(
            get_latest_tag(["1.2.3", "1.2.4", "v1.2.4"], "1.2.3", "major-lock"),
            "1.2.4",
        )
        self.assertEqual(
            get_latest_tag(["1.2.3", "1.2.4", "v1.2.4"], "v1.2.3", "major-lock"),
            "v1.2.4",
        )
        self.assertEqual(
            get_latest_tag(["1.2.3", "v1.2.4"], "1.2.3", "major-lock"),
            "v1.2.4",
        )
        self.assertIsNone(get_latest_tag(["1.2.3", "1.2.4"], "latest", "semver"))
        self.assertIsNone(get_latest_tag(["1.2.3", "1.2.4"], "1.2.3", "digest"))


class TestImageAndStrategyResolution(unittest.TestCase):
    def test_split_image_ref(self):
        self.assertEqual(
            split_image_ref("localhost:5000/org/app:1.2.3"),
            ("localhost:5000/org/app", "1.2.3"),
        )
        self.assertEqual(
            split_image_ref("localhost:5000/org/app"),
            ("localhost:5000/org/app", "latest"),
        )
        self.assertEqual(
            split_image_ref("postgres:18-alpine@sha256:abc123"),
            ("postgres", "18-alpine"),
        )
        self.assertEqual(
            split_image_ref("ee-pangolin:20"),
            ("ee-pangolin", "20"),
        )

    def test_parse_image_registry(self):
        self.assertEqual(
            parse_image_registry("postgres:18-alpine"),
            ("registry-1.docker.io", "library/postgres", "18-alpine"),
        )
        self.assertEqual(
            parse_image_registry("docker.io/library/postgres:18-alpine"),
            ("registry-1.docker.io", "library/postgres", "18-alpine"),
        )
        self.assertEqual(
            parse_image_registry("docker.io/postgres:18-alpine"),
            ("registry-1.docker.io", "library/postgres", "18-alpine"),
        )
        self.assertEqual(
            parse_image_registry("docker.io/fosrl/pangolin:ee-1.10.2"),
            ("registry-1.docker.io", "fosrl/pangolin", "ee-1.10.2"),
        )
        self.assertEqual(
            parse_image_registry("ghcr.io/buildplan/cm:latest"),
            ("ghcr.io", "buildplan/cm", "latest"),
        )
        self.assertEqual(
            parse_image_registry("localhost:5000/org/app:1.2.3"),
            ("localhost:5000", "org/app", "1.2.3"),
        )

    def test_resolve_update_strategy_precedence_and_strict_repo(self):
        strategies = {
            "postgres:18-alpine": "minor-lock",
            "my-override-db": "semver",
            "postgres": "major-lock",
            "fosrl/pangolin": "minor-lock",
            "ee-pangolin": "major-lock",
            "pangolin": "semver",
        }
        # 1. Exact image_ref wins over container name and image_repo
        self.assertEqual(
            resolve_update_strategy(strategies, "postgres:18-alpine", "my-override-db"),
            "minor-lock",
        )
        # 2. Container name wins over image_repo
        self.assertEqual(
            resolve_update_strategy(
                strategies, "postgres:18.1-alpine", "my-override-db"
            ),
            "semver",
        )
        # 3. Tagless repo key works when container name differs
        self.assertEqual(
            resolve_update_strategy(strategies, "postgres:18.1-alpine", "my-pgdb"),
            "major-lock",
        )
        self.assertEqual(
            resolve_update_strategy(
                strategies, "docker.io/library/postgres:18-alpine", "my-pgdb"
            ),
            "major-lock",
        )
        # 4. Prefix-named image works via tagless repo
        self.assertEqual(
            resolve_update_strategy(strategies, "ee-pangolin:20", "pangolin-ee-node"),
            "major-lock",
        )
        # 5. Strict full repo: 'pangolin' does NOT match 'fosrl/pangolin',
        #    while 'fosrl/pangolin' matches 'docker.io/fosrl/pangolin:ee-1.10.2'
        self.assertEqual(
            resolve_update_strategy(
                {"pangolin": "semver"}, "fosrl/pangolin:ee-1.10.2", "my-tunnel"
            ),
            "digest",
        )
        self.assertEqual(
            resolve_update_strategy(
                strategies, "docker.io/fosrl/pangolin:ee-1.10.2", "my-tunnel"
            ),
            "minor-lock",
        )
        # 6. No substring leakage
        self.assertEqual(
            resolve_update_strategy(strategies, "postgres-exporter:1.0.0", "exporter"),
            "digest",
        )

    def test_is_version_prefix_of(self):
        self.assertTrue(is_version_prefix_of("18-alpine", "18.3-alpine"))
        self.assertTrue(is_version_prefix_of("1.27-alpine", "1.27.3-alpine"))
        self.assertFalse(is_version_prefix_of("18.1-alpine", "18.3-alpine"))
        self.assertFalse(is_version_prefix_of("18.3-alpine", "18.3-alpine"))
        self.assertFalse(is_version_prefix_of("latest", "18.3-alpine"))


class _FakeURL:
    def __init__(self, raw: str):
        self._raw = raw
        parsed = urlparse(raw)
        self.host = parsed.hostname

    def join(self, ref: str) -> "_FakeURL":
        return _FakeURL(urljoin(self._raw, ref))

    def __str__(self) -> str:
        return self._raw


def _build_monitor_module(tmp_dir: Path):
    fake_docker = types.ModuleType("docker")
    fake_docker.from_env = MagicMock()
    fake_docker.errors = types.SimpleNamespace(ImageNotFound=Exception)

    fake_httpx = types.ModuleType("httpx")
    fake_httpx.URL = _FakeURL
    fake_httpx.get = MagicMock()
    fake_httpx.post = MagicMock()

    fake_yaml = types.ModuleType("yaml")
    fake_yaml.safe_load = MagicMock(return_value={})

    patcher = patch.dict(
        sys.modules,
        {"docker": fake_docker, "httpx": fake_httpx, "yaml": fake_yaml},
    )
    patcher.start()
    sys.modules.pop("backend.monitor", None)
    monitor_mod = importlib.import_module("backend.monitor")
    monitor_mod.DATA_DIR = tmp_dir
    monitor_mod.CONFIG_F = tmp_dir / "config.yml"
    monitor_mod.STATE_DB = tmp_dir / "monitor_state.db"
    monitor_mod.LOG_F = tmp_dir / "container-monitor.log"
    return monitor_mod, fake_docker, fake_httpx, fake_yaml, patcher


class TestMonitorIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        from backend.state import StateManager

        StateManager._db_initialized = False
        (
            self.monitor_mod,
            self.fake_docker,
            self.fake_httpx,
            self.fake_yaml,
            self.patcher,
        ) = _build_monitor_module(self.tmp_path)

    def tearDown(self):
        sys.modules.pop("backend.monitor", None)
        self.patcher.stop()
        from backend.state import StateManager

        StateManager._db_initialized = False
        self.tmp.cleanup()

    def test_get_registry_tags_pagination_fallback_and_host_guard(self):
        def make_resp(status_code, json_data=None, headers=None):
            resp = MagicMock()
            resp.status_code = status_code
            resp.json.return_value = json_data or {}
            resp.headers = headers or {}
            return resp

        calls = []

        def fake_get(url, headers=None, timeout=10):
            calls.append(url)
            if url == "https://registry-1.docker.io/v2/":
                return make_resp(200)
            if (
                url
                == "https://registry-1.docker.io/v2/library/postgres/tags/list?n=1000"
            ):
                return make_resp(400)
            if url == "https://registry-1.docker.io/v2/library/postgres/tags/list":
                return make_resp(
                    200,
                    {"tags": ["18-alpine", "18.1-alpine"]},
                    {
                        "Link": '</v2/library/postgres/tags/list?last=18.1-alpine>; rel="next"'
                    },
                )
            if (
                url
                == "https://registry-1.docker.io/v2/library/postgres/tags/list?last=18.1-alpine"
            ):
                return make_resp(
                    200,
                    {"tags": ["18.3-alpine"]},
                    # Cross-host link MUST be ignored
                    {"Link": '<https://evil.example.com/v2/tags/list>; rel="next"'},
                )
            raise AssertionError(f"Unexpected URL: {url}")

        self.fake_httpx.get.side_effect = fake_get
        tags = self.monitor_mod.get_registry_tags("postgres:18-alpine")
        self.assertEqual(tags, ["18-alpine", "18.1-alpine", "18.3-alpine"])
        self.assertNotIn("https://evil.example.com/v2/tags/list", calls)

    def _make_container(self, name, image_ref, local_digest):
        c = MagicMock()
        c.name = name
        c.status = "running"
        c.logs.return_value = b""
        c.stats.return_value = {
            "cpu_stats": {"cpu_usage": {"total_usage": 0}, "system_cpu_usage": 0},
            "precpu_stats": {"cpu_usage": {"total_usage": 0}, "system_cpu_usage": 0},
            "memory_stats": {"usage": 0, "limit": 1},
            "networks": {},
        }
        c.image = MagicMock()
        c.image.tags = [image_ref]
        c.image.attrs = {
            "Architecture": "amd64",
            "Os": "linux",
            "RepoDigests": [f"postgres@{local_digest}"],
        }
        c.attrs = {
            "State": {},
            "RestartCount": 0,
            "Mounts": [],
            "Config": {"Image": image_ref},
        }
        return c

    def _run_monitor_cycle(self, containers, config_dict, tags, remote_digests_by_ref):
        self.monitor_mod.CONFIG_F.write_text("placeholder: true\n")
        self.fake_yaml.safe_load.return_value = config_dict

        client = MagicMock()
        client.containers.list.return_value = containers
        client.images.get_registry_data.side_effect = RuntimeError("no sdk lookup")
        self.fake_docker.from_env.return_value = client

        with (
            patch.object(self.monitor_mod, "get_registry_tags", return_value=tags),
            patch.object(
                self.monitor_mod,
                "get_remote_digests",
                side_effect=lambda ref, *_args: remote_digests_by_ref.get(ref, []),
            ),
        ):
            mon = self.monitor_mod.Monitor(force=True)
            mon.run()
            return mon.state

    def test_floating_tag_behind_vs_up_to_date(self):
        cfg = {
            "containers": {"update_strategies": {"postgres": "major-lock"}},
        }
        tags = ["18-alpine", "18.1-alpine", "18.3-alpine", "19.0-alpine"]

        # Behind: local digest differs from 18.3-alpine
        c_behind = self._make_container("my-pgdb", "postgres:18-alpine", "sha256:old")
        state = self._run_monitor_cycle(
            [c_behind],
            cfg,
            tags,
            {"postgres:18.3-alpine": ["sha256:new183"]},
        )
        self.assertEqual(
            state["container_issues"].get("my-pgdb"),
            "Updates: Update available: 18.3-alpine",
        )

        # Up to date: local 18-alpine digest matches remote 18.3-alpine digest
        c_current = self._make_container(
            "my-pgdb", "postgres:18-alpine", "sha256:new183"
        )
        state = self._run_monitor_cycle(
            [c_current],
            cfg,
            tags,
            {"postgres:18.3-alpine": ["sha256:new183"]},
        )
        self.assertNotIn("my-pgdb", state["container_issues"])
        self.assertEqual(
            state["updates"]["postgres_18-alpine"]["data"]["message"],
            "Up to date",
        )

    def test_single_major_tag_falls_back_to_digest_when_no_minor_tags(self):
        cfg = {
            "containers": {"update_strategies": {"postgres": "major-lock"}},
        }
        c = self._make_container("my-pgdb", "postgres:18-alpine", "sha256:old")
        state = self._run_monitor_cycle(
            [c],
            cfg,
            ["18-alpine"],
            {"postgres:18-alpine": ["sha256:rebuilt"]},
        )
        self.assertEqual(
            state["container_issues"].get("my-pgdb"),
            "Updates: Update available",
        )

    def test_ee_pangolin_and_fosrl_pangolin_minor_lock(self):
        cfg = {
            "containers": {
                "update_strategies": {
                    "ee-pangolin": "major-lock",
                    "fosrl/pangolin": "minor-lock",
                }
            },
        }
        c1 = self._make_container("tunnel-ee", "ee-pangolin:20", "sha256:d1")
        state1 = self._run_monitor_cycle(
            [c1],
            cfg,
            ["20", "20.2", "21.0"],
            {"ee-pangolin:20.2": ["sha256:d2"]},
        )
        self.assertEqual(
            state1["container_issues"].get("tunnel-ee"),
            "Updates: Update available: 20.2",
        )

        c2 = self._make_container(
            "tunnel-main", "fosrl/pangolin:ee-1.10.2", "sha256:d3"
        )
        state2 = self._run_monitor_cycle(
            [c2],
            cfg,
            ["ee-1.10.2", "ee-1.10.5", "ee-1.11.0"],
            {},
        )
        self.assertEqual(
            state2["container_issues"].get("tunnel-main"),
            "Updates: Update available: ee-1.10.5",
        )


if __name__ == "__main__":
    unittest.main()
