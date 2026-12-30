#!/usr/bin/env python3
"""可插拔和弦识别引擎注册表。

每个引擎实现 `detect(audio_path) -> [{"start", "end", "label"}, ...]`(MIREX/Harte 标签),
并声明元数据。01_extract.py 通过 ENGINES 注册表调用,新增引擎只需:
  1. 写一个 detect 函数(可懒加载重型依赖)
  2. 在 ENGINES 里 register 一行

质量分层(用于 ensemble 主引擎选择与降级顺序):
  tier 1: 验证充分、精度最高,优先作为主引擎
  tier 2: 可用,主要作为交叉验证的第二意见
"""
import os
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MODEL_DIR = Path(os.environ.get("CHORDS_MODEL_DIR",
                                        Path.home() / ".cache" / "chords-analysis" / "models"))

# BTC 权重仓库与固定版本(可复现:固定 commit,不用 main)
BTC_REPO = "puar-playground/btc-chord"
BTC_REVISION = "d436f2f664f5107cd987774279b8ce171846e376"   # pinned commit (reproducible)
BTC_FILES = ["config.json", "modeling_btc.py", "btc_model_large_voca.pt", "btc_model.pt"]


class Engine:
    def __init__(self, name, detect, tier, note="", vocabulary=None):
        self.name, self.detect, self.tier, self.note = name, detect, tier, note
        self.vocabulary = vocabulary or []


def _hf_endpoint():
    v = os.environ.get("CHORDS_HF_MIRROR") or os.environ.get("HF_ENDPOINT")
    if v and v.lower() == "none":
        return None
    return v or "https://hf-mirror.com"


def btc_local_dir() -> Path:
    return DEFAULT_MODEL_DIR / "btc-chord"


def btc_available() -> bool:
    """权重是否已就绪(不触发下载)。"""
    d = btc_local_dir()
    return all((d / f).exists() for f in ["config.json", "modeling_btc.py",
                                          "btc_model_large_voca.pt"])


def fetch_btc(revision=None) -> bool:
    """下载 BTC 权重与代码(镜像 + 固定 revision)。失败返回 False,绝不抛异常。"""
    try:
        from huggingface_hub import snapshot_download
    except Exception:
        return False
    d = btc_local_dir()
    d.mkdir(parents=True, exist_ok=True)
    ep = _hf_endpoint()
    try:
        snapshot_download(
            repo_id=BTC_REPO,
            revision=revision or os.environ.get("CHORDS_BTC_REVISION"),
            local_dir=str(d),
            allow_patterns=["*.py", "*.json", "*.pt"],
            endpoint=ep,
            max_workers=4,
        )
        return btc_available()
    except Exception as e:
        print(f"  [btc] weight fetch failed: {type(e).__name__}: {e}", flush=True)
        return False


def _viterbi_smooth(log_probs, switch_penalty: float = 2.0):
    """Exact O(T*C) sticky-HMM Viterbi decoding over frame log-probabilities.

    Absorbs 1-2 frame boundary flickers without flattening genuine chord changes.
    """
    import numpy as np

    lp = np.asarray(log_probs, dtype=np.float64)
    if lp.ndim != 2 or lp.shape[0] == 0:
        return np.zeros(0, dtype=np.int32)
    if switch_penalty <= 0.0 or lp.shape[0] == 1:
        return lp.argmax(axis=-1).astype(np.int32)

    frames, classes = lp.shape
    dp = lp[0].copy()
    backptr = np.zeros((frames, classes), dtype=np.int32)
    indices = np.arange(classes, dtype=np.int32)
    for t in range(1, frames):
        best_prev = int(np.argmax(dp))
        switch_val = dp[best_prev] - switch_penalty
        stay = dp >= switch_val
        backptr[t] = np.where(stay, indices, best_prev)
        dp = lp[t] + np.where(stay, dp, switch_val)

    path = np.zeros(frames, dtype=np.int32)
    path[-1] = int(np.argmax(dp))
    for t in range(frames - 2, -1, -1):
        path[t] = backptr[t + 1, path[t + 1]]
    return path


