#!/usr/bin/env python3
"""
md2audiobook web UI - Flask server for the markdown-to-audiobook converter.
"""

import json
import queue
import threading
import time
import uuid
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request, send_file

from md2audiobook import (
    DEFAULT_MODEL,
    DEFAULT_VOICE,
    FORMAT_M4B,
    FORMAT_MP3,
    apply_audiobook_tags,
    audiobook_chunk_cache_dir,
    build_chunk_plan,
    clean_audiobook_caches,
    clean_for_speech,
    combine_aac_chunks_to_m4b,
    combine_mp3_files,
    generate_section_header,
    parse_markdown_to_sections,
    synthesize_speech,
)
from openai import OpenAI

app = Flask(__name__)

# Store active jobs: job_id -> job_state
jobs: dict[str, dict] = {}
OUTPUT_DIR = Path("output")
UPLOAD_DIR = Path("uploads")


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/clean-cache", methods=["POST"])
def clean_cache():
    """Remove all .audiobook_cache directories under uploads/."""
    UPLOAD_DIR.mkdir(exist_ok=True)
    n, b = clean_audiobook_caches(UPLOAD_DIR)
    return jsonify(
        {
            "ok": True,
            "removed_trees": n,
            "bytes_freed": b,
            "mb_freed": round(b / (1024 * 1024), 2),
        }
    )


@app.route("/api/analyze", methods=["POST"])
def analyze():
    """Upload a markdown file and return section analysis."""
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]
    if not file.filename:
        return jsonify({"error": "No file selected"}), 400

    UPLOAD_DIR.mkdir(exist_ok=True)
    filepath = UPLOAD_DIR / file.filename
    file.save(filepath)

    sections = parse_markdown_to_sections(str(filepath))
    section_info = []
    total_chars = 0

    for section in sections:
        header_text = generate_section_header(section["title"])
        body_text = clean_for_speech(section["content"])
        section_text = f"{header_text}.\n\n{body_text}"
        chars = len(section_text)
        total_chars += chars
        section_info.append(
            {"title": section["title"], "chars": chars, "level": section.get("level", 1)}
        )

    return jsonify(
        {
            "sections": section_info,
            "total_chars": total_chars,
            "filename": file.filename,
        }
    )


@app.route("/api/generate", methods=["POST"])
def generate():
    """Start audiobook generation in a background thread."""
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]
    if not file.filename:
        return jsonify({"error": "No file selected"}), 400

    voice = request.form.get("voice", DEFAULT_VOICE)
    model = request.form.get("model", DEFAULT_MODEL)
    out_fmt = (request.form.get("format") or FORMAT_MP3).lower()
    if out_fmt not in (FORMAT_MP3, FORMAT_M4B):
        return jsonify({"error": "Invalid format"}), 400

    UPLOAD_DIR.mkdir(exist_ok=True)
    filepath = UPLOAD_DIR / file.filename
    file.save(filepath)

    stem = Path(file.filename).stem
    ext = ".mp3" if out_fmt == FORMAT_MP3 else ".m4b"
    mimetype = "audio/mpeg" if out_fmt == FORMAT_MP3 else "audio/mp4"

    job_id = str(uuid.uuid4())[:8]
    job = {
        "id": job_id,
        "filepath": filepath,
        "voice": voice,
        "model": model,
        "output_format": out_fmt,
        "mimetype": mimetype,
        "queue": queue.Queue(),
        "stop": threading.Event(),
        "output_path": None,
        "output_filename": stem + ext,
    }
    jobs[job_id] = job

    thread = threading.Thread(target=run_generation, args=(job,), daemon=True)
    thread.start()

    return jsonify({"job_id": job_id})


