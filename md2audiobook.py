#!/usr/bin/env python3
"""
md2audiobook - Convert markdown files to audiobooks using OpenAI TTS.

Parses markdown into sections, converts each to speech, and combines
them into a single audiobook file (MP3 or chaptered M4B).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
DEFAULT_MODEL = "tts-1"

FORMAT_MP3 = "mp3"
FORMAT_M4B = "m4b"

# Shown as author/narrator in players (iTunes, Books, Finder)
AUDIOBOOK_CREATOR = "md2AudioBook"

CACHE_DIR_NAME = ".audiobook_cache"


def audiobook_chunk_cache_dir(source_path: Path, voice: str, model: str, audio_format: str) -> Path:
    """Stable directory for chunk files. audio_format is e.g. mp3 or aac (file extension)."""
    digest = hashlib.sha256(source_path.read_bytes()).hexdigest()[:16]
    safe_model = model.replace("/", "-").replace("\\", "-")
    key = f"{digest}_{voice}_{safe_model}_{audio_format}"
    d = source_path.parent / CACHE_DIR_NAME / key
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_audiobook_cache_dirs(search_root: Path) -> list[Path]:
    """List every `{CACHE_DIR_NAME}` directory under search_root (recursive)."""
    search_root = search_root.resolve()
    if not search_root.exists():
        return []
    found: list[Path] = []
    for dirpath, dirnames, _ in os.walk(search_root, followlinks=False):
        if CACHE_DIR_NAME in dirnames:
            found.append(Path(dirpath) / CACHE_DIR_NAME)
    return found


def clean_audiobook_caches(search_root: Path, *, dry_run: bool = False) -> tuple[int, int]:
    """Delete all `.audiobook_cache` trees under search_root. Returns (trees_removed, bytes_freed)."""
    roots = find_audiobook_cache_dirs(search_root)
    bytes_freed = 0
    for cache_root in roots:
        if not cache_root.is_dir():
            continue
        for f in cache_root.rglob("*"):
            if f.is_file():
                try:
                    bytes_freed += f.stat().st_size
                except OSError:
                    pass
        if not dry_run:
            shutil.rmtree(cache_root, ignore_errors=True)
    return len(roots), bytes_freed


def parse_markdown_to_sections(filepath: str) -> list[dict]:
    """Parse a markdown file into sections based on headings. Each dict has title, content, level."""
    text = Path(filepath).read_text(encoding="utf-8")

    sections = []
    current_title = "Introduction"
    current_level = 1
    current_lines = []

    for line in text.split("\n"):
        heading_match = re.match(r"^(#{1,4})\s+(.+)$", line)
        if heading_match:
            content = "\n".join(current_lines).strip()
            if content:
                sections.append({"title": current_title, "content": content, "level": current_level})

            current_title = heading_match.group(2).strip()
            current_level = len(heading_match.group(1))
            current_lines = []
        else:
            current_lines.append(line)

    content = "\n".join(current_lines).strip()
    if content:
        sections.append({"title": current_title, "content": content, "level": current_level})

    return sections


def clean_for_speech(text: str) -> str:
    """Clean markdown formatting for natural speech."""
    text = re.sub(r"^---+\s*$", "", text, flags=re.MULTILINE)

    text = re.sub(r"\*\*\*(.+?)\*\*\*", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"___(.+?)___", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"_(.+?)_", r"\1", text)

    text = re.sub(r"`(.+?)`", r"\1", text)
    text = re.sub(r"```[\s\S]*?```", "", text)
    text = re.sub(r"\[(.+?)\]\(.+?\)", r"\1", text)
    text = re.sub(r"!\[.*?\]\(.+?\)", "", text)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*\d+\.\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^>\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip()


def split_into_chunks(text: str, max_size: int = MAX_CHUNK_SIZE) -> list[str]:
    """Split text into chunks that fit within the TTS character limit."""
    if len(text) <= max_size:
        return [text]

    chunks = []
    paragraphs = text.split("\n\n")
    current_chunk = ""

    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if not paragraph:
            continue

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


def build_chunk_plan(sections: list[dict]) -> tuple[list[str], list[int]]:
    """TTS text chunks and the section index each chunk belongs to."""
    all_chunks: list[str] = []
    section_per_chunk: list[int] = []
    for si, section in enumerate(sections):
        header_text = generate_section_header(section["title"])
        body_text = clean_for_speech(section["content"])
        section_text = f"{header_text}.\n\n{body_text}"
        chunks = split_into_chunks(section_text)
        for _ in chunks:
            section_per_chunk.append(si)
        all_chunks.extend(chunks)
    return all_chunks, section_per_chunk


def chapter_display_title(section: dict) -> str:
    """Indent by heading depth for chapter / TOC display."""
    lvl = section.get("level", 1)
    indent = max(0, lvl - 1)
    return ("  " * indent) + section["title"]


def generate_section_header(title: str) -> str:
    """Generate a spoken header for a section."""
    if re.match(r"^\d+\.\d+", title):
        return f"Section {title}"
    elif re.match(r"^Chapter", title):
        return title
    else:
        return title


def synthesize_speech(
    client: OpenAI,
    text: str,
    output_path: Path,
    voice: str = DEFAULT_VOICE,
    model: str = DEFAULT_MODEL,
    response_format: str = "mp3",
) -> None:
    """Synthesize speech for a text chunk and save to file (mp3 or aac)."""
    response = client.audio.speech.create(
        model=model,
        voice=voice,
        input=text,
        response_format=response_format,
    )
    response.stream_to_file(str(output_path))


def apply_audiobook_tags(
    output_path: Path,
    title: str | None = None,
    creator: str = AUDIOBOOK_CREATOR,
) -> None:
    """Set title (from filename stem if omitted), album, and artist/creator for MP3 or M4B."""
    from mutagen.easyid3 import EasyID3
    from mutagen.id3 import ID3NoHeaderError
    from mutagen.mp4 import MP4

    name = title if title is not None else output_path.stem
    ext = output_path.suffix.lower()

    if ext == ".mp3":
        try:
            audio = EasyID3(str(output_path))
        except ID3NoHeaderError:
            tag = EasyID3()
            tag.save(str(output_path))
            audio = EasyID3(str(output_path))
        audio["title"] = name
        audio["artist"] = creator
        audio["album"] = name
        audio.save()
        return

    if ext in (".m4a", ".m4b", ".mp4"):
        audio = MP4(str(output_path))
        if audio.tags is None:
            audio.add_tags()
        audio.tags["\xa9nam"] = [name]
        audio.tags["\xa9ART"] = [creator]
        audio.tags["\xa9alb"] = [name]
        audio.tags["aART"] = [creator]
        audio.tags["stik"] = [2]
        audio.save()
        return


def combine_mp3_files(file_paths: list[Path], output_path: Path) -> None:
    """Combine multiple MP3 files by concatenating their bytes."""
    with open(output_path, "wb") as outfile:
        for fpath in file_paths:
            outfile.write(fpath.read_bytes())


def require_ffmpeg_tools() -> None:
    """Raise RuntimeError if ffmpeg or ffprobe is not on PATH."""
    missing = [b for b in ("ffmpeg", "ffprobe") if not shutil.which(b)]
    if missing:
        raise RuntimeError(
            f"M4B output requires {' and '.join(missing)} on your PATH. "
            "Install ffmpeg (e.g. brew install ffmpeg)."
        )


def ffprobe_duration_seconds(path: Path) -> float:
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(r.stdout.strip())


def escape_ffmetadata_value(s: str) -> str:
    """Escape title value for ffmpeg ffmetadata (see ffmpeg-formats ffmetadata)."""
    out: list[str] = []
    for c in s:
        if c in "\\=;#":
            out.append("\\" + c)
        elif c == "\n":
            out.append("\\n")
        else:
            out.append(c)
    return "".join(out)


def write_chapters_ffmetadata(
    path: Path,
    chapter_starts_sec: list[float],
    chapter_titles: list[str],
    total_duration_sec: float,
) -> None:
    """Write ;FFMETADATA1 chapter file. TIMEBASE 1/1000, times in milliseconds."""
    if len(chapter_starts_sec) != len(chapter_titles):
        raise ValueError("chapter starts and titles length mismatch")
    lines = [";FFMETADATA1", ""]
    total_ms = max(1, int(round(total_duration_sec * 1000)))
    n = len(chapter_titles)
    for i in range(n):
        start_ms = int(round(chapter_starts_sec[i] * 1000))
        if i + 1 < n:
            end_ms = int(round(chapter_starts_sec[i + 1] * 1000))
        else:
            end_ms = total_ms
        if end_ms <= start_ms:
            end_ms = min(start_ms + 1, total_ms)
        lines.append("[CHAPTER]")
        lines.append("TIMEBASE=1/1000")
        lines.append(f"START={start_ms}")
        lines.append(f"END={end_ms}")
        lines.append(f"title={escape_ffmetadata_value(chapter_titles[i])}")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def _concat_list_line(path: Path) -> str:
    """Single line for ffmpeg concat demuxer file directive."""
    p = path.resolve().as_posix()
    p = p.replace("'", "'\\''")
    return f"file '{p}'"


def ffmpeg_concat_aac_chunks(chunk_files: list[Path], output_m4a: Path) -> None:
    """Mux AAC chunk files into one M4A. Tries stream copy, then re-encodes if needed."""
    if not chunk_files:
        raise ValueError("No chunk files to combine")

    with tempfile.TemporaryDirectory() as tmp:
        list_path = Path(tmp) / "concat.txt"
        list_path.write_text("\n".join(_concat_list_line(p) for p in chunk_files) + "\n", encoding="utf-8")

        def run(cmd: list[str]) -> None:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                raise subprocess.CalledProcessError(r.returncode, cmd, r.stdout, r.stderr)

        copy_cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_path),
            "-c",
            "copy",
            str(output_m4a),
        ]
        try:
            run(copy_cmd)
        except subprocess.CalledProcessError:
            enc_cmd = [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_path),
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                str(output_m4a),
            ]
            run(enc_cmd)


def ffmpeg_apply_chapters(audio_m4a: Path, ffmetadata_path: Path, output_m4b: Path) -> None:
    """Embed ffmetadata chapters into a copy of the audio file."""
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(audio_m4a),
        "-f",
        "ffmetadata",
        "-i",
        str(ffmetadata_path),
        "-map_metadata",
        "1",
        "-map_chapters",
        "1",
        "-codec",
        "copy",
        str(output_m4b),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise subprocess.CalledProcessError(r.returncode, cmd, r.stdout, r.stderr)


def compute_section_chapters(
    sections: list[dict],
    chunk_durations: list[float],
    section_per_chunk: list[int],
) -> tuple[list[float], list[str]]:
    """Start time (seconds) and display title for each markdown section."""
    nsec = len(sections)
    first_chunk_idx: list[int | None] = [None] * nsec
    for i, si in enumerate(section_per_chunk):
        if first_chunk_idx[si] is None:
            first_chunk_idx[si] = i

    starts: list[float] = []
    titles: list[str] = []
    for s in range(nsec):
        idx = first_chunk_idx[s]
        if idx is None:
            continue
        t = sum(chunk_durations[:idx])
        starts.append(t)
        titles.append(chapter_display_title(sections[s]))
    return starts, titles


def combine_aac_chunks_to_m4b(
    chunk_files: list[Path],
    output_m4b: Path,
    sections: list[dict],
    section_per_chunk: list[int],
) -> None:
    """Probe durations, concat AAC to M4A, write chapter metadata, mux to M4B."""
    require_ffmpeg_tools()
    durations = [ffprobe_duration_seconds(p) for p in chunk_files]
    chapter_starts, chapter_titles = compute_section_chapters(sections, durations, section_per_chunk)
    if not chapter_starts:
        raise ValueError("No chapters to write")

    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            combined = tmp / "combined.m4a"
            meta = tmp / "chapters.ffmeta"
            ffmpeg_concat_aac_chunks(chunk_files, combined)
            total_sec = ffprobe_duration_seconds(combined)
            write_chapters_ffmetadata(meta, chapter_starts, chapter_titles, total_sec)
            ffmpeg_apply_chapters(combined, meta, output_m4b)
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or "").strip()
        raise RuntimeError(
            f"ffmpeg exited with {e.returncode}" + (f": {detail}" if detail else "")
        ) from e


def convert_md_to_audiobook(
    input_file: str,
    output_file: str | None = None,
    voice: str = DEFAULT_VOICE,
    model: str = DEFAULT_MODEL,
    output_format: str = FORMAT_MP3,
) -> None:
    """Main conversion pipeline. output_format is 'mp3' or 'm4b'."""
    input_path = Path(input_file)
    if not input_path.exists():
        print(f"Error: File not found: {input_file}")
        sys.exit(1)

    fmt = output_format.lower()
    if fmt not in (FORMAT_MP3, FORMAT_M4B):
        print(f"Error: Unknown format {output_format!r} (use mp3 or m4b)")
        sys.exit(1)

    if output_file is None:
        ext = ".mp3" if fmt == FORMAT_MP3 else ".m4b"
        output_file = input_path.stem + ext
    output_path = Path(output_file)

    cache_fmt = "mp3" if fmt == FORMAT_MP3 else "aac"
    cache_dir = audiobook_chunk_cache_dir(input_path, voice, model, cache_fmt)
    response_format = "mp3" if fmt == FORMAT_MP3 else "aac"
    chunk_suffix = ".mp3" if fmt == FORMAT_MP3 else ".aac"

    client = OpenAI()

    print(f"Parsing: {input_file}")
    sections = parse_markdown_to_sections(input_file)
    print(f"Found {len(sections)} sections")

    all_chunks, section_per_chunk = build_chunk_plan(sections)

    total_chars = sum(len(c) for c in all_chunks)
    cost_estimate = (total_chars / 1_000_000) * (30 if model == "tts-1-hd" else 15)
    print(f"Total characters: {total_chars:,}")
    print(f"Total chunks: {len(all_chunks)}")
    print(f"Estimated cost: ${cost_estimate:.2f} ({model})")
    print(f"Output format: {fmt}")
    print(f"Chunk cache: {cache_dir}")
    print()

    chunk_files: list[Path] = []
    for i, chunk in enumerate(all_chunks):
        chunk_path = cache_dir / f"chunk_{i:04d}{chunk_suffix}"
        chunk_files.append(chunk_path)

        if chunk_path.exists():
            print(f"  [{i + 1}/{len(all_chunks)}] Skipping (cached): {chunk[:60]}...")
            continue

        print(f"  [{i + 1}/{len(all_chunks)}] Synthesizing: {chunk[:60]}...")
        try:
            synthesize_speech(
                client,
                chunk,
                chunk_path,
                voice=voice,
                model=model,
                response_format=response_format,
            )
        except Exception as e:
            print(f"  Error on chunk {i + 1}: {e}")
            chunk_path.unlink(missing_ok=True)
            raise

        time.sleep(0.2)

    print(f"\nCombining {len(chunk_files)} audio chunks...")
    if fmt == FORMAT_MP3:
        combine_mp3_files(chunk_files, output_path)
    else:
        try:
            combine_aac_chunks_to_m4b(chunk_files, output_path, sections, section_per_chunk)
        except RuntimeError as e:
            print(f"Error: {e}")
            sys.exit(1)

    apply_audiobook_tags(output_path)

    file_size_mb = output_path.stat().st_size / (1024 * 1024)
    print(f"\nDone! Output: {output_path} ({file_size_mb:.1f} MB)")


def main():
    parser = argparse.ArgumentParser(
        description="Convert markdown files to audiobooks using OpenAI TTS"
    )
    parser.add_argument(
        "input",
        nargs="?",
        help="Path to the markdown file (not used with --clean-cache)",
    )
    parser.add_argument(
        "--clean-cache",
        action="store_true",
        help=f"Remove all {CACHE_DIR_NAME} directories under --cache-root (default: current directory)",
    )
    parser.add_argument(
        "--cache-root",
        type=Path,
        default=None,
        help="Directory tree to search for chunk caches (default: cwd when using --clean-cache)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="With --clean-cache, only report what would be deleted",
    )
    parser.add_argument("-o", "--output", help="Output file path (default: <input>.mp3 or .m4b)")
    parser.add_argument(
        "-f",
        "--format",
        dest="output_format",
        choices=[FORMAT_MP3, FORMAT_M4B],
        default=FORMAT_MP3,
        help=f"Output format (default: {FORMAT_MP3}). M4B requires ffmpeg/ffprobe.",
    )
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

    if args.clean_cache:
        root = args.cache_root if args.cache_root is not None else Path.cwd()
        n, b = clean_audiobook_caches(root, dry_run=args.dry_run)
        mib = b / (1024 * 1024)
        suffix = " (dry run — nothing deleted)" if args.dry_run else ""
        print(f"Found {n} chunk cache tree(s) under {root.resolve()}{suffix}")
        print(f"Approx. {mib:.2f} MiB of chunk files{suffix}")
        return

    if not args.input:
        parser.error("input is required unless you pass --clean-cache")

    convert_md_to_audiobook(
        args.input,
        args.output,
        args.voice,
        args.model,
        args.output_format,
    )


if __name__ == "__main__":
    main()
