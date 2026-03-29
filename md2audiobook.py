#!/usr/bin/env python3
"""
md2audiobook - Convert markdown files to audiobooks using OpenAI TTS.

Parses markdown into sections, converts each to speech, and combines
them into a single audiobook file.
"""

import argparse
import hashlib
import re
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv(Path(__file__).resolve().parent / ".env")


# OpenAI TTS has a 4096 character limit per request
MAX_CHUNK_SIZE = 4096

# Built-in voices (Speech API): alloy, ash, ballad, coral, echo, fable, nova, onyx, sage,
# shimmer, verse, marin, cedar
TTS_VOICE_CHOICES = [
    "alloy",
    "ash",
    "ballad",
    "cedar",
    "coral",
    "echo",
    "fable",
    "marin",
    "nova",
    "onyx",
    "sage",
    "shimmer",
    "verse",
]
DEFAULT_VOICE = "onyx"
# tts-1 is available on more API projects than tts-1-hd; use -m tts-1-hd if yours allows it.
DEFAULT_MODEL = "tts-1"


def audiobook_chunk_cache_dir(source_path: Path, voice: str, model: str) -> Path:
    """Stable directory for chunk_N.mp3 files. Same file bytes + voice + model share one cache."""
    digest = hashlib.sha256(source_path.read_bytes()).hexdigest()[:16]
    safe_model = model.replace("/", "-").replace("\\", "-")
    key = f"{digest}_{voice}_{safe_model}"
    d = source_path.parent / ".audiobook_cache" / key
    d.mkdir(parents=True, exist_ok=True)
    return d


def parse_markdown_to_sections(filepath: str) -> list[dict]:
    """Parse a markdown file into sections based on headings."""
    text = Path(filepath).read_text(encoding="utf-8")

    sections = []
    current_title = "Introduction"
    current_lines = []

    for line in text.split("\n"):
        heading_match = re.match(r"^(#{1,4})\s+(.+)$", line)
        if heading_match:
            # Save previous section if it has content
            content = "\n".join(current_lines).strip()
            if content:
                sections.append({"title": current_title, "content": content})

            current_title = heading_match.group(2).strip()
            current_lines = []
        else:
            current_lines.append(line)

    # Don't forget the last section
    content = "\n".join(current_lines).strip()
    if content:
        sections.append({"title": current_title, "content": content})

    return sections


def clean_for_speech(text: str) -> str:
    """Clean markdown formatting for natural speech."""
    # Remove horizontal rules
    text = re.sub(r"^---+\s*$", "", text, flags=re.MULTILINE)

    # Remove bold/italic markers but keep the text
    text = re.sub(r"\*\*\*(.+?)\*\*\*", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"___(.+?)___", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"_(.+?)_", r"\1", text)

    # Remove inline code backticks
    text = re.sub(r"`(.+?)`", r"\1", text)

    # Remove code blocks
    text = re.sub(r"```[\s\S]*?```", "", text)

    # Remove links but keep text: [text](url) -> text
    text = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", text)

    # Remove images
    text = re.sub(r"!\[.*?\]\(.+?\)", "", text)

    # Convert bullet points to natural speech
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.MULTILINE)

    # Convert numbered lists - remove the number prefix
    text = re.sub(r"^\s*\d+\.\s+", "", text, flags=re.MULTILINE)

    # Remove blockquote markers
    text = re.sub(r"^>\s*", "", text, flags=re.MULTILINE)

    # Collapse multiple blank lines into one
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip()


def split_into_chunks(text: str, max_size: int = MAX_CHUNK_SIZE) -> list[str]:
    """Split text into chunks that fit within the TTS character limit.

    Splits on paragraph boundaries first, then sentence boundaries if needed.
    """
    if len(text) <= max_size:
        return [text]

    chunks = []
    paragraphs = text.split("\n\n")
    current_chunk = ""

    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if not paragraph:
            continue

        # If a single paragraph exceeds max_size, split by sentences
        if len(paragraph) > max_size:
            if current_chunk:
                chunks.append(current_chunk.strip())
                current_chunk = ""

            sentences = re.split(r"(?<=[.!?])\s+", paragraph)
            for sentence in sentences:
                if len(current_chunk) + len(sentence) + 1 > max_size:
                    if current_chunk:
                        chunks.append(current_chunk.strip())
                    current_chunk = sentence
                else:
                    current_chunk = f"{current_chunk} {sentence}" if current_chunk else sentence

        elif len(current_chunk) + len(paragraph) + 2 > max_size:
            chunks.append(current_chunk.strip())
            current_chunk = paragraph
        else:
            current_chunk = f"{current_chunk}\n\n{paragraph}" if current_chunk else paragraph

    if current_chunk.strip():
        chunks.append(current_chunk.strip())

    return chunks