def run_generation(job: dict):
    """Background thread that runs the TTS pipeline."""
    q = job["queue"]
    stop_event = job["stop"]

    def log(message, level="info"):
        q.put(("log", {"message": message, "level": level}))

    def progress(current, total):
        q.put(("progress", {"current": current, "total": total}))

    try:
        client = OpenAI()
        filepath = job["filepath"]
        voice = job["voice"]
        model = job["model"]

        out_fmt = job["output_format"]
        response_format = "mp3" if out_fmt == FORMAT_MP3 else "aac"
        cache_fmt = "mp3" if out_fmt == FORMAT_MP3 else "aac"
        chunk_suffix = ".mp3" if out_fmt == FORMAT_MP3 else ".aac"

        log(f"Parsing {filepath.name}...")
        sections = parse_markdown_to_sections(str(filepath))
        log(f"Found {len(sections)} sections")

        all_chunks, section_per_chunk = build_chunk_plan(sections)

        total_chars = sum(len(c) for c in all_chunks)
        rate = 30 if model == "tts-1-hd" else 15
        cost = (total_chars / 1_000_000) * rate
        log(f"{total_chars:,} characters, {len(all_chunks)} chunks, ~${cost:.2f} ({out_fmt.upper()})")

        cache_dir = audiobook_chunk_cache_dir(Path(filepath), voice, model, cache_fmt)
        log(f"Chunk cache: {cache_dir} (existing files are reused)")

        OUTPUT_DIR.mkdir(exist_ok=True)
        chunk_files = []
        for i, chunk in enumerate(all_chunks):
            if stop_event.is_set():
                log("Stopped by user", "error")
                q.put(("error_msg", {"message": "Generation stopped"}))
                return

            chunk_path = cache_dir / f"chunk_{i:04d}{chunk_suffix}"
            chunk_files.append(chunk_path)

            preview = chunk[:80].replace("\n", " ")
            if chunk_path.exists():
                log(f"[{i + 1}/{len(all_chunks)}] Skipping (cached): {preview}...")
                progress(i + 1, len(all_chunks))
                continue

            log(f"[{i + 1}/{len(all_chunks)}] {preview}...")
            synthesize_speech(
                client,
                chunk,
                chunk_path,
                voice=voice,
                model=model,
                response_format=response_format,
            )
            progress(i + 1, len(all_chunks))
            time.sleep(0.2)

        log("Combining audio chunks...")
        output_path = OUTPUT_DIR / job["output_filename"]
        if out_fmt == FORMAT_MP3:
            combine_mp3_files(chunk_files, output_path)
        else:
            combine_aac_chunks_to_m4b(chunk_files, output_path, sections, section_per_chunk)

        apply_audiobook_tags(output_path)

        job["output_path"] = output_path

        file_size_mb = output_path.stat().st_size / (1024 * 1024)
        q.put(
            (
                "done",
                {
                    "job_id": job["id"],
                    "filename": job["output_filename"],
                    "file_size": f"{file_size_mb:.1f} MB",
                },
            )
        )

    except Exception as e:
        q.put(("error_msg", {"message": str(e)}))


@app.route("/api/progress/<job_id>")
def progress_stream(job_id):
    """SSE endpoint for streaming progress updates."""
    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404

    def stream():
        while True:
            try:
                event_type, data = job["queue"].get(timeout=30)
                yield f"event: {event_type}\ndata: {json.dumps(data)}\n\n"
                if event_type in ("done", "error_msg"):
                    break
            except queue.Empty:
                # Send keepalive
                yield ": keepalive\n\n"

    return Response(stream(), mimetype="text/event-stream")


@app.route("/api/stop", methods=["POST"])
def stop():
    """Stop the active generation."""
    for job in jobs.values():
        job["stop"].set()
    return jsonify({"status": "stopping"})


@app.route("/api/download/<job_id>")
def download(job_id):
    """Download the generated audiobook."""
    job = jobs.get(job_id)
    if not job or not job.get("output_path"):
        return jsonify({"error": "File not found"}), 404

    return send_file(
        job["output_path"],
        as_attachment=True,
        download_name=job["output_filename"],
        mimetype=job.get("mimetype", "audio/mpeg"),
    )


def main():
    import argparse

    parser = argparse.ArgumentParser(description="md2audiobook web UI")
    parser.add_argument("-p", "--port", type=int, default=5001, help="Port (default: 5001)")
    parser.add_argument("--host", default="127.0.0.1", help="Host (default: 127.0.0.1)")
    args = parser.parse_args()

    print(f"Starting md2audiobook web UI at http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=True, threaded=True)


if __name__ == "__main__":
    main()
