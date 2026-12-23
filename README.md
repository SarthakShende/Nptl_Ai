# NPTEL pipeline

| Stage | Where | Tool |
|---|---|---|
| extract | local PC | ffmpeg |
| transcribe | V100 | faster-whisper large-v3-turbo |
| index | V100 server | PyMuPDF, BGE-M3, FAISS |
| generate / ask | V100 server | Ollama |

## Setup
Local PC: Python 3.10+ and ffmpeg on PATH.

Server (Ollama must be installed; ffmpeg is not needed):

    python -m venv .venv && source .venv/bin/activate
    pip install torch --index-url https://download.pytorch.org/whl/cu126
    pip install -r requirements.txt
    ollama pull qwen3:8b

Model downloads need internet on the server. If it has none, ask IT how to bring them in.
Once everything works: pip freeze > requirements.lock

## Run (Computer Networks)
Local PC:

    python pipeline.py extract cn "G:\NPTEL_Contents\106\106105183"

Copy this folder's work/cn to the same place beside pipeline.py on the server, then:

    python pipeline.py transcribe cn
    python pipeline.py index cn
    python pipeline.py generate cn
    python pipeline.py ask cn "Make a 20 mark question paper on TCP congestion control"

## Pause and resume
From a second terminal in the same folder:

    python pipeline.py pause
    python pipeline.py resume
    python pipeline.py status cn

Pause takes effect after the current file (in index, only before embedding starts).
After Ctrl+C, a crash or a reboot, run the same stage command again. Finished files are skipped.
Failed files are listed in work/<course>/pipeline.log and retried on the next run.
If a source file changes, delete its outputs so they are made again.
