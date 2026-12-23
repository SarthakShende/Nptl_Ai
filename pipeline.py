"""NPTEL pipeline: extract -> transcribe -> index -> generate / ask.

Resume: a finished output file is never redone, so rerun the same command.
Pause:  `python pipeline.py pause` holds after the current file; `resume` continues.
"""
import argparse, json, os, shutil, subprocess, sys, time, traceback, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = HERE / "work"
FLAG = HERE / "PAUSE"
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
LLM = os.environ.get("LLM_MODEL", "qwen3:8b")


def log(course, msg):
    line = f"{time.strftime('%F %T')} {msg}"
    print(line, flush=True)
    with open(WORK / course / "pipeline.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def wait_if_paused():
    if FLAG.exists():
        print("Paused. Run `python pipeline.py resume` to continue (Ctrl+C to quit).", flush=True)
        while FLAG.exists():
            time.sleep(2)


def save(path, text):
    """Write to .part, then rename, so a crash never leaves a half file that looks done."""
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def run_jobs(course, stage, jobs):
    """jobs: list of (source_name, output_path, function_that_creates_output)."""
    failed = 0
    for i, (name, out, fn) in enumerate(jobs, 1):
        if out.exists():
            continue
        wait_if_paused()
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            start = time.time()
            fn()
            log(course, f"{stage} {i}/{len(jobs)} OK {name} ({time.time() - start:.0f}s)")
        except Exception as e:
            failed += 1
            log(course, f"{stage} {i}/{len(jobs)} FAILED {name}: {e}")
            traceback.print_exc()
    log(course, f"{stage} finished, {failed} failed")


# 1. EXTRACT (local PC)
def extract(course, source):
    src = Path(source)
    videos = sorted(p for p in src.rglob("*.mp4") if not p.name.startswith("._"))
    if not videos:
        sys.exit(f"No .mp4 files under {src}")
    base = WORK / course

    def one(video, out):
        tmp = out.with_name(out.name + ".part")
        r = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video), "-vn",
             "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "32k",
             "-f", "ogg", str(tmp)], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(r.stderr.strip()[-300:])
        os.replace(tmp, out)

    jobs = []
    for v in videos:
        stem = "__".join(v.relative_to(src).with_suffix("").parts)
        out = base / "audio" / f"{stem}.opus"
        jobs.append((v.name, out, lambda v=v, out=out: one(v, out)))
    base.mkdir(parents=True, exist_ok=True)
    for pdf in src.rglob("*.pdf"):
        if not pdf.name.startswith("._"):
            (base / "pdf").mkdir(exist_ok=True)
            shutil.copy2(pdf, base / "pdf" / "__".join(pdf.relative_to(src).parts))
    run_jobs(course, "extract", jobs)


# 2. TRANSCRIBE (V100)
def transcribe(course):
    from faster_whisper import BatchedInferencePipeline, WhisperModel
    base = WORK / course
    audio = sorted((base / "audio").glob("*.opus"))
    if not audio:
        sys.exit("No audio found. Run extract, then copy work/<course> to the server.")
    model = BatchedInferencePipeline(
        WhisperModel("large-v3-turbo", device="cuda", compute_type="float16"))

    def one(a, out):
        segments, info = model.transcribe(str(a), language="en", batch_size=8)
        data = [{"start": round(s.start, 1), "end": round(s.end, 1), "text": s.text.strip()}
                for s in segments]
        if not data:
            raise RuntimeError("empty transcript")
        save(out, json.dumps({"lecture": a.stem, "duration": info.duration,
                              "segments": data}, ensure_ascii=False))

    jobs = []
    for a in audio:
        out = base / "transcripts" / f"{a.stem}.json"
        jobs.append((a.name, out, lambda a=a, out=out: one(a, out)))
    run_jobs(course, "transcribe", jobs)


def chunks_of(transcript, limit):
    """Join segments into pieces of about `limit` characters, keeping the start time."""
    text, start = "", None
    for s in transcript["segments"]:
        if start is None:
            start = s["start"]
        text += s["text"] + " "
        if len(text) >= limit:
            yield start, text.strip()
            text, start = "", None
    if text:
        yield start, text.strip()


def load_transcripts(course):
    files = sorted((WORK / course / "transcripts").glob("*.json"))
    if not files:
        sys.exit("No transcripts found. Run transcribe first.")
    return [json.loads(f.read_text(encoding="utf-8")) for f in files]


def embedder():
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer("BAAI/bge-m3", device=os.environ.get("EMBED_DEVICE", "cpu"))


