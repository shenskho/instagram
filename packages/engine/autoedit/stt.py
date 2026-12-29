"""Persian speech-to-text with Taraneh (taraneh.py), on this machine. transcribe() returns the lines of the review page:
[{"start": s, "end": e, "text": "...", "words": [{"w": "...", "s": s, "e": e}, ...]}, ...]"""
import os
import numpy as np
from . import taraneh

SR = 16000


class SttError(Exception):
    """A problem the creator can act on. `code` is turned into a Persian message by the worker."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


class Transcriber:
    name = taraneh.NAME

    def __init__(self, log=print):
        try:
            path = taraneh.ensure_model(log)
        except (OSError, ValueError) as e:   # no connection, no disk space, a damaged download
            raise SttError("model", f"{type(e).__name__}: {e}") from e
        log("  transcribing")
        from faster_whisper import BatchedInferencePipeline, WhisperModel
        threads = max(2, (os.cpu_count() or 2) - 1)
        self.model = BatchedInferencePipeline(WhisperModel(path, device="cpu", compute_type="int8", cpu_threads=threads))

    def transcribe(self, audio16k, regions):
        """`regions`: where someone speaks (speech_regions)."""
        audio = np.asarray(audio16k, np.float32)
        cuts = pieces(audio, regions)
        if not cuts:
            return []
        segs, _ = self.model.transcribe(audio, language="fa", beam_size=5, batch_size=4, without_timestamps=True, word_timestamps=True,
                                        clip_timestamps=[{"start": a, "end": b} for a, b in cuts])
        return group_words(join_affixes([(w.word, w.start, w.end) for s in segs for w in s.words or []]))


def speech_regions(audio16k, sr=SR):
    """Where someone is speaking (Silero VAD, shipped with faster-whisper). [[t0, t1], ...] in seconds."""
    from faster_whisper.vad import get_speech_timestamps, VadOptions
    ts = get_speech_timestamps(np.asarray(audio16k, np.float32), VadOptions(min_silence_duration_ms=300, speech_pad_ms=120))
    return [[round(x["start"] / sr, 2), round(x["end"] / sr, 2)] for x in ts]


def pieces(audio, regions, max_len=20.0, max_gap=1.0, pad=0.3, sr=SR):
    """[(t0, t1), ...] to transcribe one by one. Taraneh was trained on clips of up to 20 s: it stops writing at a long
    silence and invents text over an empty clip. So silences are left out and long speech is cut at its quietest moments."""
    islands = []
    for a, b in regions:
        if islands and a - islands[-1][1] < max_gap:
            islands[-1][1] = b
        else:
            islands.append([a, b])
    end = len(audio) / sr
    hop = sr // 50
    level = np.abs(audio[:len(audio) // hop * hop]).reshape(-1, hop).mean(1) if len(audio) >= hop else np.zeros(1)
    level = np.convolve(level, np.ones(10) / 10, mode="same")   # 0.2 s
    out = []
    for a, b in islands:
        a, b = max(0.0, a - pad), min(end, b + pad)
        while b - a > max_len:
            even = (b - a) / np.ceil((b - a) / (max_len - 3))   # about equal parts, so no tiny rest remains
            i = int((a + even - 3) * 50)
            cut = (i + int(np.argmin(level[i:i + 300]))) / 50   # the quietest moment within 3 s of an equal part
            out.append((round(a, 2), round(cut, 2)))
            a = cut
        out.append((round(a, 2), round(b, 2)))
    return out


def join_affixes(words):
    """«می خوام» and «کتاب ها» are one word on screen: joined with a half-space."""
    out = []
    for text, s, e in words:
        text = (text or "").strip().replace("ي", "ی").replace("ك", "ک")
        if not text:
            continue
        if out and s - out[-1][2] < 0.4 and (out[-1][0] in ("می", "نمی") or text in ("ها", "های", "هایی")):
            out[-1] = (out[-1][0] + "\u200c" + text, out[-1][1], e)
        else:
            out.append((text, s, e))
    return out


def group_words(words, gap=0.7, max_len=9.0, max_words=18):
    """Splits the word list into lines: at pauses, and a long line again at its longest inner pause."""
    lines, cur = [], []
    for text, s, e in words:
        w = {"w": text, "s": round(float(s), 2), "e": round(float(max(s, e)), 2)}
        if cur and w["s"] - cur[-1]["e"] >= gap:
            lines.append(cur); cur = []
        cur.append(w)
    lines += [cur] if cur else []

    def split(ws):
        if len(ws) <= max_words and ws[-1]["e"] - ws[0]["s"] <= max_len or len(ws) < 6:
            return [ws]
        # the pause between two words, minus a little for cuts far from the middle
        k = max(range(3, len(ws) - 2), key=lambda i: ws[i]["s"] - ws[i - 1]["e"] - 0.3 * abs(i / len(ws) - 0.5))
        return split(ws[:k]) + split(ws[k:])
    return [{"start": ws[0]["s"], "end": ws[-1]["e"], "text": " ".join(w["w"] for w in ws), "words": ws}
            for line in lines for ws in split(line)]
