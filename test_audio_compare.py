"""Focused tests for acoustic alignment and its uncertainty."""
import random
import math
import os
import shutil
import struct
import tempfile
import wave
import unittest
from unittest.mock import patch

import audio_compare as ac
import audio_semantic


def fingerprint(seed, length=160):
    rng = random.Random(seed)
    return [rng.getrandbits(32) for _ in range(length)]


class CompareAudioTest(unittest.TestCase):
    def compare(self, local, candidate):
        with patch.object(ac, "_fingerprint", side_effect=[
            (len(local) * ac._STEP + 3, local),
            (len(candidate) * ac._STEP + 3, candidate),
        ]):
            return ac.compare_audio("local", "candidate")

    def test_identical_audio_is_evidence_not_identity(self):
        data = fingerprint(1)
        result = self.compare(data, data)
        self.assertEqual(result["assessment"], "similar_audio_detected")
        self.assertEqual(result["matched_sections"][0]["local_start_seconds"], 0)
        self.assertEqual(result["matched_sections"][0]["mean_bit_error"], 0)
        self.assertTrue(any("not proof" in item for item in result["limitations"]))

    def test_prefix_and_suffix(self):
        song = fingerprint(2)
        result = self.compare(song, fingerprint(3, 48) + song + fingerprint(4, 48))
        section = result["matched_sections"][0]
        self.assertAlmostEqual(section["candidate_start_seconds"], 48 * ac._STEP, places=1)
        self.assertEqual(result["unmatched_candidate"][0]["start_seconds"], 0)
        self.assertGreater(result["unmatched_candidate"][-1]["end_seconds"] - section["candidate_end_seconds"], 5)

    def test_unrelated_and_silence_are_inconclusive(self):
        for a, b in [(fingerprint(1), fingerprint(2)), ([0] * 160, [0] * 160)]:
            result = self.compare(a, b)
            self.assertEqual(result["assessment"], "inconclusive")
            self.assertEqual(result["matched_sections"], [])
            self.assertEqual(result["unmatched_local"], [])

    def test_reordered_sections(self):
        a, b = fingerprint(1), fingerprint(2)
        result = self.compare(a + b, b + a)
        sections = result["matched_sections"]
        self.assertEqual(len(sections), 2)
        self.assertGreater(sections[0]["candidate_start_seconds"], sections[1]["candidate_start_seconds"])

    def test_repeated_passage_is_not_claimed_twice(self):
        song = fingerprint(8)
        result = self.compare(song, song + song)
        self.assertEqual(len(result["matched_sections"]), 1)
        self.assertTrue(any("ambiguous" in item for item in result["limitations"]))


    @unittest.skipUnless(shutil.which("fpcalc"), "fpcalc is required")
    def test_actual_recording(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "recording.wav")
            rate = 11025
            rng = random.Random(42)
            frequencies = [rng.randrange(180, 1800) for _ in range(96)]
            samples = bytearray()
            for i in range(rate * 24):
                frequency = frequencies[i // (rate // 4) % len(frequencies)]
                value = int(12000 * math.sin(2 * math.pi * frequency * i / rate))
                samples.extend(struct.pack("<h", value))
            with wave.open(path, "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(rate)
                output.writeframes(samples)
            result = ac.compare_audio(path, path)
            self.assertEqual(result["assessment"], "similar_audio_detected")
            self.assertGreater(result["matched_sections"][0]["local_end_seconds"], 15)
    def test_semantic_analysis_is_opt_in_and_separate(self):
        data = fingerprint(11)
        with patch.object(ac, "_fingerprint", side_effect=[(30, data), (40, data)]), \
             patch.object(audio_semantic, "analyze_audio", return_value={
                 "status": "complete", "comparison": {"text": "Possibly live; uncertain."}
             }) as analyze:
            result = ac.compare_audio("local.wav", "candidate.wav", semantic=True)
        analyze.assert_called_once_with("local.wav", "candidate.wav", 30.0, 40.0)
        self.assertEqual(result["assessment"], "similar_audio_detected")
        self.assertEqual(result["semantic_analysis"]["status"], "complete")

    def test_semantic_sampling_and_failures_are_explicit(self):
        self.assertEqual(audio_semantic._starts(10), [0.0])
        self.assertEqual(audio_semantic._starts(45), [0.0, 15.0, 30])
        with patch.object(audio_semantic.subprocess, "Popen", side_effect=FileNotFoundError("missing runtime")):
            result = audio_semantic.analyze_audio("local", "candidate", 45, 45)
        self.assertEqual(result["status"], "error")
        self.assertIn("missing runtime", result["error"])
        self.assertEqual(result["passages"], [])

    def test_semantic_passages_use_both_audio_files(self):
        class Process:
            returncode = None
            def poll(self):
                return None
            def terminate(self):
                pass
            def wait(self, timeout=None):
                return 0

        with patch.object(audio_semantic.subprocess, "Popen", return_value=Process()), \
             patch.object(audio_semantic.subprocess, "run") as extract, \
             patch.object(audio_semantic, "_request", return_value={"status": "ok"}), \
             patch.object(audio_semantic.Path, "read_bytes", return_value=b"audio"), \
             patch.object(audio_semantic, "_chat", return_value={
                 "text": "uncertain", "finish_reason": "stop"
             }) as chat:
            result = audio_semantic.analyze_audio("first.wav", "second.wav", 10, 10)
        self.assertEqual(result["status"], "complete")
        self.assertEqual([p["recording"] for p in result["passages"]], ["local", "candidate"])
        self.assertEqual(extract.call_count, 2)
        self.assertIn(os.path.abspath("first.wav"), extract.call_args_list[0].args[0])
        self.assertIn(os.path.abspath("second.wav"), extract.call_args_list[1].args[0])
        self.assertEqual(chat.call_count, 3)
        self.assertEqual(chat.call_args_list[0].args[1][1]["type"], "input_audio")

if __name__ == "__main__":

    unittest.main()