def _decode_btc_frames(path, idx_to_chord, frame_sec: float, duration: float):
    """Collapse frame class indices into normalized Harte chord intervals."""
    if len(path) == 0:
        return []

    def norm_label(idx: int) -> str:
        label = str(idx_to_chord[idx])
        if ":" not in label and label != "N":
            label = f"{label}:maj"
        return label

    out = []
    cur = int(path[0])
    start_idx = 0
    for i in range(1, len(path)):
        nxt = int(path[i])
        if nxt != cur:
            s = round(start_idx * frame_sec, 3)
            e = round(min(duration, i * frame_sec), 3)
            if e > s:
                out.append({"start": s, "end": e, "label": norm_label(cur)})
            cur = nxt
            start_idx = i
    s = round(start_idx * frame_sec, 3)
    e = round(max(s, duration), 3)
    if e > s:
        out.append({"start": s, "end": e, "label": norm_label(cur)})
    return out


def _btc_sliding_predict(wrapper, audio, *, stride: int = 18, switch_penalty: float = 2.0):
    """Overlapping sliding-window BTC inference on one continuous full-track CQT.

    Eliminates BTC's disjoint 10.0s chunk seams (both CQT reflection cuts and
    Transformer edge hallucinations) by center-weighting log-probabilities across
    overlapping 108-frame windows, followed by mild sticky-HMM Viterbi decoding.
    """
    import librosa
    import numpy as np
    import torch
    import torch.nn.functional as F

    sr_target = 22050
    n_bins = 144
    bins_per_octave = 24
    hop_length = 2048
    timestep = int(getattr(wrapper.model, "timestep", 108))

    wav, _ = librosa.load(str(audio), sr=sr_target, mono=True)
    duration = len(wav) / float(sr_target)
    if len(wav) == 0:
        return []

    cqt = librosa.cqt(
        wav, sr=sr_target, n_bins=n_bins,
        bins_per_octave=bins_per_octave, hop_length=hop_length,
    )
    feat = (np.log(np.abs(cqt) + 1e-6).T - wrapper._mean) / wrapper._std
    total_frames = feat.shape[0]
    if total_frames == 0:
        return []

    step = max(1, min(int(stride), timestep))
    if total_frames <= timestep:
        padded = np.pad(feat, ((0, timestep - total_frames), (0, 0)), mode="constant")
        starts = [0]
    else:
        padded = feat
        starts = list(range(0, total_frames - timestep + 1, step))
        if starts[-1] != total_frames - timestep:
            starts.append(total_frames - timestep)

    # Smooth center-peaked weighting: edge frames of each 10s window carry 20x less weight
    # than interior frames, while retaining a 0.05 floor for clean track start/end coverage.
    win = (0.05 + 0.95 * (np.hanning(timestep + 2)[1:-1] ** 1.5)).astype(np.float64)
    num_classes = len(wrapper._idx_to_chord)
    lp_sum = np.zeros((total_frames, num_classes), dtype=np.float64)
    w_sum = np.zeros((total_frames, 1), dtype=np.float64)

    batch = np.stack([padded[s:s + timestep] for s in starts], axis=0)
    with torch.no_grad():
        x = torch.tensor(batch, dtype=torch.float32, device=wrapper._device)
        for b0 in range(0, len(starts), 16):
            xb = x[b0:b0 + 16]
            attn_out, _ = wrapper.model.self_attn_layers(xb)
            logits = wrapper.model.output_layer.output_projection(attn_out)
            log_probs = F.log_softmax(logits, dim=-1).cpu().numpy()
            for k, s in enumerate(starts[b0:b0 + 16]):
                length = min(timestep, total_frames - s)
                lp_sum[s:s + length] += log_probs[k, :length] * win[:length, None]
                w_sum[s:s + length] += win[:length, None]

    avg_lp = lp_sum / np.maximum(w_sum, 1e-9)
    path = _viterbi_smooth(avg_lp, switch_penalty=switch_penalty)
    frame_sec = hop_length / float(sr_target)
    return _decode_btc_frames(path, wrapper._idx_to_chord, frame_sec, duration)


