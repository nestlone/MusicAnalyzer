from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import runner


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input = self.root / "song.wav"
        self.input.write_bytes(b"audio")
        self.emitter = Mock()

    def run_with_stages(self, stages, *, allow_no_separation=False):
        cfg = {"pipeline": {"output_dir": str(self.root / "outputs"),
                             "allow_no_separation": allow_no_separation}}
        args = SimpleNamespace(config=None, outdir=None, input=str(self.input),
                               cancel_file=None, skip="", force=False)
        with patch.object(runner, "load_config", return_value=cfg), \
             patch.object(runner, "file_digest", return_value="input-digest"), \
             patch.object(runner, "stage_signature", side_effect=lambda ctx, stage: f"sig-{stage}"), \
             patch.object(runner, "ResultIndex"), \
             patch.object(runner, "Emitter", return_value=self.emitter), \
             patch.object(runner, "STAGES", stages):
            status = runner.run(args)
        return status, Path(cfg["pipeline"]["output_dir"])

    def test_default_pipeline_excludes_sam_and_ignores_legacy_settings(self):
        from app.config import load_config
        from app.cache import DEPENDENCIES, PIPELINE_KEYS

        self.assertNotIn("instruments", [stage_id for stage_id, _, _ in runner.STAGES])
        self.assertNotIn("instruments", DEPENDENCIES)
        self.assertNotIn("instruments", DEPENDENCIES["rhythm"])
        self.assertNotIn("instruments", DEPENDENCIES["emotion"])
        self.assertNotIn("instruments", DEPENDENCIES["story"])
        self.assertNotIn("instruments", PIPELINE_KEYS)
        config_path = self.root / "legacy-config.json"
        config_path.write_text(json.dumps({"pipeline": {
            "enable_instruments": True, "sam_model": "old", "sam_revision": "old",
            "sam_chunk_seconds": 30, "sam_overlap_seconds": 2,
        }}), encoding="utf-8")
        cfg = load_config(config_path)
        self.assertNotIn("enable_instruments", cfg["pipeline"])
        self.assertNotIn("sam_model", cfg["pipeline"])
        self.assertNotIn("sam_revision", cfg["pipeline"])
        self.assertNotIn("sam_chunk_seconds", cfg["pipeline"])
        self.assertNotIn("sam_overlap_seconds", cfg["pipeline"])

    def test_new_results_omit_instruments(self):
        prepare = lambda ctx: {"mix_path": str(self.input), "duration": 3.0}
        _, output = self.run_with_stages([("prepare", "预处理", prepare)])
        result_path = next(output.glob("*/result.json"))
        result = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertNotIn("instruments", result)
        self.assertNotIn("instruments", result["stages"])

    def test_separate_fallback_is_persisted_and_reports_partial(self):
        prepare = lambda ctx: {"mix_path": str(self.input), "duration": 3.0}

        def fail_separation(ctx):
            raise RuntimeError("separator unavailable")

        code, output = self.run_with_stages(
            [("prepare", "预处理", prepare), ("separate", "分轨", fail_separation)],
            allow_no_separation=True,
        )
        result_path = next(output.glob("*/result.json"))
        result = json.loads(result_path.read_text(encoding="utf-8"))
        separate_path = result_path.parent / "separate.json"
        separate = json.loads(separate_path.read_text(encoding="utf-8"))

        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(separate["status"], "partial")
        self.assertNotIn("_signature", separate)
        self.assertEqual(separate["stems"], {"mix": str(self.input), "vocals": str(self.input)})
        self.emitter.done.assert_called_once_with("partial")
        self.assertTrue(any(call.args[:2] == ("separate", "partial")
                            for call in self.emitter.stage.call_args_list))

    def test_cancelled_stage_sets_final_event_status(self):
        stages = [("prepare", "预处理", lambda ctx: {"status": "cancelled"})]
        code, output = self.run_with_stages(stages)
        result_path = next(output.glob("*/result.json"))
        result = json.loads(result_path.read_text(encoding="utf-8"))

        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "cancelled")
        self.emitter.done.assert_called_once_with("cancelled")


if __name__ == "__main__":
    unittest.main()
