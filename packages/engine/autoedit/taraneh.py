"""The Persian speech model: Taraneh-WMedium (Whisper medium fine-tuned on about 1,560 hours of Persian, MIT).
https://github.com/areffarhadi/persian-asr

The published checkpoint is 3 GB. It is downloaded once, converted here to 8-bit CTranslate2 (about 0.8 GB, the format
faster-whisper runs) and deleted. The conversion needs only numpy, so the worker image carries no PyTorch."""
import contextlib, json, math, os, shutil, struct, tempfile, time
import numpy as np
from .config import MODEL_CACHE
from .download import download

NAME = "Taraneh-WMedium"
URL = f"https://huggingface.co/areffarhadi/{NAME}/resolve/main/"
SMALL_FILES = ("config.json", "generation_config.json", "preprocessor_config.json", "vocab.json", "added_tokens.json", "merges.txt")
WEIGHTS = "model.safetensors"
# decoder (layer, head) pairs that follow the audio best; chosen by the authors (alignment/paper_heads.json)
ALIGNMENT_HEADS = [[19, 8], [16, 12]]


def model_dir():
    return os.path.join(MODEL_CACHE, NAME.lower())


def ensure_model(log=print):
    """Path of the ready model. The first call downloads and converts it; prints `stt-model <bytes> <total>` lines."""
    out = model_dir()
    if os.path.exists(os.path.join(out, "model.bin")):
        return out
    src = out + ".download"
    with _one_at_a_time(os.path.join(src, WEIGHTS + ".part"), log):
        if os.path.exists(os.path.join(out, "model.bin")):
            return out
        for name in SMALL_FILES:
            download(URL + name, os.path.join(src, name), log=lambda m: None)
        download(URL + WEIGHTS, os.path.join(src, WEIGHTS), log=log, tag="stt-model")
        log("stt-model convert")
        tmp = out + ".tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        convert(src, tmp)
        shutil.rmtree(out, ignore_errors=True)
        os.replace(tmp, out)
        shutil.rmtree(src, ignore_errors=True)
    return out


@contextlib.contextmanager
def _one_at_a_time(part, log):
    """The worker fetches the model when it starts, and an analysis may ask for it meanwhile: the second one waits."""
    try:
        import fcntl
    except ImportError:   # Windows without docker
        yield
        return
    with open(os.path.join(tempfile.gettempdir(), "autoedit-stt-model.lock"), "w") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if os.path.exists(part):
                    log(f"stt-model {os.path.getsize(part)} 3060000000")
                time.sleep(3)
        yield


