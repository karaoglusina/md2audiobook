# md2audiobook

Convert markdown files into audiobooks using OpenAI's text-to-speech API.

Takes a structured markdown file, parses it into sections by headings, cleans the formatting for natural speech, and synthesizes each section into audio. The result is a single MP3 file ready to listen to.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and an OpenAI API key.

```bash
uv sync
export OPENAI_API_KEY="sk-..."
```

## Usage

### Web UI

```bash
uv run python web.py
```

Opens at http://127.0.0.1:5001. Drag and drop a markdown file, pick a voice and model, and click Generate. Progress streams in real time and the MP3 is available for download when done.

### CLI

```bash
uv run python md2audiobook.py "my_document.md"
```

### Options

| Flag | Description | Default |
|------|-------------|---------|
| `-o`, `--output` | Output MP3 file path | `<input_name>.mp3` |
| `-v`, `--voice` | TTS voice | `onyx` |
| `-m`, `--model` | TTS model (`tts-1` or `tts-1-hd`) | `tts-1-hd` |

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
```

## How it works

1. **Parse** — Splits the markdown into sections based on heading structure (`#`, `##`, `###`, `####`)
2. **Clean** — Strips markdown formatting (bold, links, code blocks, etc.) for natural speech
3. **Chunk** — Splits long sections into chunks within OpenAI's 4096 character limit, breaking at paragraph and sentence boundaries
4. **Synthesize** — Sends each chunk to OpenAI TTS and saves the audio
5. **Combine** — Concatenates all audio chunks into a single MP3

Intermediate chunks are cached in a `.audiobook_tmp` directory, so interrupted runs can resume without re-synthesizing completed chunks.

## Cost

OpenAI TTS pricing is per character:

| Model | Price | ~55K chars |
|-------|-------|------------|
| `tts-1` | $15 / 1M chars | ~$0.80 |
| `tts-1-hd` | $30 / 1M chars | ~$1.65 |

The tool prints a cost estimate before starting synthesis.
