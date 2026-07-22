#!/usr/bin/env python3
"""Telegram audio-transcription bot — send a voice note or any audio/video file
and get back a speaker-diarized, timestamped transcript.

The whole point: **no 20 MB limit.** Telegram's Bot API refuses ``getFile``
above 20 MB, which is where most "transcribe my voice note" bots fall over on a
real recording. This bot talks to Telegram over **MTProto** (via Pyrogram), so
it downloads files up to ~2 GB — an hour-long meeting is no problem. It then
transcribes with Deepgram nova-2 (speaker diarization on) and replies with the
transcript inline, or as a ``.txt`` file when it's long.

Config comes from environment variables (a local ``.env`` is auto-loaded):

  TELEGRAM_API_ID        from https://my.telegram.org/apps
  TELEGRAM_API_HASH      from https://my.telegram.org/apps
  TELEGRAM_BOT_TOKEN     from @BotFather
  DEEPGRAM_API_KEY       from https://console.deepgram.com
  TELEGRAM_ALLOWED_USERS optional, comma-separated user IDs (allowlist)

Run:  python bot.py
"""
import asyncio
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from transcribe import transcribe

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# Pyrogram is chatty at INFO; keep our own logs readable.
logging.getLogger("pyrogram").setLevel(logging.WARNING)
log = logging.getLogger("transcriber")

API_ID = os.getenv("TELEGRAM_API_ID", "").strip()
API_HASH = os.getenv("TELEGRAM_API_HASH", "").strip()
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ALLOWED = {
    int(x) for x in os.getenv("TELEGRAM_ALLOWED_USERS", "").replace(" ", "").split(",") if x
}
# Telegram's sendMessage / editMessageText hard cap is 4096 chars; leave margin
# for the "📝 Transcript:" prefix. Longer transcripts go out as a .txt file.
TEXT_LIMIT = 3800

# Media types we handle. Documents are accepted too (people often send a
# recording as an uncompressed file), but only if the MIME type is audio/video.
MEDIA = filters.voice | filters.audio | filters.video | filters.video_note | filters.document


def _check_config() -> None:
    missing = [
        name
        for name, val in (
            ("TELEGRAM_API_ID", API_ID),
            ("TELEGRAM_API_HASH", API_HASH),
            ("TELEGRAM_BOT_TOKEN", BOT_TOKEN),
            ("DEEPGRAM_API_KEY", os.getenv("DEEPGRAM_API_KEY", "").strip()),
        )
        if not val
    ]
    if missing:
        print(
            "Missing required config: " + ", ".join(missing) + "\n"
            "Copy .env.example to .env and fill it in (see the README).",
            file=sys.stderr,
        )
        sys.exit(1)
    if not shutil.which("ffmpeg"):
        print("ffmpeg not found on PATH — install it (e.g. apt install ffmpeg).", file=sys.stderr)
        sys.exit(1)


app = Client(
    "telegram_transcriber",
    api_id=int(API_ID or 0),
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    # Transcripts are arbitrary speech, and Pyrogram parses Markdown by DEFAULT:
    # backticks and __double underscores__ in a transcript would be silently
    # eaten as formatting, so the user would receive text that differs from what
    # was actually said. A transcription bot must deliver verbatim — never parse.
    parse_mode=ParseMode.DISABLED,
)


def _allowed(message: Message) -> bool:
    """Open to everyone if no allowlist is set; otherwise gate by user ID."""
    if not ALLOWED:
        return True
    return bool(message.from_user and message.from_user.id in ALLOWED)


def _is_audioish(message: Message) -> bool:
    """A plain document only qualifies if its MIME type is audio/* or video/*."""
    if message.document is None:
        return True  # voice / audio / video / video_note are always fine
    mime = (message.document.mime_type or "").lower()
    return mime.startswith("audio/") or mime.startswith("video/")


@app.on_message(filters.command("start"))
async def on_start(_: Client, message: Message) -> None:
    await message.reply_text(
        "👋 Send me a voice note or any audio/video file and I'll return a "
        "speaker-diarized transcript.\n\n"
        "No size limit — long meetings and hour-long recordings are fine."
    )


@app.on_message(MEDIA)
async def on_media(_: Client, message: Message) -> None:
    if not _allowed(message):
        await message.reply_text("⛔ You're not authorized to use this bot.")
        return
    if not _is_audioish(message):
        return  # a non-audio document — silently ignore

    status = await message.reply_text("⏳ Downloading…")
    tmpdir = tempfile.mkdtemp(prefix="tg_transcribe_")
    try:
        # MTProto download — Pyrogram streams files up to ~2 GB, no Bot-API cap.
        path = await message.download(file_name=tmpdir + os.sep)
        if not path or not os.path.exists(path):
            await status.edit_text("⚠️ Could not download the file.")
            return

        await status.edit_text("🧠 Transcribing…")
        # transcribe() is blocking (ffmpeg + a synchronous HTTP upload); run it
        # off the event loop so the bot stays responsive to other chats.
        text, err = await asyncio.to_thread(transcribe, path)

        if err or not text:
            await status.edit_text(f"⚠️ Transcription failed: {err or 'empty result'}")
            return

        if len(text) <= TEXT_LIMIT:
            await status.edit_text("📝 Transcript:\n\n" + text)
        else:
            out = Path(tmpdir) / "transcript.txt"
            out.write_text(text, encoding="utf-8")
            header = text.splitlines()[0]
            await status.delete()
            await message.reply_document(str(out), caption=f"📝 Transcript — {header}")
    except Exception as exc:  # noqa: BLE001 — never let one message kill the bot
        log.exception("transcription failed")
        try:
            await status.edit_text(f"⚠️ Something went wrong: {exc}")
        except Exception:
            pass
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    _check_config()
    log.info("Starting Telegram transcription bot…")
    app.run()
