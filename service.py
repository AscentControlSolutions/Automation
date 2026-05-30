"""
Meeting Processor Service — WhisperX transcription + pyannote speaker diarization.
Runs on rexharrison (GPU). Called by n8n on dnvzombie.

Endpoints:
  POST /transcribe     — transcribe + diarize audio file(s)
  POST /identify       — match speaker embeddings against database
  GET  /healthz        — health check

Install on rexharrison (Windows, Python 3.10+):
  pip install whisperx pyannote.audio torch torchaudio fastapi uvicorn python-multipart

Run:
  python service.py
  (or: uvicorn service:app --host 0.0.0.0 --port 8765)

Note: Uses port 8765 — same as Loom service on dnvzombie but different machine.
      If Loom service moves to rexharrison later, change one of the ports.
"""
import os
import sys
import json
import tempfile
import logging
from pathlib import Path
from datetime import datetime

import requests as _requests
import torch
import numpy as np
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import JSONResponse
import uvicorn


# Ensure ffmpeg is on PATH (winget installs to a deep path on Windows)
import glob as _glob
for _p in _glob.glob(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "**", "bin"), recursive=True):
    if os.path.isdir(_p) and _p not in os.environ.get("PATH", ""):
        os.environ["PATH"] = _p + os.pathsep + os.environ.get("PATH", "")

log = logging.getLogger("meeting-processor")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

app = FastAPI(title="Meeting Processor", version="0.1.0")

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")


def ollama_unload_all():
    """Unload all Ollama models from VRAM to free space for transcription."""
    try:
        resp = _requests.get(f"{OLLAMA_URL}/api/ps", timeout=5)
        models = resp.json().get("models", [])
        for m in models:
            name = m.get("name", "")
            if name:
                log.info(f"Unloading Ollama model: {name}")
                _requests.post(f"{OLLAMA_URL}/api/generate",
                               json={"model": name, "keep_alive": 0}, timeout=10)
        if models:
            log.info(f"Unloaded {len(models)} Ollama model(s)")
    except Exception as e:
        log.warning(f"Ollama unload failed (may not be running): {e}")


# -- Global model holders (loaded on first request) -----------
_whisperx_model = None
_diarize_pipeline = None
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
COMPUTE_TYPE = "float16" if DEVICE == "cuda" else "int8"
WHISPER_MODEL_SIZE = "large-v3"  # Best quality; fits in 16GB VRAM alongside pyannote

# HuggingFace token for pyannote (required for speaker diarization)
# Set via environment variable or paste here
HF_TOKEN = os.environ.get("HF_TOKEN", "")


def get_whisperx_model():
    """Lazy-load WhisperX model."""
    global _whisperx_model
    if _whisperx_model is None:
        import whisperx
        log.info(f"Loading WhisperX {WHISPER_MODEL_SIZE} on {DEVICE} ({COMPUTE_TYPE})...")
        _whisperx_model = whisperx.load_model(
            WHISPER_MODEL_SIZE,
            DEVICE,
            compute_type=COMPUTE_TYPE,
        )
        log.info("WhisperX loaded")
    return _whisperx_model


def get_diarize_pipeline():
    """Lazy-load pyannote diarization pipeline."""
    global _diarize_pipeline
    if _diarize_pipeline is None:
        if not HF_TOKEN:
            log.warning("No HF_TOKEN set — diarization will be unavailable")
            return None
        from pyannote.audio import Pipeline
        log.info("Loading pyannote diarization pipeline...")
        _diarize_pipeline = Pipeline.from_pretrained(
            "pyannote/speaker-diarization-3.1",
            token=HF_TOKEN,
        )
        _diarize_pipeline.to(torch.device(DEVICE))
        log.info("Pyannote loaded")
    return _diarize_pipeline


@app.get("/healthz")
def healthz():
    return {
        "status": "ok",
        "device": DEVICE,
        "gpu": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "none",
        "vram_gb": round(torch.cuda.get_device_properties(0).total_memory / 1e9, 1) if torch.cuda.is_available() else 0,
        "hf_token": "set" if HF_TOKEN else "missing",
    }


