import importlib.util
import json
import os
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "prompt_retailer_tests", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)],
)
package = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = package
SPEC.loader.exec_module(package)

from prompt_retailer_tests.definition import DefinitionError, compile_definition, normalize
from prompt_retailer_tests.engine import draw
from prompt_retailer_tests.storage import DefinitionStore, JobSnapshots, VocabularyStore


def sample():
    return json.loads((ROOT / "contract" / "anima_example.json").read_text(encoding="utf-8"))


def compile_sample(data):
    return compile_definition(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def outcomes(text, data=None, **options):
    return draw(compile_sample(sample() if data is None else data), text, rng=Random(0), **options)


class DefinitionTests(unittest.TestCase):
    def test_normalization_uses_exact_tokens(self):
        self.assertEqual(
            normalize(" (sitting :+0.8), blue\u0085eyes, BLUE_EYES, (bench:.8),  "),
            ("sitting", "blue eyes", "BLUE_EYES", "(bench:.8)"),
        )

    def test_invalid_duplicate_and_missing_provider(self):
        with self.assertRaisesRegex(DefinitionError, "Duplicate JSON property"):
            compile_definition(b'{"schema_version":1,"schema_version":1}')
        data = sample()
        data["categories"][0]["candidates"][1]["provide"].remove("allow.bench")
        with self.assertRaisesRegex(DefinitionError, "no provider"):
            compile_sample(data)

    def test_unavailable_render_key_is_rejected(self):
        data = sample()
        data["categories"][2]["candidates"][0]["render_values"].clear()
        with self.assertRaisesRegex(DefinitionError, "render_values"):
            compile_sample(data)


class EngineTests(unittest.TestCase):
    def test_draw_projects_the_same_support_to_both_regions(self):
        data = sample()
        for category, candidate in zip(data["categories"], ("park", "sitting", "bench")):
            category["candidates"] = [option for option in category["candidates"] if option["id"] == candidate]
        result = outcomes("", data)
        output = dict(result.outputs)
        self.assertEqual(output["pose"], "sitting on bench")
        self.assertEqual(", ".join((output["location"], output["support_object"])), "park, bench")
        self.assertFalse(result.diagnostics)

    def test_single_support_is_rendered_into_the_pose(self):
        result = outcomes("(sitting:0.8), bench")
        self.assertEqual(dict(result.outputs)["location"], "park")
        self.assertEqual(dict(result.outputs)["pose"], "sitting on bench")
        self.assertEqual(dict(result.outputs)["support_object"], "")
        self.assertEqual([item.candidate for item in result.selections], ["park", "sitting", "bench"])

    def test_explicit_alias_covers_pose_but_keeps_background_bench(self):
        result = outcomes("(sitting on bench:0.8)")
        self.assertEqual(dict(result.outputs), {"location": "park", "pose": "", "support_object": "bench"})
        self.assertFalse(result.diagnostics)

    def test_conflict_and_unsatisfied_requirement_keep_independent_output(self):
        data = sample()
        data["categories"].append({"id": "style", "selection": "required",
                                   "candidates": [{"id": "ink", "prompt": "ink wash"}]})
        for external, code in (("classroom, sitting on bench", "NO_SOLUTION"),
                               ("park, sitting on bench, rock", "EXTERNAL_CONFLICT")):
            with self.subTest(external=external):
                result = outcomes(external, data)
                self.assertEqual(result.suppressed, ("location", "pose", "support_object"))
                self.assertEqual(dict(result.outputs)["style"], "ink wash")
                self.assertEqual(result.diagnostics[0]["code"], code)

    def test_complete_compound_and_partial_protection(self):
        data = sample()
        data["categories"].append({"id": "hair", "selection": "required",
                                   "candidates": [{"id": "braid", "prompt": "blonde hair, side braid"}]})
        result = outcomes("blonde hair, classroom, side braid", data)
        self.assertIn("hair", result.suppressed)
        self.assertEqual(result.diagnostics[0]["code"], "PARTIAL_MATCH")
        result = outcomes("blonde hair, side braid", data)
        self.assertIn(("hair", ""), result.outputs)
        self.assertTrue(next(item for item in result.selections if item.category == "hair").external)

    def test_search_limit_is_not_unsatisfiability(self):
        result = outcomes("sitting on bench", trial_limit=0)
        self.assertEqual(result.diagnostics[0]["code"], "SEARCH_LIMIT")

    def test_disabled_candidate_is_still_recognized_externally(self):
        data = sample()
        data["categories"][2]["candidates"][1]["enabled"] = False
        result = outcomes("bench, sitting", data)
        self.assertEqual(dict(result.outputs)["pose"], "sitting on bench")
        self.assertTrue(next(item for item in result.selections if item.category == "support_object").external)

    def test_renamed_categories_are_supported(self):
        data = sample()
        names = {"location": "setting", "pose": "gesture", "support_object": "prop"}
        for category in data["categories"]:
            category["id"] = names[category["id"]]
            for candidate in category["candidates"]:
                if "generate" in candidate:
                    candidate["generate"] = [names[name] for name in candidate["generate"]]
                if "render" in candidate:
                    candidate["render"]["from_category"] = names[candidate["render"]["from_category"]]
        binding = data["external_bindings"][0]
        binding["covers"] = names[binding["covers"]]
        binding["select"] = {names[name]: key for name, key in binding["select"].items()}
        self.assertEqual(dict(outcomes("sitting on bench", data).outputs),
                         {"setting": "park", "gesture": "", "prop": "bench"})


class StorageTests(unittest.TestCase):
    def test_job_snapshot_survives_edits_and_invalid_updates(self):
        with TemporaryDirectory() as folder:
            definitions = Path(folder)
            profile = definitions / "anima_example.json"
            profile.write_bytes((ROOT / "contract" / profile.name).read_bytes())
            original = profile.stat()
            jobs = JobSnapshots(DefinitionStore(definitions))
            jobs.start("before")
            profile.write_bytes(profile.read_bytes().replace(b'"prompt": "park"', b'"prompt": "wood"'))
            os.utime(profile, ns=(original.st_atime_ns, original.st_mtime_ns))
            jobs.start("after")
            self.assertEqual(dict(draw(jobs.get("before").get(profile.stem).definition, "bench").outputs)["location"], "park")
            self.assertEqual(dict(draw(jobs.get("after").get(profile.stem).definition, "bench").outputs)["location"], "wood")
            profile.write_text("[", encoding="utf-8")
            jobs.start("bad")
            self.assertEqual(jobs.get("bad").get(profile.stem).code, "INVALID_DEFINITION")
            self.assertIsNotNone(jobs.get("bad").get(profile.stem).definition)
            profile.unlink()
            jobs.start("deleted")
            self.assertEqual(jobs.get("deleted").get(profile.stem).code, "DEFINITION_NOT_FOUND")
            jobs.end("before")
            self.assertIsNone(jobs.get("before"))

    def test_vocabulary_is_a_set_and_retains_new_terms_after_a_failed_save(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "observed_prompts.json"
            store = VocabularyStore(path)
            path.write_text("[", encoding="utf-8")
            with self.assertRaises(DefinitionError):
                store.collect("blue eyes")
            path.write_text("[]", encoding="utf-8")
            store.collect("(sitting:0.8), sitting")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), ["blue eyes", "sitting"])


if __name__ == "__main__":
    unittest.main()
