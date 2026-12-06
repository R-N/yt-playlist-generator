"""Local stdio MCP server for read-only audio comparisons."""

import atexit
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import uuid
from contextlib import redirect_stdout

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("audio-comparison")
_jobs = {}
_lock = threading.Lock()


def _local_file(value):
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_file():
        raise ValueError("Audio paths must be absolute paths to existing files")
    return str(path.resolve())


def _worker(request, directory):
    # Keep library logging off the stdio protocol and preserve source streams.
    with redirect_stdout(sys.stderr):
        from audio_compare import compare_audio

        candidate = request.get("candidate_path")
        if request.get("youtube_id"):
            from yt_dlp import YoutubeDL

            options = {
                "format": "bestaudio/best",
                "outtmpl": str(Path(directory) / "candidate.%(ext)s"),
                "noplaylist": True,
                "ignoreconfig": True,
                "quiet": True,
                "no_warnings": True,
            }
            with YoutubeDL(options) as downloader:
                info = downloader.extract_info(
                    "https://www.youtube.com/watch?v=" + request["youtube_id"],
                    download=True,
                )
                candidate = downloader.prepare_filename(info)
        return compare_audio(request["local_path"], candidate, semantic=request.get("semantic", False))


def _collect(job_id, process, temporary, request):
    try:
        output, error = process.communicate(json.dumps(request))
        temporary.cleanup()
        with _lock:
            job = _jobs[job_id]
            if job["status"] == "cancelling":
                job["status"] = "cancelled"
            elif process.returncode:
                job.update(status="failed", error=error.strip() or "Comparison process failed")
            else:
                try:
                    job.update(status="completed", result=json.loads(output))
                except json.JSONDecodeError:
                    job.update(status="failed", error="Comparison process returned invalid output")
    finally:
        temporary.cleanup()


def _stop(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _shutdown():
    with _lock:
        processes = [job["process"] for job in _jobs.values() if job["process"].poll() is None]
        threads = [job["thread"] for job in _jobs.values()]
    for process in processes:
        _stop(process)
    for thread in threads:
        thread.join()


atexit.register(_shutdown)


@mcp.tool()
def start_comparison(local_path: str, candidate_path: str = "", youtube_id: str = "", semantic: bool = False) -> dict:
    """Start a read-only comparison. Provide exactly one candidate path or YouTube video ID.

    A YouTube candidate is downloaded temporarily; no library files are modified.
    Set semantic=true to include optional model judgments, separate from acoustic evidence.
    Results are evidence for human review, not permission to replace or delete audio.
    """
    local_path = _local_file(local_path)
    if bool(candidate_path) == bool(youtube_id):
        raise ValueError("Provide exactly one of candidate_path and youtube_id")
    if youtube_id and not re.fullmatch(r"[A-Za-z0-9_-]{11}", youtube_id):
        raise ValueError("youtube_id must be an 11-character YouTube video ID, not a URL")
    request = {"local_path": local_path, "semantic": semantic}
    if candidate_path:
        request["candidate_path"] = _local_file(candidate_path)
    else:
        request["youtube_id"] = youtube_id

    with _lock:
        # ponytail: one worker limits CPU and memory; queue jobs if throughput matters.
        if any(job["status"] in ("running", "cancelling") for job in _jobs.values()):
            raise ValueError("A comparison is already running")
        while len(_jobs) >= 100:
            del _jobs[next(iter(_jobs))]
        temporary = tempfile.TemporaryDirectory(prefix="audio-compare-")
        try:
            process = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--worker", temporary.name],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, start_new_session=True,
            )
        except BaseException:
            temporary.cleanup()
            raise
        job_id = uuid.uuid4().hex
        thread = threading.Thread(target=_collect, args=(job_id, process, temporary, request), daemon=True)
        _jobs[job_id] = {"status": "running", "process": process, "thread": thread}
        thread.start()
    return {"job_id": job_id, "status": "running"}


@mcp.tool()
def comparison_status(job_id: str) -> dict:
    """Get a comparison's status and its structured evidence once completed."""
    with _lock:
        if job_id not in _jobs:
            raise ValueError("Unknown comparison job")
        return {"job_id": job_id, **{k: v for k, v in _jobs[job_id].items() if k not in ("process", "thread")}}


@mcp.tool()
def cancel_comparison(job_id: str) -> dict:
    """Stop a running comparison and its child processes; originals remain untouched."""
    with _lock:
        if job_id not in _jobs:
            raise ValueError("Unknown comparison job")
        job = _jobs[job_id]
        if job["status"] == "running" and job["process"].poll() is None:
            job["status"] = "cancelling"
            threading.Thread(target=_stop, args=(job["process"],), daemon=True).start()
        return {"job_id": job_id, "status": job["status"]}


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        try:
            result = _worker(json.load(sys.stdin), sys.argv[2])
            print(json.dumps(result, allow_nan=False))
        except Exception as exc:
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            sys.exit(1)
    else:
        mcp.run(transport="stdio")