# ---------------------------------------------------------------- conversion
def convert(src, out, quantization="int8"):
    """Hugging Face Whisper checkpoint -> CTranslate2. Same mapping as ctranslate2.converters.TransformersConverter."""
    from ctranslate2.specs import whisper_spec
    cfg, gen = _json(src, "config.json"), _json(src, "generation_config.json")
    with open(os.path.join(src, WEIGHTS), "rb", buffering=0) as f:
        n = struct.unpack("<Q", f.read(8))[0]
        index = json.loads(f.read(n))
        index.pop("__metadata__", None)
        if os.path.getsize(f.name) != 8 + n + max(t["data_offsets"][1] for t in index.values()):
            raise ValueError("the downloaded weights are incomplete")

        def tensor(name, half=True):
            t = index["model." + name]
            f.seek(8 + n + t["data_offsets"][0])
            a = np.fromfile(f, {"F32": np.float32, "F16": np.float16}[t["dtype"]], math.prod(t["shape"])).reshape(t["shape"])
            return a.astype(np.float16 if half and a.ndim > 1 else np.float32)   # half precision keeps the peak memory at 1.6 GB

        def linear(spec, *names):
            """Several layers with the same input are stored as one."""
            spec.weight = np.concatenate([tensor(x + ".weight") for x in names])
            spec.bias = np.concatenate([tensor(x + ".bias") if f"model.{x}.bias" in index
                                        else np.zeros(index[f"model.{x}.weight"]["shape"][0], np.float32) for x in names])

        def norm(spec, name):
            spec.gamma, spec.beta = tensor(name + ".weight"), tensor(name + ".bias")

        spec = whisper_spec.WhisperSpec(cfg["encoder_layers"], cfg["encoder_attention_heads"],
                                        cfg["decoder_layers"], cfg["decoder_attention_heads"])
        for side in ("encoder", "decoder"):
            s = getattr(spec, side)
            s.position_encodings.encodings = tensor(side + ".embed_positions.weight", half=False)
            norm(s.layer_norm, side + ".layer_norm")
            for i, layer in enumerate(s.layer):
                p = f"{side}.layers.{i}."
                linear(layer.self_attention.linear[0], *(p + f"self_attn.{x}_proj" for x in "qkv"))
                linear(layer.self_attention.linear[1], p + "self_attn.out_proj")
                norm(layer.self_attention.layer_norm, p + "self_attn_layer_norm")
                if side == "decoder":
                    linear(layer.attention.linear[0], p + "encoder_attn.q_proj")
                    linear(layer.attention.linear[1], p + "encoder_attn.k_proj", p + "encoder_attn.v_proj")
                    linear(layer.attention.linear[2], p + "encoder_attn.out_proj")
                    norm(layer.attention.layer_norm, p + "encoder_attn_layer_norm")
                linear(layer.ffn.linear_0, p + "fc1")
                linear(layer.ffn.linear_1, p + "fc2")
                norm(layer.ffn.layer_norm, p + "final_layer_norm")
        for conv in ("conv1", "conv2"):
            c = getattr(spec.encoder, conv)
            c.weight, c.bias = tensor(f"encoder.{conv}.weight"), tensor(f"encoder.{conv}.bias")
        spec.decoder.embeddings.weight = tensor("decoder.embed_tokens.weight")
        spec.decoder.projection.weight = spec.decoder.embeddings.weight   # Whisper ties the two

    vocab = {**_json(src, "vocab.json"), **_json(src, "added_tokens.json")}
    by_id = {i: t for t, i in vocab.items()}
    first_time = 1 + max(i for t, i in vocab.items() if not t.startswith("<|") or not t[2:3].isdigit())
    spec.register_vocabulary([by_id.get(i, "<|%.2f|>" % ((i - first_time) * 0.02)) for i in range(cfg["vocab_size"])])
    spec.config.suppress_ids = gen.get("suppress_tokens") or []
    spec.config.suppress_ids_begin = gen.get("begin_suppress_tokens") or []
    spec.config.lang_ids = list(range(vocab["<|startoftranscript|>"] + 1, vocab["<|translate|>"]))
    spec.config.alignment_heads = ALIGNMENT_HEADS
    spec.validate()
    spec.optimize(quantization)
    spec.save(out)
    _tokenizer(src, vocab).save(os.path.join(out, "tokenizer.json"))
    shutil.copy(os.path.join(src, "preprocessor_config.json"), out)


def _tokenizer(src, vocab):
    """The checkpoint has the tokenizer only in the old layout; faster-whisper reads tokenizer.json."""
    from tokenizers import AddedToken, Tokenizer, decoders, models, pre_tokenizers
    base = _json(src, "vocab.json")
    with open(os.path.join(src, "merges.txt"), encoding="utf-8") as f:
        merges = [tuple(line.split()) for line in f.read().split("\n") if line.strip() and not line.startswith("#version")]
    tok = Tokenizer(models.BPE(vocab=base, merges=merges))
    tok.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tok.decoder = decoders.ByteLevel()
    tok.add_tokens([AddedToken(t, normalized=False, special=not t[2:3].isdigit())
                    for t, i in sorted(vocab.items(), key=lambda x: x[1]) if t not in base or t == "<|endoftext|>"])
    wrong = [t for t, i in vocab.items() if tok.token_to_id(t) != i]
    if wrong:
        raise ValueError(f"tokenizer ids do not match the checkpoint: {wrong[:5]}")
    return tok


def _json(folder, name):
    with open(os.path.join(folder, name), encoding="utf-8") as f:
        return json.load(f)
