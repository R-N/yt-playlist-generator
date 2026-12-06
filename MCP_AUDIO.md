# Local audio comparison MCP server

The server runs locally over stdio on Linux/macOS; it does not listen on a network port. Install the project dependencies and the MCP SDK in the same Python environment, and install `fpcalc` (Chromaprint) and `ffmpeg` on `PATH`:

```bash
python -m pip install -r requirements.txt 'mcp>=1.26,<2'
```

Configure your MCP client to launch the server, replacing both paths with absolute paths to this checkout and that environment's Python:

```json
{
  "mcpServers": {
    "audio-comparison": {
      "command": "/absolute/path/to/python",
      "args": ["/absolute/path/to/yt-playlist-generator/audio_compare_mcp.py"]
    }
  }
}
```

Use `start_comparison` with an absolute `local_path` and either an absolute `candidate_path` or an 11-character `youtube_id` (not a URL). Poll `comparison_status` with the returned `job_id`; `cancel_comparison` stops an active job. One comparison runs at a time; jobs and results exist only while the server runs, and the oldest finished results are discarded after 100 jobs. Temporary YouTube downloads are removed after completion, failure, or cancellation. Obtain permission to download the candidate. Abrupt termination of the server or machine may leave an OS temporary directory behind.

Comparison evidence is approximate acoustic evidence, not proof of identity, source quality, or matching releases. Set `semantic` to `true` when starting a comparison to request optional model judgments; these are separate from acoustic evidence and can be uncertain or unavailable. Review results and listen before making a decision; this server does not modify, replace, or delete library files.

Semantic analysis starts the local CPU-only Music Flamingo server and can take substantial time and memory. It requires `llama.cpp/build/bin/llama-server`, `models/music-flamingo-Q2_K.gguf`, and `models/mmproj-music-flamingo-bf16.gguf` under `~/.local/share/yt-playlist-generator/`, plus `ffmpeg`. It samples at most three 15-second excerpts per recording; its comparison is based on model-generated descriptions, not a full-track or direct audio comparison. Missing dependencies or inference errors are returned in `semantic_analysis`. The installed Music Flamingo model is licensed for non-commercial research use only; verify its license and your intended use before enabling it.

For focused tests, run `python -m unittest test_audio_compare_mcp` from the repository root.
