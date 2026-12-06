"""Optional local Music Flamingo judgments; never recording identity evidence."""
import base64
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time


_INSTALL = Path.home() / ".local/share/yt-playlist-generator"
_SERVER = _INSTALL / "llama.cpp/build/bin/llama-server"
_MODEL = _INSTALL / "models/music-flamingo-Q2_K.gguf"
_PROJECTOR = _INSTALL / "models/mmproj-music-flamingo-bf16.gguf"
_CLIP_SECONDS = 15


class _UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def _request(socket_path, method, path, payload=None, timeout=120):
    connection = _UnixHTTP(socket_path, timeout)
    try:
        body = json.dumps(payload).encode() if payload is not None else None
        connection.request(method, path, body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        content = response.read()
        if response.status != 200:
            raise RuntimeError(f"model server HTTP {response.status}: {content.decode(errors='replace')[:1000]}")
        return json.loads(content)
    finally:
        connection.close()


def _chat(socket_path, content):
    reply = _request(socket_path, "POST", "/v1/chat/completions", {
        "messages": [{"role": "user", "content": content}],
        "temperature": 0, "max_tokens": 256,
    })
    choice = reply["choices"][0]
    text = choice["message"]["content"]
    if not text:
        raise RuntimeError("model returned an empty response")
    return {"text": text, "finish_reason": choice.get("finish_reason")}


def _starts(duration):
    if duration <= _CLIP_SECONDS:
        return [0.0]
    # Explicitly sampled coverage, not a whole-track or full-version judgment.
    last = max(0.0, duration - _CLIP_SECONDS)
    return sorted({0.0, round(last / 2, 2), round(last, 2)})


def analyze_audio(local_path, candidate_path, local_duration, candidate_duration):
    """Run a private CPU server on bounded excerpts and return its raw judgments."""
    result = {
        "status": "error", "model": _MODEL.name, "passages": [],
        "comparison": None,
        "limitations": [
            "Model output is an unverified judgment, not acoustic identity evidence; human listening is required.",
            "Only the listed excerpts were analyzed; unlisted audio was not heard by the model.",
            "A live performance, cover or rearrangement cannot be determined reliably from these excerpts alone.",
            "The comparison is based on model-generated descriptions, not direct simultaneous audio comparison.",
            "This model is licensed for non-commercial research use only; verify the installed model's license before use.",
        ],
    }
    prompt = ("Describe the audible music and instrumentation in this excerpt. "
              "Is there audible evidence of a live performance or an arrangement? "
              "State uncertainty; do not guess the artist, title, or whether it is a cover.")
    process = None
    try:
        with tempfile.TemporaryDirectory(prefix="music-flamingo-") as temp:
            socket_path = os.path.join(temp, "server.sock")
            with tempfile.TemporaryFile(mode="w+t") as logs:
                process = subprocess.Popen([
                    str(_SERVER), "-m", str(_MODEL), "--mmproj", str(_PROJECTOR),
                    "--host", socket_path, "--no-ui", "--offline", "-ngl", "0",
                    "--no-mmproj-offload", "-t", str(min(4, os.cpu_count() or 1)),
                    "-np", "1", "-c", "4096", "--no-context-shift", "--no-warmup",
                ], stdout=logs, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 120
                    while True:
                        if process.poll() is not None:
                            logs.seek(0)
                            raise RuntimeError(f"model server exited ({process.returncode}): {logs.read()[-2000:]}")
                        if time.monotonic() >= deadline:
                            raise TimeoutError("model server startup exceeded 120 seconds")
                        try:
                            _request(socket_path, "GET", "/health", timeout=2)
                            break
                        except (OSError, http.client.HTTPException, RuntimeError):
                            time.sleep(0.2)
                    for side, path, duration in (("local", local_path, local_duration),
                                                 ("candidate", candidate_path, candidate_duration)):
                        for start in _starts(duration):
                            clip = os.path.join(temp, "excerpt.wav")
                            subprocess.run([
                                "ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(start),
                                "-i", os.path.abspath(path), "-t", str(_CLIP_SECONDS),
                                "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", clip,
                            ], check=True, capture_output=True, timeout=60)
                            encoded = base64.b64encode(Path(clip).read_bytes()).decode("ascii")
                            answer = _chat(socket_path, [
                                {"type": "text", "text": prompt},
                                {"type": "input_audio", "input_audio": {"data": encoded, "format": "wav"}},
                            ])
                            result["passages"].append({
                                "recording": side, "start_seconds": start,
                                "end_seconds": min(duration, start + _CLIP_SECONDS), **answer,
                            })
                    descriptions = json.dumps(result["passages"], ensure_ascii=False)
                    result["comparison"] = _chat(socket_path, [{"type": "text", "text": (
                        "Compare these descriptions of excerpts from two recordings. Identify possible "
                        "similarities or differences in instrumentation, live setting and arrangement. "
                        "Could they be a cover or rearrangement? Explicitly say this is uncertain and "
                        "that descriptions alone cannot establish song or recording identity. "
                        "Do not invent details. Descriptions: " + descriptions
                    )}])
                    result["status"] = "complete"
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
    except (OSError, subprocess.SubprocessError, http.client.HTTPException, ValueError, KeyError, IndexError, RuntimeError) as exc:
        result["error"] = str(exc)
    return result
