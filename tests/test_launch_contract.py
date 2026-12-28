"""Check the shared launch data and examples without contacting an API."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
import check_request as checker


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


class LaunchContract(unittest.TestCase):
    def test_rules_are_scoped_to_the_endpoint(self):
        example = load(ROOT / "presets/01-lockdown-only.json")
        reviewer = load(ROOT / "presets/08-reviewer-launch.json")
        rules = {"exam_tag": {"candidate": {"forbidden_sequences": ["--"], "forbidden_suffixes": ["-"],
                                           "stable_fragment": True}}}
        with patch.dict(checker.FIELDS, rules=rules):
            for value in ("quiz--1", "quiz-", 'a"b', "a<b", "a>b", "a`b", "a\x01b", "a\x7fb",
                          "a%20b", "a%22", "%C3%A9", "%E2%82%AC", "%F0%9F%98%80", "%C3%A9%80"):
                with self.subTest(value=value):
                    self.assertTrue(checker.check_body(dict(example, exam_tag=value)).problems)
                    self.assertFalse(checker.check_body(dict(reviewer, exam_tag=value), "reviewer").problems)
            for value in ("quiz-1", "%", "%41", "%0A", "%c3%a9", "%80", "%ED%A0%80", "%C0%AF", "%F4%90%80%80"):
                with self.subTest(value=value):
                    self.assertFalse(checker.check_body(dict(example, exam_tag=value)).problems)

    def test_setting_pairs_require_both_to_be_active(self):
        example = load(ROOT / "presets/01-lockdown-only.json")
        settings = example["exam_settings"]
        with patch.dict(checker.FIELDS, rules={"incompatible_settings": [["tabs", "disable_printing"]]}):
            self.assertTrue(checker.check_body(example).problems)
            settings["disable_printing"] = False
            self.assertFalse(checker.check_body(example).problems)
            settings.pop("disable_printing")
            self.assertFalse(checker.check_body(example).problems)

    def test_strict_app_levels(self):
        body = load(ROOT / "presets/06-companion-app-advanced.json")
        for level in (0, 1, 2, 3, -1, True, "2"):
            with self.subTest(level=level):
                body["exam_settings"]["strict_apps_validation"] = level
                report = checker.check_body(body)
                self.assertEqual(not report.problems, type(level) is int and level in (0, 1, 2))

    def test_reviewer_display_options(self):
        body = load(ROOT / "presets/08-reviewer-launch.json")
        options = {"show_help_icons": True, "ferpa_hide_names": False}
        report = checker.check_body(dict(body, display_options=options), "reviewer")
        self.assertEqual(report.problems + report.warnings, [])
        for value in ([], None, {"show_help_icons": 1}):
            self.assertTrue(checker.check_body(dict(body, display_options=value), "reviewer").problems)
        for extra in ({"display_options": {"unlisted": True}}, {"generate_info": {}}):
            self.assertTrue(checker.check_body({**body, **extra}, "reviewer").warnings)

    def test_launch_limits(self):
        for pattern, endpoint in (("01-*.json", "candidate"), ("08-*.json", "reviewer"),
                                  ("09-*.json", "live")):
            body = load(next((ROOT / "presets").glob(pattern)))
            self.assertEqual(checker.detect_endpoint(body), endpoint)
            limit = checker.EXPIRE_MAX[endpoint]
            self.assertFalse(checker.check_body(dict(body, expire=limit), endpoint).problems)
            for seconds in (0, limit + 1, False):
                self.assertTrue(checker.check_body(dict(body, expire=seconds), endpoint).problems)
            for key in checker.REQUIRED[endpoint]:
                subset = {k: v for k, v in body.items() if k != key}
                self.assertTrue(checker.check_body(subset, endpoint).problems)

    def test_postman_examples(self):
        collection = load(next((ROOT / "postman").glob("*.postman_collection.json")))
        examples = [item["request"] for group in collection["item"] for item in group["item"]
                    if item["request"]["url"]["raw"].endswith("/launch")]
        presets = sorted((ROOT / "presets").glob("*.json"))
        self.assertEqual(len(presets), 9)
        self.assertEqual(len(examples), len(presets))
        for preset, request in zip(presets, examples):
            with self.subTest(preset=preset.name):
                body = load(preset)
                endpoint = checker.detect_endpoint(body)
                self.assertFalse(checker.check_body(body, endpoint).problems)
                self.assertEqual(request["method"], "POST")
                self.assertEqual(request["url"]["raw"], "{{base_url}}" + checker.ENDPOINT_PATHS[endpoint])
                raw = request["body"]["raw"].replace("{{exam_host}}", "YOUR-HOST.example.com")
                self.assertEqual(json.loads(raw), body)

    def test_version_and_empty_environment(self):
        version = checker.FIELDS["version"]
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        for name in ("README.md", "docs/llm-handoff.md"):
            self.assertIn(version, (ROOT / name).read_text(encoding="utf-8"))
        folder = ROOT / "postman"
        info = load(next(folder.glob("*.postman_collection.json")))["info"]
        for field in ("name", "description"):
            self.assertIn("v" + version, info[field])
        env = load(next(folder.glob("*.postman_environment.json")))
        values = {v["key"]: v["value"] for v in env["values"]}
        for key in ("region", "api_key", "exam_host"):
            self.assertEqual(values[key], "")


if __name__ == "__main__":
    unittest.main()
