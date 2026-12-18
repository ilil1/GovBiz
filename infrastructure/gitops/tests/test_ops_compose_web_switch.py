import copy
import unittest
from unittest.mock import patch

from infrastructure.compose.scripts import ops_compose_web_switch as web


class WebSwitchTests(unittest.TestCase):
    def setUp(self):
        self.replacements = {name: "/new/" + str(i) for i, name in enumerate(sorted(web.TARGETS))}
        mounts = [
            {"type": "bind", "source": "/old/" + str(i), "target": name}
            for i, name in enumerate(sorted(web.TARGETS))
        ]
        mounts += [
            {"type": "bind", "source": "/old/shared", "target": "/app/frontend/packages/shared"}
        ]
        mounts += [
            {"type": "volume", "source": "/vol/node" + str(i), "target": name}
            for i, name in enumerate(sorted(web.REQUIRED_VOLUMES))
        ]
        self.original = {
            "services": {"web": {"image": "test", "volumes": mounts}, "other": {"image": "keep"}}
        }
        self.target = copy.deepcopy(self.original)
        for item in self.target["services"]["web"]["volumes"]:
            if item["target"] in self.replacements:
                item["source"] = self.replacements[item["target"]]

    def test_only_three_binds_may_change(self):
        web._check_render(self.original, self.target, self.replacements)
        self.target["services"]["web"]["image"] = "different"
        with self.assertRaises(ValueError):
            web._check_render(self.original, self.target, self.replacements)

    def test_override_retains_bind_options(self):
        for item in self.original["services"]["web"]["volumes"]:
            if item["target"] in web.TARGETS:
                item["bind"] = {}
        override = web._override(self.original, self.replacements)
        for item in override["services"]["web"]["volumes"]:
            self.assertEqual(item["bind"], {})
            self.assertEqual(item["source"], self.replacements[item["target"]])

    def test_shared_and_dependency_volumes_must_remain(self):
        self.target["services"]["web"]["volumes"][-1]["source"] = "different"
        with self.assertRaises(ValueError):
            web._check_render(self.original, self.target, self.replacements)
        self.target = copy.deepcopy(self.original)
        self.target["services"]["web"]["volumes"] = self.target["services"]["web"]["volumes"][:-1]
        with self.assertRaises(ValueError):
            web._check_render(self.original, self.target, self.replacements)

    @patch.object(web, "WEB_SWITCH_VERIFIED", False)
    def test_disabled_without_touching_docker(self):
        with patch.object(web.helper.storage, "run") as run:
            with self.assertRaisesRegex(ValueError, "disabled"):
                web.switch("synthetic", "/new", "/tmp/override")
            run.assert_not_called()

    def test_changed_web_dependencies_are_rejected(self):
        with (
            patch.object(web.journal, "_file", return_value={"sha256": "a" * 64}),
            patch.object(
                web.helper.storage,
                "run",
                return_value=("b" * 64 + "  /app/frontend/web/package.json\n").encode(),
            ),
            self.assertRaisesRegex(ValueError, "dependencies differ"),
        ):
            web._check_manifest("c" * 64, "/new")

    def test_runtime_rejects_dependency_volume_change(self):
        def runtime(rendered):
            return {
                "Image": "sha256:test",
                "State": {"Running": True},
                "Mounts": [
                    {
                        "Type": item["type"],
                        "Source": item["source"],
                        "Destination": item["target"],
                        "RW": True,
                    }
                    for item in rendered["services"]["web"]["volumes"]
                ],
            }

        original = runtime(self.original)
        current = runtime(self.target)
        web._verify_runtime(current, original, self.replacements)
        current["Mounts"][-1]["Source"] = "/other/volume"
        with self.assertRaises(ValueError):
            web._verify_runtime(current, original, self.replacements)


if __name__ == "__main__":
    unittest.main()
