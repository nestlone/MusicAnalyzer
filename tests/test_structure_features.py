import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import prompts
from app.stages import rhythm, structure


class StructureFeaturesTests(unittest.TestCase):
    def context(self, structure=None):
        return types.SimpleNamespace(
            data={"prepare": {"mix_path": "mix.wav"},
                  "separate": {"stems": {"custom": "custom.wav", "drums": "drums.wav"}},
                  "structure": structure,
                  "instruments": {"status": "done", "targets": [
                      {"id": "ref1", "label": "鼓", "path": "ref.wav", "status": "done", "role": "reference"},
                      {"id": "failed", "path": "bad.wav", "status": "error", "role": "reference"}]}},
            emitter=Mock(), pipeline_cfg={"use_beatnet": True}, save_json=Mock())

    def run_rhythm(self, ctx):
        with patch.object(rhythm.audio, "load_mono", return_value=(np.zeros(22050), 22050)), \
             patch.object(rhythm, "_beat_track", return_value=(90., np.array([0., .7]))) as fallback, \
             patch.object(rhythm, "_beatnet_beats", return_value=[{"t": 0., "beat": 1}, {"t": .6, "beat": 2}]) as beatnet, \
             patch.object(rhythm, "_analyze_stem", return_value={"onset_count": 0}) as analyze:
            result = rhythm.run(ctx)
        return result, fallback, beatnet, analyze

    def normalize_structure(self, beat_positions):
        ctx = types.SimpleNamespace(
            data={"prepare": {"mix_path": "mix.wav", "duration": 3.}},
            pipeline_cfg={}, dir=Mock(return_value=Path("structure")), save_json=Mock())
        output = {"status": "done", "bpm": 120, "beats": [0, .5, 1, 1.5, 2],
                  "downbeats": [0, 2], "beat_positions": beat_positions,
                  "segments": [{"start": 0, "end": 3, "label": "verse"}]}
        with patch.object(structure, "run_worker", return_value=output):
            result = structure.run(ctx)
        ctx.save_json.assert_called_once_with("structure", result)
        return result

    def test_structure_preserves_cyclic_bar_positions(self):
        result = self.normalize_structure([1, 2, 3, 4, 1])
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["beat_positions"], [1, 2, 3, 4, 1])
        self.assertTrue(all(type(value) is int for value in result["beat_positions"]))

    def test_structure_rejects_invalid_bar_positions(self):
        for positions in ([], [1, 2], [1, 2, 3, 4, 0], [1, 2, 3, 4, 1.5],
                          [1, 2, 3, 4, float("nan")], [1, 2, 3, 4, True], 1):
            with self.subTest(positions=positions):
                result = self.normalize_structure(positions)
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["beat_positions"], [])
                self.assertEqual(result["beats"], [0, .5, 1, 1.5, 2])

    def test_structure_priority_dynamic_stems_and_references(self):
        result, fallback, beatnet, analyze = self.run_rhythm(self.context(
            {"status": "done", "bpm": 120, "beats": [0, .5, 1]}))
        self.assertEqual(result["global"]["source"], "allin1")
        fallback.assert_not_called()
        beatnet.assert_not_called()
        self.assertEqual(set(result["stems"]), {"custom", "drums"})
        self.assertEqual(set(result["references"]), {"ref1"})
        self.assertEqual(analyze.call_count, 3)

    def test_invalid_or_failed_structure_falls_back(self):
        for structure in ({"status": "blocked"}, {"status": "error"},
                          {"status": "done", "bpm": float("nan"), "beats": [0, 1]},
                          {"status": "done", "bpm": 120, "beats": [1, 0]}):
            result, fallback, beatnet, _ = self.run_rhythm(self.context(structure))
            fallback.assert_called_once()
            beatnet.assert_called_once()
            self.assertEqual(result["global"]["beat_source"], "BeatNet")
            self.assertEqual(result["global"]["tempo_source"], "librosa")

    def test_beatnet_failure_retains_librosa(self):
        ctx = self.context()
        with patch.object(rhythm, "_beatnet_beats", side_effect=RuntimeError("unavailable")), \
             patch.object(rhythm.audio, "load_mono", return_value=(np.zeros(10), 10)), \
             patch.object(rhythm, "_beat_track", return_value=(90., np.array([0., .7]))), \
             patch.object(rhythm, "_analyze_stem", return_value={}):
            result = rhythm.run(ctx)
        self.assertEqual(result["global"]["source"], "librosa")

    def test_empty_onsets_are_json_safe(self):
        librosa = types.SimpleNamespace(
            onset=types.SimpleNamespace(onset_strength=Mock(return_value=np.zeros(4)),
                                        onset_detect=Mock(return_value=[])),
            feature=types.SimpleNamespace(rms=Mock(return_value=np.array([[0.]]))))
        with patch.dict(sys.modules, {"librosa": librosa}), \
             patch.object(rhythm.audio, "load_mono", return_value=(np.zeros(10), 10)), \
             patch.object(rhythm, "_tempo", return_value=90.):
            result = rhythm._analyze_stem("silent.wav", np.array([0., .5, 1.]))
        self.assertIsNone(result["beat_aligned_ratio"])
        self.assertIsNone(result["syncopation_ratio"])
        json.dumps(result, allow_nan=False)

    def test_bounded_prompt_and_numbered_story_lyrics(self):
        block = prompts.build_features_block(
            {"global": {"beats": list(range(10000))}, "references": {"ref": {"onsets": [1], "onset_count": 1}}},
            None, None,
            structure={"status": "done", "bpm": 120, "beats": list(range(10000)),
                       "segments": [{"start": i, "end": i+1, "label": "x" * 500} for i in range(100)]},
            instruments={"status": "done", "targets": [{"id": "ref", "path": "private.wav", "role": "reference", "status": "done"}]})
        data = json.loads(block)
        self.assertEqual(len(data["structure"]["segments"]), 40)
        self.assertNotIn('"beats"', block)
        self.assertNotIn('"onsets"', block)
        self.assertNotIn("private.wav", block)
        self.assertIn("可重叠", block)
        self.assertIn("不代表", block)
        self.assertEqual(json.loads(prompts.build_features_block(None, None, None)), {})
        story = prompts.story_prompt("歌", 10, block, None,
                                     {"lines": [{"start": 2.5, "text": "原文"}]})
        self.assertIn("1 | 2.5 | 原文", story)
        self.assertIn("禁止编造", prompts.STORY_SYSTEM)


if __name__ == "__main__":
    unittest.main()
