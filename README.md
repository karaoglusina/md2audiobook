# md2audiobook

Convert markdown files into audiobooks using OpenAI's text-to-speech API.

Takes a structured markdown file, parses it into sections by headings, cleans the formatting for natural speech, and synthesizes each section into audio. The result is a single **MP3** (default) or a chaptered **M4B** (AAC in an MPEG-4 audiobook container with one chapter per markdown section).

## Setup

Requires [uv](https://docs.astral.sh/uv/) and an OpenAI API key.

```bash
uv sync
```

Set the key once using either:

- **`.env` file** in the project root (gitignored):

  ```bash
  echo 'OPENAI_API_KEY=sk-...' > .env
  ```

  Values are loaded automatically when you run the CLI or web app.

- **Your shell or OS environment** — the OpenAI client also reads `OPENAI_API_KEY` if it is already exported or set in your profile.

## Usage

### Web UI

```bash
uv run python web.py
```

Opens at http://127.0.0.1:5001. Drag and drop a markdown file, pick voice, model, and output format (MP3 or M4B), then Generate. Progress streams in real time; **M4B** requires **ffmpeg** and **ffprobe** on your PATH.

### CLI

```bash
uv run python md2audiobook.py "my_document.md"
```

### Options

| Flag | Description | Default |
|------|-------------|---------|
| `-o`, `--output` | Output file path | `<input_name>.mp3` or `.m4b` |
| `-f`, `--format` | `mp3` or `m4b` | `mp3` |
| `-v`, `--voice` | TTS voice | `onyx` |
| `-m`, `--model` | TTS model (`tts-1` or `tts-1-hd`) | `tts-1` |

### Voices

| Voice | Description |
|-------|-------------|
| `onyx` | Deep, authoritative — good for non-fiction narration |
| `nova` | Warm, clear female voice |
| `fable` | British-accented, expressive |
| `echo` | Neutral male voice |
| `shimmer` | Expressive female voice |
| `alloy` | Balanced, neutral |
| `ash` | Conversational male |
| `ballad` | Soft, melodic |
| `coral` | Warm, friendly |
| `sage` | Calm, measured |

### Examples

```bash
# Basic usage — outputs my_document.mp3
uv run python md2audiobook.py my_document.md

# Custom output path and voice
uv run python md2audiobook.py my_document.md -o audiobook.mp3 -v nova

# Use the cheaper (slightly lower quality) model
uv run python md2audiobook.py my_document.md -m tts-1

# Chaptered M4B (install ffmpeg first, e.g. brew install ffmpeg)
uv run python md2audiobook.py my_document.md -f m4b -o book.m4b
```

## How it works

1. **Parse** — Splits the markdown into sections based on heading structure (`#`, `##`, `###`, `####`)
2. **Clean** — Strips markdown formatting (bold, links, code blocks, etc.) for natural speech
3. **Chunk** — Splits long sections into chunks within OpenAI's 4096 character limit, breaking at paragraph and sentence boundaries
4. **Synthesize** — Sends each chunk to OpenAI TTS (`response_format` `mp3` or `aac`)
5. **Combine** — **MP3:** raw byte concatenation of chunk MP3s. **M4B:** ffmpeg concat of AAC chunks, then ffmpeg **ffmetadata** to embed one chapter per markdown section (titles reflect heading depth with indentation).

Chunk files are cached under `.audiobook_cache/<hash>_<voice>_<model>_mp3|aac/` next to the markdown file (for the web UI, beside the file under `uploads/`). Re-running with the same source bytes, voice, model, and format skips existing `chunk_NNNN.*` files.

Final files are tagged with **title** and **album** = the output filename (without extension), **artist** and **album artist** = `md2AudioBook`. M4B also sets the iTunes **media kind** to audiobook (`stik`).

### Chunk cache

TTS chunks live in `.audiobook_cache/` next to the markdown file (under `uploads/` in the web UI). To delete them:

```bash
# Remove every .audiobook_cache tree under the current directory
uv run python md2audiobook.py --clean-cache

# Only scan a specific folder (e.g. project uploads)
uv run python md2audiobook.py --clean-cache --cache-root uploads

# Preview without deleting
uv run python md2audiobook.py --clean-cache --dry-run
```

In the web app, use **Clear chunk cache** in the header (clears caches under `uploads/` only).

## Cost

OpenAI TTS pricing is per character:

| Model | Price | ~55K chars |
|-------|-------|------------|
| `tts-1` | $15 / 1M chars | ~$0.80 |
| `tts-1-hd` | $30 / 1M chars | ~$1.65 |

The tool prints a cost estimate before starting synthesis.
