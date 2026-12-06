import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

import audio_compare_mcp as server


class ComparisonMCPTests(unittest.TestCase):
    def setUp(self):
        server._jobs.clear()

    def tearDown(self):
        server._jobs.clear()

    def test_youtube_id_only_and_exclusive_candidates(self):
        with tempfile.NamedTemporaryFile() as source:
            for candidate, video in (("", "https://youtube.com/watch?v=abcdefghijk"),
                                     (source.name, "abcdefghijk"), ("", "")):
                with self.subTest(candidate=candidate, video=video):
                    with self.assertRaises(ValueError):
                        server.start_comparison(source.name, candidate, video)

    def test_youtube_worker_uses_temporary_candidate_without_transcoding(self):
        compare = MagicMock(return_value={"assessment": "review"})
        downloader = MagicMock()
        downloader.__enter__.return_value = downloader
        downloader.extract_info.return_value = {"id": "abcdefghijk"}
        with tempfile.TemporaryDirectory() as directory:
            expected = str(Path(directory) / "candidate.webm")
            downloader.prepare_filename.return_value = expected
            factory = MagicMock(return_value=downloader)
            modules = {"audio_compare": types.SimpleNamespace(compare_audio=compare),
                       "yt_dlp": types.SimpleNamespace(YoutubeDL=factory)}
            with patch.dict("sys.modules", modules):
                result = server._worker({"local_path": "/original", "youtube_id": "abcdefghijk"}, directory)
            self.assertEqual(result, {"assessment": "review"})
            compare.assert_called_once_with("/original", expected, semantic=False)
            downloader.extract_info.assert_called_once_with(
                "https://www.youtube.com/watch?v=abcdefghijk", download=True)
            options = factory.call_args.args[0]
            self.assertTrue(options["ignoreconfig"])
            self.assertNotIn("postprocessors", options)
            self.assertEqual(options["outtmpl"], str(Path(directory) / "candidate.%(ext)s"))

    def test_semantic_is_passed_to_comparison(self):
        compare = MagicMock(return_value={"semantic_analysis": {"status": "complete"}})
        with patch.dict("sys.modules", {"audio_compare": types.SimpleNamespace(compare_audio=compare)}):
            result = server._worker({"local_path": "/a", "candidate_path": "/b", "semantic": True}, "/tmp")
        compare.assert_called_once_with("/a", "/b", semantic=True)
        self.assertEqual(result["semantic_analysis"]["status"], "complete")

    def test_collect_returns_evidence_and_removes_temporary_data(self):
        temporary = tempfile.TemporaryDirectory()
        process = MagicMock(returncode=0)
        process.communicate.return_value = (json.dumps({"matched_sections": []}), "")
        server._jobs["job"] = {"status": "running", "process": process}
        server._collect("job", process, temporary, {"local_path": "/a"})
        self.assertFalse(Path(temporary.name).exists())
        self.assertEqual(server.comparison_status("job")["result"], {"matched_sections": []})
        self.assertEqual(server.comparison_status("job")["status"], "completed")

    def test_cancelled_job_never_reports_result(self):
        temporary = tempfile.TemporaryDirectory()
        process = MagicMock(returncode=-15)
        process.communicate.return_value = ("", "interrupted")
        server._jobs["job"] = {"status": "cancelling", "process": process}
        server._collect("job", process, temporary, {})
        self.assertEqual(server.comparison_status("job"), {"job_id": "job", "status": "cancelled"})
        self.assertFalse(Path(temporary.name).exists())


if __name__ == "__main__":
    unittest.main()
