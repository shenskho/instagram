"""Speech-to-text backends. All return the same structure:
[{"start": s, "end": e, "text": "...", "words": [{"w": "...", "s": s, "e": e}, ...]}, ...]

  elevenlabs  ElevenLabs Scribe through the official SDK (github.com/elevenlabs/elevenlabs-python).
              Needs ELEVENLABS_API_KEY; the audio is sent to ElevenLabs.
  local       Whisper on this machine. WHISPER_MODEL picks the size: small (bundled, weak for Persian),
              or large-v3-turbo / large-v3 (much better, downloaded once from Hugging Face)."""
import os, re
import numpy as np
from .config import MODEL_CACHE, WHISPER_DIR


class SttError(Exception):
    """A problem the creator can act on. `code` is turned into a Persian message by the worker."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


class LocalWhisper:
    """faster-whisper (int8, CPU). Free and offline."""
    invents = True   # writes text over silence and music, so its lines are checked against detected speech

    def __init__(self, model=None, threads=None):
        from faster_whisper import WhisperModel
        size = model or os.environ.get("WHISPER_MODEL") or "small"
        self.name = f"local:whisper-{size}"
        kw = {"device": "cpu", "compute_type": "int8", "cpu_threads": threads or max(2, (os.cpu_count() or 2) - 1)}
        if size == "small":
            self.model = WhisperModel(WHISPER_DIR, **kw)
            return
        try:
            self.model = WhisperModel(size, download_root=os.path.join(MODEL_CACHE, "whisper"), **kw)
        except Exception as e:   # unknown name, no network, no disk space
            raise SttError("model", f"{size}: {e}") from e

    def transcribe(self, audio16k, language="fa", prompt=None):
        segs, _ = self.model.transcribe(np.asarray(audio16k, np.float32), language=language, beam_size=5,
                                        word_timestamps=True, initial_prompt=prompt, condition_on_previous_text=False)
        out = []
        for s in segs:
            out.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip(),
                        "words": [{"w": w.word.strip(), "s": round(w.start, 2), "e": round(w.end, 2)} for w in s.words]})
        return out


class ElevenLabsScribe:
    """Hosted speech-to-text with a time for every word."""
    invents = False

    def __init__(self, api_key=None, model=None, base_url=None):
        key = (api_key or os.environ.get("ELEVENLABS_API_KEY") or "").strip()
        if not key:
            raise SttError("no_key")
        from elevenlabs.client import ElevenLabs
        self.model = model or os.environ.get("ELEVENLABS_STT_MODEL") or "scribe_v3"
        self.name = f"elevenlabs:{self.model}"
        # Where the service is not offered it answers with a redirect to a help page. Following it would hide the reason.
        self.client = ElevenLabs(api_key=key, base_url=base_url, timeout=300, follow_redirects=False)

    def transcribe(self, audio16k, language="fa", prompt=None):
        import httpx
        from elevenlabs.core.api_error import ApiError
        pcm = (np.clip(np.asarray(audio16k, np.float32), -1, 1) * 32767).astype("<i2").tobytes()
        extra = {"keyterms": terms} if (terms := keyterms(os.environ.get("STT_KEYTERMS", ""))) else {}
        try:
            r = self.client.speech_to_text.convert(
                model_id=self.model, file=("audio.pcm", pcm, "application/octet-stream"), file_format="pcm_s16le_16",
                language_code=language, timestamps_granularity="word", tag_audio_events=False, diarize=False, **extra)
        except ApiError as e:
            raise SttError(*explain(e.status_code, e.body)) from e
        except httpx.HTTPError as e:
            raise SttError("network", f"{type(e).__name__}: {e}") from e
        return group_words([(w.text, w.start, w.end) for w in r.words if w.type == "word"])


def keyterms(text):
    """Names the model should expect («ملوفیت، مبینا حسینیان»), within the limits of the API."""
    terms = [re.sub(r"[<>{}\[\]\\]", "", t).strip() for t in re.split(r"[,،\n]", text or "")]
    return [t for t in dict.fromkeys(terms) if t and len(t) <= 50 and len(t.split()) <= 5][:100]


def explain(status, body):
    """(code, detail) for a refused ElevenLabs request."""
    d = body.get("detail", body) if isinstance(body, dict) else body
    why = str(d.get("status") or d.get("code") or "") if isinstance(d, dict) else ""
    msg = str(d.get("message") or d) if isinstance(d, dict) else str(d or "")
    detail = f"HTTP {status} {why} {msg[:300]}".strip()
    if "quota" in why or status == 402:
        return "quota", detail
    if status == 401 and "unusual" not in why:
        return "bad_key", detail
    if 300 <= (status or 0) < 400 or (status == 403 and not isinstance(body, dict)):
        return "region", detail
    if status == 429:
        return "busy", detail
    if (status or 0) >= 500:
        return "server", detail
    return "refused", detail


def group_words(words, gap=0.7, max_len=9.0, max_words=18):
    """Splits a flat word list into lines for the review page: at sentence ends, at pauses, or when a line gets long."""
    out, cur = [], []

    def flush():
        if cur:
            out.append({"start": cur[0]["s"], "end": cur[-1]["e"], "text": " ".join(w["w"] for w in cur), "words": list(cur)})
            cur.clear()
    for text, s, e in words:
        text = (text or "").strip()
        if not text or s is None:
            continue
        s, e = round(float(s), 2), round(float(e if e is not None else s), 2)
        if cur and (s - cur[-1]["e"] >= gap or e - cur[0]["s"] > max_len or len(cur) >= max_words):
            flush()
        cur.append({"w": text, "s": s, "e": max(e, s)})
        if len(cur) >= 3 and re.search(r"[.!?؟…]$", text):
            flush()
    flush()
    return out


def speech_regions(audio16k, sr=16000):
    """Where someone is speaking (Silero VAD, shipped with faster-whisper). [[t0, t1], ...] in seconds."""
    try:
        from faster_whisper.vad import get_speech_timestamps, VadOptions
    except ImportError:  # no local STT installed: assume the whole track may contain speech
        return [[0.0, round(len(audio16k) / sr, 2)]] if len(audio16k) else []
    ts = get_speech_timestamps(np.asarray(audio16k, np.float32), VadOptions(min_silence_duration_ms=300, speech_pad_ms=120))
    return [[round(x["start"] / sr, 2), round(x["end"] / sr, 2)] for x in ts]


def keep_spoken(segments, regions, min_overlap=0.3):
    """Whisper invents text over silence and music; keep segments that mostly overlap detected speech."""
    out = []
    for s in segments:
        d = max(0.01, s["end"] - s["start"])
        ov = sum(max(0.0, min(s["end"], b) - max(s["start"], a)) for a, b in regions)
        if ov / d >= min_overlap:
            out.append(s)
    return out


def get(name="local", **kw):
    if name not in ("local", "elevenlabs"):
        raise SttError("unknown", name)
    return {"local": LocalWhisper, "elevenlabs": ElevenLabsScribe}[name](**kw)