def synthesize_speech(
    client: OpenAI,
    text: str,
    output_path: Path,
    voice: str = DEFAULT_VOICE,
    model: str = DEFAULT_MODEL,
) -> None:
    """Synthesize speech for a text chunk and save to file."""
    response = client.audio.speech.create(
        model=model,
        voice=voice,
        input=text,
        response_format="mp3",
    )
    response.stream_to_file(str(output_path))


def combine_mp3_files(file_paths: list[Path], output_path: Path) -> None:
    """Combine multiple MP3 files by concatenating their bytes.

    For proper MP3 concatenation without re-encoding, this simply
    concatenates the files. MP3 is a frame-based format so this
    works correctly for playback.
    """
    with open(output_path, "wb") as outfile:
        for fpath in file_paths:
            outfile.write(fpath.read_bytes())


def generate_section_header(title: str) -> str:
    """Generate a spoken header for a section."""
    # Convert markdown-style numbering to spoken form
    # e.g., "1.1 Market Scale" -> "Section 1.1: Market Scale"
    if re.match(r"^\d+\.\d+", title):
        return f"Section {title}"
    elif re.match(r"^Chapter", title):
        return title
    else:
        return title


def convert_md_to_audiobook(
    input_file: str,
    output_file: str | None = None,
    voice: str = DEFAULT_VOICE,
    model: str = DEFAULT_MODEL,
) -> None:
    """Main conversion pipeline."""
    input_path = Path(input_file)
    if not input_path.exists():
        print(f"Error: File not found: {input_file}")
        sys.exit(1)

    if output_file is None:
        output_file = input_path.stem + ".mp3"
    output_path = Path(output_file)

    cache_dir = audiobook_chunk_cache_dir(input_path, voice, model)

    client = OpenAI()

    # Parse and clean
    print(f"Parsing: {input_file}")
    sections = parse_markdown_to_sections(input_file)
    print(f"Found {len(sections)} sections")

    # Calculate total characters for cost estimate
    all_chunks = []
    for section in sections:
        header_text = generate_section_header(section["title"])
        body_text = clean_for_speech(section["content"])
        section_text = f"{header_text}.\n\n{body_text}"
        chunks = split_into_chunks(section_text)
        all_chunks.extend(chunks)

    total_chars = sum(len(c) for c in all_chunks)
    cost_estimate = (total_chars / 1_000_000) * (30 if model == "tts-1-hd" else 15)
    print(f"Total characters: {total_chars:,}")
    print(f"Total chunks: {len(all_chunks)}")
    print(f"Estimated cost: ${cost_estimate:.2f} ({model})")
    print()

    # Synthesize each chunk
    chunk_files = []
    for i, chunk in enumerate(all_chunks):
        chunk_path = cache_dir / f"chunk_{i:04d}.mp3"
        chunk_files.append(chunk_path)

        if chunk_path.exists():
            print(f"  [{i + 1}/{len(all_chunks)}] Skipping (cached): {chunk[:60]}...")
            continue

        print(f"  [{i + 1}/{len(all_chunks)}] Synthesizing: {chunk[:60]}...")
        try:
            synthesize_speech(client, chunk, chunk_path, voice=voice, model=model)
        except Exception as e:
            print(f"  Error on chunk {i + 1}: {e}")
            # Clean up partial file
            chunk_path.unlink(missing_ok=True)
            raise

        # Small delay to avoid rate limiting
        time.sleep(0.2)

    # Combine all chunks
    print(f"\nCombining {len(chunk_files)} audio chunks...")
    combine_mp3_files(chunk_files, output_path)

    file_size_mb = output_path.stat().st_size / (1024 * 1024)
    print(f"\nDone! Output: {output_path} ({file_size_mb:.1f} MB)")


def main():
    parser = argparse.ArgumentParser(
        description="Convert markdown files to audiobooks using OpenAI TTS"
    )
    parser.add_argument("input", help="Path to the markdown file")
    parser.add_argument("-o", "--output", help="Output MP3 file path (default: <input>.mp3)")
    parser.add_argument(
        "-v",
        "--voice",
        default=DEFAULT_VOICE,
        choices=TTS_VOICE_CHOICES,
        help=f"TTS voice to use (default: {DEFAULT_VOICE})",
    )
    parser.add_argument(
        "-m",
        "--model",
        default=DEFAULT_MODEL,
        choices=["tts-1", "tts-1-hd"],
        help=f"TTS model (default: {DEFAULT_MODEL})",
    )

    args = parser.parse_args()
    convert_md_to_audiobook(args.input, args.output, args.voice, args.model)


if __name__ == "__main__":
    main()