# 3. INDEX (rebuilt each time; takes minutes for one subject)
def index(course):
    import faiss, fitz
    base = WORK / course
    rows = [{"source": t["lecture"], "at": start, "text": text}
            for t in load_transcripts(course) for start, text in chunks_of(t, 1500)]
    for pdf in sorted((base / "pdf").glob("*.pdf")):
        try:
            with fitz.open(pdf) as doc:
                for n, page in enumerate(doc, 1):
                    text = page.get_text().strip()
                    if len(text) > 100:  # scanned pages have no text and are skipped
                        rows.append({"source": pdf.name, "at": f"page {n}", "text": text[:3000]})
        except Exception as e:
            log(course, f"index PDF FAILED {pdf.name}: {e}")
    wait_if_paused()
    vectors = embedder().encode([r["text"] for r in rows], normalize_embeddings=True,
                                batch_size=16, show_progress_bar=True)
    idx = faiss.IndexFlatIP(vectors.shape[1])
    idx.add(vectors)
    out = base / "index"
    out.mkdir(exist_ok=True)
    faiss.write_index(idx, str(out / "faiss.bin"))
    save(out / "chunks.json", json.dumps(rows, ensure_ascii=False))
    log(course, f"index finished, {len(rows)} chunks")


def llm(prompt):
    body = json.dumps({"model": LLM, "prompt": prompt, "stream": False, "think": False,
                       "options": {"num_ctx": 8192, "temperature": 0.2}}).encode()
    req = urllib.request.Request(f"{OLLAMA}/api/generate", body,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as r:
        text = json.load(r)["response"].strip()
    if not text:
        raise RuntimeError("empty LLM response")
    return text


# 4. GENERATE: notes and questions per lecture, section by section
def generate(course):
    base = WORK / course

    def one(t, out):
        parts = []
        for start, text in chunks_of(t, 12000):
            parts.append(f"## From {int(start // 60)} min\n\n" + llm(
                "Using ONLY the lecture transcript below, write concise study notes, then "
                "3 questions with answers. Do not add facts that are not in it.\n\n" + text))
        save(out, f"# {t['lecture']}\n\n" + "\n\n".join(parts))

    jobs = []
    for t in load_transcripts(course):
        out = base / "notes" / f"{t['lecture']}.md"
        jobs.append((t["lecture"], out, lambda t=t, out=out: one(t, out)))
    run_jobs(course, "generate", jobs)


# 5. ASK: any request across the whole course, e.g. a question paper on one topic
def ask(course, question):
    import faiss
    base = WORK / course / "index"
    rows = json.loads((base / "chunks.json").read_text(encoding="utf-8"))
    idx = faiss.read_index(str(base / "faiss.bin"))
    q = embedder().encode([question], normalize_embeddings=True)
    hits = [rows[i] for i in idx.search(q, 6)[1][0] if i >= 0]
    context = "\n\n".join(h["text"] for h in hits)
    print(llm(f"Use only this course material.\n\n{context}\n\nRequest: {question}"))
    print("\nSources:")
    for h in hits:
        at = h["at"] if isinstance(h["at"], str) else f"{int(h['at'] // 60)} min"
        print(f"- {h['source']} ({at})")


def status(course):
    base = WORK / course
    for name, pattern in [("audio", "*.opus"), ("transcripts", "*.json"), ("notes", "*.md")]:
        print(f"{name:12} {len(list((base / name).glob(pattern)))}")
    print("index        " + ("built" if (base / "index" / "chunks.json").exists() else "no"))
    print("paused       " + ("yes" if FLAG.exists() else "no"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["extract", "transcribe", "index", "generate",
                                       "ask", "status", "pause", "resume"])
    p.add_argument("course", nargs="?", help="short name, e.g. cn or dbms")
    p.add_argument("extra", nargs="?", help="extract: source folder; ask: your request")
    a = p.parse_args()
    if a.command == "pause":
        FLAG.touch()
        return print("Pause requested. The current file will finish first.")
    if a.command == "resume":
        FLAG.unlink(missing_ok=True)
        return print("Resumed. If the script had exited, run the stage command again.")
    if not a.course:
        p.error("course name is required")
    if a.command in ("extract", "ask") and not a.extra:
        p.error(f"{a.command} needs a third argument")
    (WORK / a.course).mkdir(parents=True, exist_ok=True)
    try:
        if a.command in ("extract", "ask"):
            globals()[a.command](a.course, a.extra)
        else:
            globals()[a.command](a.course)
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to resume.")


if __name__ == "__main__":
    main()