@app.post("/transcribe")
async def transcribe(
    mic_audio: UploadFile = File(None),
    sys_audio: UploadFile = File(None),
    metadata: str = Form("{}"),
):
    """
    Transcribe and diarize meeting audio.

    Accepts one or two audio tracks:
      - mic_audio: microphone track (the local user)
      - sys_audio: system audio track (everyone else, from WASAPI loopback)

    Returns:
      - transcript: timestamped text with speaker labels
      - segments: detailed segment data with timestamps and speaker IDs
      - embeddings: speaker embedding vectors for identification
    """
    import whisperx

    meta = json.loads(metadata)
    mic_user = meta.get("user", "unknown")
    log.info(f"Processing meeting: {meta.get('title', '?')} (user: {mic_user})")

    # Note: VRAM teardown is handled centrally by gpu_logger lock broker.
    # The broker unloads Ollama + meeting-processor models before granting the lock.

    results = {
        "mic_transcript": None,
        "sys_transcript": None,
        "combined_segments": [],
        "speaker_embeddings": {},
        "metadata": meta,
    }

    model = get_whisperx_model()
    diarize_pipeline = get_diarize_pipeline()

    # Process mic track (the local user)
    if mic_audio:
        log.info("Processing mic track...")
        mic_result = await _process_track(mic_audio, model, "mic", whisperx)
        if mic_result:
            results["mic_transcript"] = mic_result["text"]
            # All mic segments are the local user
            for seg in mic_result.get("segments", []):
                seg["speaker"] = f"MIC_USER ({mic_user})"
            results["combined_segments"].extend(mic_result.get("segments", []))

    # Process system track (everyone else)
    if sys_audio:
        log.info("Processing system track...")
        sys_result = await _process_track(sys_audio, model, "sys", whisperx)
        if sys_result:
            results["sys_transcript"] = sys_result["text"]

            # Diarize the system track to separate speakers
            if diarize_pipeline and sys_result.get("segments"):
                log.info("Diarizing system track...")
                try:
                    sys_segments, embeddings = await _diarize_track(
                        sys_audio, sys_result, diarize_pipeline, model, whisperx
                    )
                    results["combined_segments"].extend(sys_segments)
                    results["speaker_embeddings"] = embeddings
                except Exception as e:
                    log.error(f"Diarization failed: {e}")
                    # Fall back to undiarized
                    for seg in sys_result.get("segments", []):
                        seg["speaker"] = "SYSTEM_UNKNOWN"
                    results["combined_segments"].extend(sys_result.get("segments", []))
            else:
                for seg in sys_result.get("segments", []):
                    seg["speaker"] = "SYSTEM_UNKNOWN"
                results["combined_segments"].extend(sys_result.get("segments", []))

    # Sort all segments by timestamp
    results["combined_segments"].sort(key=lambda s: s.get("start", 0))

    # Build the full transcript text
    lines = []
    for seg in results["combined_segments"]:
        speaker = seg.get("speaker", "?")
        start = seg.get("start", 0)
        text = seg.get("text", "").strip()
        if text:
            minutes = int(start // 60)
            seconds = int(start % 60)
            lines.append(f"[{minutes:02d}:{seconds:02d}] {speaker}: {text}")
    results["full_transcript"] = "\n".join(lines)

    log.info(f"Done: {len(results['combined_segments'])} segments, {len(results['speaker_embeddings'])} speakers")
    return results


async def _process_track(audio_file: UploadFile, model, track_name: str, whisperx):
    """Transcribe a single audio track."""
    # Save uploaded file to temp
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        content = await audio_file.read()
        tmp.write(content)
        tmp_path = tmp.name
        # Reset file position for potential re-read (diarization)
        await audio_file.seek(0)

    try:
        log.info(f"  Loading audio: {track_name} ({len(content)} bytes)")
        audio = whisperx.load_audio(tmp_path)

        log.info(f"  Transcribing {track_name}...")
        # Transcribe — let Whisper detect language but override if it picks something other than en/es
        result = model.transcribe(audio, batch_size=16)
        detected = result.get("language", "en")
        if detected not in ("en", "es"):
            log.warning(f"  Detected '{detected}' — overriding to 'en' (only en/es expected)")
            result = model.transcribe(audio, batch_size=16, language="en")
        language = result.get("language", "en")
        log.info(f"  Language detected: {language}")

        # Align whisper output for accurate timestamps
        log.info(f"  Aligning timestamps...")
        align_model, align_metadata = whisperx.load_align_model(
            language_code=language, device=DEVICE
        )
        result = whisperx.align(
            result["segments"], align_model, align_metadata, audio, DEVICE,
            return_char_alignments=False,
        )

        log.info(f"  {track_name}: {len(result.get('segments', []))} segments")
        result["text"] = " ".join(s.get("text", "") for s in result.get("segments", []))
        result["language"] = language
        return result
    except Exception as e:
        log.error(f"  {track_name} transcription failed: {e}")
        return None
    finally:
        os.unlink(tmp_path)


async def _diarize_track(audio_file: UploadFile, transcription_result, diarize_pipeline, model, whisperx):
    """Diarize a system audio track — identify different speakers."""
    # Save audio to temp again for diarization
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        content = await audio_file.read()
        tmp.write(content)
        tmp_path = tmp.name

    try:
        audio = whisperx.load_audio(tmp_path)

        # Run diarization
        log.info("  Running speaker diarization...")
        diarize_segments = diarize_pipeline(tmp_path)

        # Assign speakers to transcript segments
        log.info("  Assigning speakers to segments...")
        result = whisperx.assign_word_speakers(diarize_segments, transcription_result)

        # Extract speaker embeddings
        embeddings = {}
        if hasattr(diarize_segments, 'labels'):
            from pyannote.audio import Inference
            embedding_model = Inference(
                "pyannote/embedding",
                token=HF_TOKEN,
                window="whole",
            )
            embedding_model.to(torch.device(DEVICE))

            for speaker_label in diarize_segments.labels():
                # Get the longest segment for this speaker
                speaker_segments = [
                    (seg.start, seg.end) for seg, _, label in diarize_segments.itertracks(yield_label=True)
                    if label == speaker_label
                ]
                if speaker_segments:
                    # Use the longest segment for embedding
                    longest = max(speaker_segments, key=lambda s: s[1] - s[0])
                    try:
                        # Extract embedding from the audio segment
                        import torchaudio
                        waveform, sr = torchaudio.load(tmp_path)
                        start_sample = int(longest[0] * sr)
                        end_sample = int(longest[1] * sr)
                        segment_waveform = waveform[:, start_sample:end_sample]

                        # Save segment to temp for embedding extraction
                        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as seg_tmp:
                            torchaudio.save(seg_tmp.name, segment_waveform, sr)
                            emb = embedding_model(seg_tmp.name)
                            embeddings[speaker_label] = emb.flatten().tolist()
                            os.unlink(seg_tmp.name)
                    except Exception as e:
                        log.warning(f"  Embedding extraction failed for {speaker_label}: {e}")

        segments = result.get("segments", [])
        log.info(f"  Diarization complete: {len(set(s.get('speaker','?') for s in segments))} speakers identified")
        return segments, embeddings

    except Exception as e:
        log.error(f"  Diarization error: {e}")
        raise
    finally:
        os.unlink(tmp_path)


@app.post("/transcribe_b64")
async def transcribe_b64(request: dict):
    """
    Transcribe from base64-encoded audio (sent as JSON from n8n).
    Accepts: { mic_audio_b64: "...", sys_audio_b64: "...", user: "john", title: "...", ... }
    """
    import base64
    import whisperx

    mic_user = request.get("user", "unknown")
    log.info(f"Processing meeting (b64): {request.get('title', '?')} (user: {mic_user})")

    results = {
        "mic_transcript": None,
        "sys_transcript": None,
        "combined_segments": [],
        "speaker_embeddings": {},
        "metadata": {k: v for k, v in request.items() if k not in ("mic_audio_b64", "sys_audio_b64")},
    }

    model = get_whisperx_model()
    diarize_pipeline = get_diarize_pipeline()

    # Process mic track
    if request.get("mic_audio_b64"):
        log.info("Processing mic track (b64)...")
        mic_bytes = base64.b64decode(request["mic_audio_b64"])
        mic_ext = ".ogg" if request.get("mic_format") == "ogg" else ".wav"
        mic_result = await _process_bytes(mic_bytes, model, "mic", whisperx, ext=mic_ext)
        if mic_result:
            results["mic_transcript"] = mic_result["text"]
            for seg in mic_result.get("segments", []):
                seg["speaker"] = f"MIC_USER ({mic_user})"
            results["combined_segments"].extend(mic_result.get("segments", []))

    # Process system track
    if request.get("sys_audio_b64"):
        log.info("Processing sys track (b64)...")
        sys_bytes = base64.b64decode(request["sys_audio_b64"])
        sys_ext = ".ogg" if request.get("sys_format") == "ogg" else ".wav"
        sys_result = await _process_bytes(sys_bytes, model, "sys", whisperx, ext=sys_ext)
        if sys_result:
            results["sys_transcript"] = sys_result["text"]
            # Diarize
            if diarize_pipeline and sys_result.get("segments"):
                log.info("Diarizing system track...")
                try:
                    sys_segments, embeddings = await _diarize_bytes(
                        sys_bytes, sys_result, diarize_pipeline, model, whisperx, ext=sys_ext
                    )
                    results["combined_segments"].extend(sys_segments)
                    results["speaker_embeddings"] = embeddings
                except Exception as e:
                    log.error(f"Diarization failed: {e}")
                    for seg in sys_result.get("segments", []):
                        seg["speaker"] = "SYSTEM_UNKNOWN"
                    results["combined_segments"].extend(sys_result.get("segments", []))
            else:
                for seg in sys_result.get("segments", []):
                    seg["speaker"] = "SYSTEM_UNKNOWN"
                results["combined_segments"].extend(sys_result.get("segments", []))

    # Sort and build transcript
    results["combined_segments"].sort(key=lambda s: s.get("start", 0))
    lines = []
    for seg in results["combined_segments"]:
        speaker = seg.get("speaker", "?")
        start = seg.get("start", 0)
        text = seg.get("text", "").strip()
        if text:
            minutes = int(start // 60)
            seconds = int(start % 60)
            lines.append(f"[{minutes:02d}:{seconds:02d}] {speaker}: {text}")
    results["full_transcript"] = "\n".join(lines)

    log.info(f"Done: {len(results['combined_segments'])} segments, {len(results['speaker_embeddings'])} speakers")
    return results


async def _process_bytes(audio_bytes, model, track_name, whisperx, ext=".wav"):
    """Transcribe audio from bytes."""
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name
    try:
        log.info(f"  Loading audio: {track_name} ({len(audio_bytes)} bytes)")
        audio = whisperx.load_audio(tmp_path)
        log.info(f"  Transcribing {track_name}...")
        # Transcribe — let Whisper detect language but override if it picks something other than en/es
        result = model.transcribe(audio, batch_size=16)
        detected = result.get("language", "en")
        if detected not in ("en", "es"):
            log.warning(f"  Detected '{detected}' — overriding to 'en' (only en/es expected)")
            result = model.transcribe(audio, batch_size=16, language="en")
        language = result.get("language", "en")
        log.info(f"  Language: {language}")
        align_model, align_metadata = whisperx.load_align_model(language_code=language, device=DEVICE)
        result = whisperx.align(result["segments"], align_model, align_metadata, audio, DEVICE, return_char_alignments=False)
        result["text"] = " ".join(s.get("text", "") for s in result.get("segments", []))
        result["language"] = language
        return result
    except Exception as e:
        log.error(f"  {track_name} failed: {e}")
        return None
    finally:
        os.unlink(tmp_path)


async def _diarize_bytes(audio_bytes, transcription_result, diarize_pipeline, model, whisperx, ext=".wav"):
    """Diarize from bytes."""
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name
    try:
        audio = whisperx.load_audio(tmp_path)
        log.info("  Running speaker diarization...")
        diarize_segments = diarize_pipeline(tmp_path)
        result = whisperx.assign_word_speakers(diarize_segments, transcription_result)
        embeddings = {}
        # TODO: extract speaker embeddings here
        segments = result.get("segments", [])
        log.info(f"  Diarization: {len(set(s.get('speaker','?') for s in segments))} speakers")
        return segments, embeddings
    except Exception as e:
        log.error(f"  Diarization error: {e}")
        raise
    finally:
        os.unlink(tmp_path)


@app.post("/unload")
async def unload():
    """Release all models from VRAM. Call after meeting processing is complete."""
    global _whisperx_model, _diarize_pipeline
    freed = []
    if _whisperx_model is not None:
        _whisperx_model = None
        freed.append("whisperx")
    if _diarize_pipeline is not None:
        _diarize_pipeline = None
        freed.append("pyannote")
    # Force CUDA to release memory
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    log.info(f"Unloaded models: {freed or 'none loaded'}")
    return {"unloaded": freed, "vram_free": "cache cleared"}


@app.post("/identify")
async def identify_speakers(request_body: dict):
    """
    Match speaker embeddings against the database.
    Called by dnvzombie after receiving embeddings from /transcribe.

    Body:
      {
        "embeddings": {"SPEAKER_00": [...], "SPEAKER_01": [...]},
        "mic_user": "john",
        "attendee_emails": ["obed@aes.com", ...],
        "contact_lookup": {"obed@aes.com": {"fullName": "Obed Santos", ...}}
      }

    Note: The actual matching is done by speaker_embeddings.py on dnvzombie.
    This endpoint is a placeholder — identification runs on the brain, not the muscle.
    """
    return {
        "message": "Speaker identification should be called on dnvzombie, not rexharrison",
        "hint": "Use speaker_embeddings.py on dnvzombie with the embeddings from /transcribe"
    }


if __name__ == "__main__":
    log.info(f"Starting Meeting Processor on {DEVICE}")
    if DEVICE == "cuda":
        log.info(f"GPU: {torch.cuda.get_device_name(0)}")
    if not HF_TOKEN:
        log.warning("HF_TOKEN not set — diarization requires a HuggingFace token")
        log.warning("Get one at https://huggingface.co/settings/tokens")
        log.warning("Then set: $env:HF_TOKEN = 'hf_...'")
    uvicorn.run(app, host="0.0.0.0", port=8765)
