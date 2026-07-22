#!/usr/bin/env python3
"""Transcribe an audio file via Deepgram nova-2 with speaker diarization.

Reads ``DEEPGRAM_API_KEY`` from the environment (a ``.env`` file is loaded by
``bot.py`` before this runs), takes an audio-file path, normalizes it to 16 kHz
mono WAV with ffmpeg, and returns a diarized, timestamped Markdown transcript.
Standard library only — the Deepgram call is a plain ``urllib`` POST, no SDK.

Usage (standalone):  python transcribe.py <audio_path>
Programmatic:        text, err = transcribe(path)
"""
import os
import sys
import json
import subprocess
import tempfile
import urllib.request
import urllib.error

DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"
# nova-2 + diarization + smart formatting + automatic language detection.
PARAMS = (
    "model=nova-2&diarize=true&punctuate=true"
    "&paragraphs=true&smart_format=true&detect_language=true"
)
# Generous timeout so hour-long recordings finish (Deepgram is fast, but a
# 200 MB WAV upload over a slow link takes a while).
HTTP_TIMEOUT = 600


def read_key():
    return (os.environ.get("DEEPGRAM_API_KEY") or "").strip()


def to_wav(path):
    """Normalize any audio/video container to 16 kHz mono WAV for Deepgram."""
    fd, wav = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    subprocess.run(
        ["ffmpeg", "-i", path, "-ar", "16000", "-ac", "1", "-y", wav],
        capture_output=True, check=True,
    )
    return wav


def transcribe(path):
    """Return ``(markdown_transcript, None)`` on success, ``(None, error)`` on failure."""
    key = read_key()
    if not key:
        return None, "DEEPGRAM_API_KEY is not set"
    try:
        wav = to_wav(path)
    except FileNotFoundError:
        return None, "ffmpeg not found — install it (e.g. apt install ffmpeg)"
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode("utf-8", "replace")[-200:]
        return None, f"ffmpeg failed to decode the audio: {detail}"
    try:
        with open(wav, "rb") as fh:
            audio = fh.read()
        req = urllib.request.Request(
            f"{DEEPGRAM_URL}?{PARAMS}",
            data=audio,
            headers={"Authorization": f"Token {key}", "Content-Type": "audio/wav"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            res = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return None, f"Deepgram HTTP {exc.code}: {exc.read()[:200]!r}"
    except Exception as exc:  # noqa: BLE001 — surface any transport error to the caller
        return None, f"Deepgram request error: {exc}"
    finally:
        if os.path.exists(wav):
            os.remove(wav)

    return _format(res), None


def _format(res):
    """Turn Deepgram's JSON into a readable, speaker-labelled Markdown transcript."""
    channel = res["results"]["channels"][0]
    lang = channel.get("detected_language", "?")
    alt = channel["alternatives"][0]
    paras = alt.get("paragraphs", {}).get("paragraphs", [])
    duration = res.get("metadata", {}).get("duration", 0)

    lines = []
    for p in paras:
        speaker = p.get("speaker", 0) + 1  # 0-indexed -> 1-indexed
        start = int(p["start"])
        text = " ".join(s["text"] for s in p["sentences"])
        lines.append(f"[{start // 60:02d}:{start % 60:02d}] Speaker {speaker}: {text}")

    n_speakers = len({p.get("speaker", 0) for p in paras}) if paras else 1
    body = "\n\n".join(lines) if lines else (alt.get("transcript") or "(empty transcript)")
    header = (
        f"Duration: {int(duration // 60)} min {int(duration % 60)} s · "
        f"Speakers: {n_speakers} · Language: {lang}"
    )
    return f"{header}\n\n{body}"


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: transcribe.py <audio_path>", file=sys.stderr)
        sys.exit(2)
    out, err = transcribe(sys.argv[1])
    if err:
        print(err, file=sys.stderr)
        sys.exit(1)
    print(out)
