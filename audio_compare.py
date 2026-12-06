"""Local, non-destructive acoustic comparison using Chromaprint.

Fingerprint similarity is evidence of similar audio, not proof of recording,
performance, mastering or composition identity. No semantic model is used.
"""
import json
import subprocess
import os
from collections import Counter, defaultdict

# Chromaprint algorithm 2: 4096-sample frame, 2/3 overlap, 11025 Hz.
# https://github.com/acoustid/chromaprint/blob/master/src/fingerprinter_configuration.cpp
_STEP = 1365 / 11025
_WINDOW = 24
_MAX_BIT_ERROR = 7.0


def _fingerprint(path):
    result = subprocess.run(
        ["fpcalc", "-algorithm", "2", "-length", "0", "-raw", "-json", os.path.abspath(path)],
        capture_output=True, text=True, check=True,
    )
    data = json.loads(result.stdout)
    return float(data["duration"]), data["fingerprint"]


def _sections(first, second, first_duration, second_duration):
    """Find locally matching fingerprint runs, including reordered passages."""
    # Suppress very common hashes: silence and repeated material do not provide
    # reliable anchors. Repeated passages can consequently remain unresolved.
    positions = defaultdict(list)
    for j, value in enumerate(second):
        positions[value >> 20].append(j)
    votes = Counter()
    for i, value in enumerate(first):
        matches = positions.get(value >> 20, ())
        if len(matches) <= 40:
            votes.update(i - j for j in matches)

    # ponytail: cap candidate offsets to bound work; very repetitive recordings
    # may need a dedicated fingerprint index and more extensive alignment.
    candidates = []
    for offset, count in votes.most_common(80):
        if count < 3:
            break
        i, j = max(offset, 0), max(-offset, 0)
        size = min(len(first) - i, len(second) - j)
        if size < _WINDOW:
            continue
        errors = [(first[i + k] ^ second[j + k]).bit_count() for k in range(size)]
        total = sum(errors[:_WINDOW])
        good = []
        for k in range(size - _WINDOW + 1):
            if k:
                total += errors[k + _WINDOW - 1] - errors[k - 1]
            if total / _WINDOW <= _MAX_BIT_ERROR:
                good.append(k)
        if not good:
            continue
        start = previous = good[0]
        for current in good[1:] + [None]:
            if current is not None and current <= previous + _WINDOW:
                previous = current
                continue
            end = previous + _WINDOW
            a, b = i + start, j + start
            length = end - start
            # Near-constant fingerprints (e.g. silence) are not evidence.
            if len(set(first[a:a + length])) >= 8 and len(set(second[b:b + length])) >= 8:
                candidates.append((length, a, b, sum(errors[start:end]) / length))
            if current is not None:
                start = previous = current

    # Do not claim overlapping alternatives as separate matches. The longest
    # run wins; repeated passages are intrinsically ambiguous.
    selected = []
    for length, a, b, error in sorted(candidates, reverse=True):
        if any(a < x + n and x < a + length or b < y + n and y < b + length
               for n, x, y, _ in selected):
            continue
        selected.append((length, a, b, error))
    return [
        {"local_start_seconds": round(a * _STEP, 2),
         "local_end_seconds": round(min(first_duration, (a + length) * _STEP), 2),
         "candidate_start_seconds": round(b * _STEP, 2),
         "candidate_end_seconds": round(min(second_duration, (b + length) * _STEP), 2),
         "mean_bit_error": round(error, 2)}
        for length, a, b, error in sorted(selected, key=lambda item: item[1])
    ]


def _unmatched(sections, side, duration):
    intervals = sorted((s[f"{side}_start_seconds"], s[f"{side}_end_seconds"]) for s in sections)
    regions = []
    cursor = 0.0
    for start, end in intervals:
        if start > cursor:
            regions.append({"start_seconds": round(cursor, 2), "end_seconds": start})
        cursor = max(cursor, end)
    if cursor < duration:
        regions.append({"start_seconds": round(cursor, 2), "end_seconds": round(duration, 2)})
    return regions


def compare_audio(local_path: str, candidate_path: str, *, semantic: bool = False) -> dict:
    """Compare recordings without modifying either input; errors propagate to caller."""
    local_duration, local = _fingerprint(local_path)
    candidate_duration, candidate = _fingerprint(candidate_path)
    sections = _sections(local, candidate, local_duration, candidate_duration)
    result = {
        "method": "chromaprint_raw_algorithm_2",
        "local_duration_seconds": local_duration,
        "candidate_duration_seconds": candidate_duration,
        "matched_sections": sections,
        # Without an anchor, we cannot distinguish different audio from a
        # fingerprinting failure or a performance that fingerprints differently.
        "unmatched_local": _unmatched(sections, "local", local_duration) if sections else [],
        "unmatched_candidate": _unmatched(sections, "candidate", candidate_duration) if sections else [],
        "assessment": "similar_audio_detected" if sections else "inconclusive",
        "limitations": [
            "Fingerprint matches are not proof of identity; human review is required.",
            "Fingerprint timestamps and unmatched boundaries are approximate; the fingerprint has several seconds of analysis latency and does not cover the entire recording.",
            "Repeated passages can align ambiguously; not all alternatives are reported.",
            "Live performances, covers, rearrangements, edits, silence and short recordings may not match even when musically related.",
            "No conclusion about composition or version follows from fingerprint similarity.",
        ],
    }
    if semantic:
        from audio_semantic import analyze_audio
        result["semantic_analysis"] = analyze_audio(
            local_path, candidate_path, local_duration, candidate_duration)
    else:
        result["semantic_analysis"] = {"status": "not_requested"}
    return result