def _btc_detect(audio):
    """BTC 大词汇(170 和弦)推理。权重缺失时尝试自动拉取一次,仍失败则抛出。"""
    from transformers import AutoModel

    if not btc_available():
        if not fetch_btc():
            raise RuntimeError("BTC weights unavailable")

    model = AutoModel.from_pretrained(
        str(btc_local_dir()), trust_remote_code=True,
        large_voca=True, device="cpu")

    stride_env = os.environ.get("CHORDS_BTC_STRIDE", "18").strip().lower()
    pen_env = os.environ.get("CHORDS_BTC_SWITCH_PENALTY", "2.0").strip()
    can_slide = (
        stride_env not in ("0", "off", "false", "disjoint")
        and hasattr(model, "model")
        and hasattr(model.model, "self_attn_layers")
        and hasattr(model.model, "output_layer")
        and hasattr(model.model.output_layer, "output_projection")
        and hasattr(model, "_mean")
        and hasattr(model, "_std")
        and hasattr(model, "_idx_to_chord")
    )
    if can_slide:
        stride = int(stride_env) if stride_env.isdigit() else 18
        switch_penalty = float(pen_env) if pen_env else 2.0
        return _btc_sliding_predict(model, audio, stride=stride, switch_penalty=switch_penalty)

    preds = model.predict(str(audio))
    out = []
    for p in preds:
        label = p.get("chord") or p.get("label")
        if not label:
            continue
        # Harte 记法 'C' (无性质) 视为 maj
        if ":" not in label and label != "N":
            label = f"{label}:maj"
        out.append({"start": float(p["start"]), "end": float(p["end"]),
                    "label": str(label)})
    return out


# ---------------------------------------------------------------- tier 1

def _madmom_dcchord(audio):
    from madmom.audio.chroma import DeepChromaProcessor
    from madmom.features.chords import DeepChromaChordRecognitionProcessor
    decoded = DeepChromaChordRecognitionProcessor()(DeepChromaProcessor()(str(audio)))
    return [{"start": float(s), "end": float(e), "label": str(l)} for s, e, l in decoded]


def _madmom_cnn(audio):
    from madmom.features.chords import CNNChordFeatureProcessor, CRFChordRecognitionProcessor
    decoded = CRFChordRecognitionProcessor()(CNNChordFeatureProcessor()(str(audio)))
    return [{"start": float(s), "end": float(e), "label": str(l)} for s, e, l in decoded]


# ---------------------------------------------------------------- registry
# 顺序即降级顺序;ensemble 取前两个不同 tier 或不同模型的引擎。

ENGINES = [
    Engine("btc-170", _btc_detect, tier=1,
           note="BTC bi-directional transformer, 170-chord vocabulary (ISMIR19). "
                "Large vocabulary: 7ths/sus/dim/aug. Requires transformers.",
           vocabulary=["maj", "min", "dim", "aug", "maj7", "min7", "7", "hdim7",
                       "dim7", "sus2", "sus4", "6", "min6"]),
    Engine("madmom-dcchord", _madmom_dcchord, tier=1,
           note="DeepChroma CNN + chord decoding (ISMIR16). Fallback primary."),
    Engine("madmom-cnn", _madmom_cnn, tier=2,
           note="CNN features + CRF (ISMIR18). Independent second opinion, maj/min only."),
]

BY_NAME = {}
def _rebuild_index():
    BY_NAME.clear()
    BY_NAME.update({e.name: e for e in ENGINES})
_rebuild_index()


def register(name, detect, tier, note="", vocabulary=None):
    """运行时注册引擎(测试或插件用)。"""
    e = Engine(name, detect, tier, note, vocabulary)
    ENGINES.append(e)
    BY_NAME[e.name] = e
    return e


def pick(names):
    """按名称列表取引擎,返回 [(name, detect), ...];忽略未知名称。"""
    return [(e.name, e.detect) for n in names if (e := BY_NAME.get(n))]


def default_ensemble():
    """默认 ensemble:精度最高的两个独立引擎。

    优先 BTC(大词汇)+ madmom-cnn(独立架构,用于交叉验证);
    BTC 权重不可用时退化为 madmom 双引擎。返回 [(name, detect), ...]。"""
    btc = BY_NAME.get("btc-170")
    cnn = BY_NAME.get("madmom-cnn")
    dc = BY_NAME.get("madmom-dcchord")
    if btc and btc_local_dir().joinpath("btc_model_large_voca.pt").exists():
        sel = [btc, cnn] if cnn else [btc]
    else:
        sel = [dc, cnn] if (dc and cnn) else [dc or cnn]
    return [(e.name, e.detect) for e in sel if e]

