# -*- coding: utf-8 -*-
"""pi-audio — Pi Agent 的音频探针组件（AI/人工均可用）。

子命令：
  probe <audio> [--panns] [--notes]
      浅层特征指纹（BPM/调/打击比/能量弧/音区分布）+ 可选 PANNs 判别
      （乐器构成、genre 倾向、有词/无词判别）。输出紧凑 JSON（stdout）。
      风格命名刻意留给上层 LLM：本工具只出结构化事实，不下审美结论。

  pair-diff <vocal> <inst> [--midi OUT.mid] [--tol 0.08] [--advanced]
      有词/无词配对差分：按 (pitch, start±tol) 消耗式匹配去除伴奏音符，
      残差=人声贡献；经"最高音抢占"单音化后可直接喂
      synthv-agent-bridge 的 import_monophonic_score（≤512 音符时）。

  source-style <audio>
      离线提取可解释的参考演唱特征（不下载模型），输出纯 JSON。

依赖：librosa / numpy / basic-pitch / pretty-midi；PANNs 判别需
torch(CPU 即可) + panns-inference。Python ≤3.11（basic-pitch 生态限制）。
"""
import argparse
from functools import lru_cache
import json
import os
import sys

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
SOURCE_STYLE_ANALYSIS_SECONDS = 45

# AudioSet 中的风格/情绪类标签（供相对排序；绝对概率普遍偏低，不可单独当结论）
GENREISH = {
    "Pop music", "Rock music", "Electronic music", "Classical music", "Jazz",
    "Hip hop music", "Soundtrack music", "Video game music", "Dance music",
    "Techno", "House music", "Trance music", "Ambient music", "New-age music",
    "Folk music", "Country", "Rhythm and blues", "Soul music", "Funk",
    "Heavy metal", "Punk rock", "Disco", "Electronica", "Electronic dance music",
    "Drum and bass", "Dubstep", "Progressive rock", "Music of Asia",
    "Traditional music", "Opera", "Swing music", "Blues", "Theme music",
    "Happy music", "Sad music", "Tender music", "Exciting music", "Angry music",
    "Scary music", "Music for children", "Lullaby",
}
INSTRUMENTISH = {
    "Piano", "Electric piano", "Acoustic guitar", "Electric guitar", "Bass guitar",
    "Drum kit", "Drum machine", "Synthesizer", "Violin, fiddle", "Cello",
    "Orchestra", "String section", "Brass instrument", "Trumpet", "Saxophone",
    "Flute", "Organ", "Harp", "Bell", "Marimba, xylophone", "Glockenspiel",
    "Choir", "Keyboard (musical)",
}
VOCALISH = {"Speech", "Singing", "Female singing", "Male singing", "Child singing", "Choir", "A capella"}


def note_name(p: int) -> str:
    return f"{NOTE_NAMES[p % 12]}{p // 12 - 1}"


def data_root():
    """统一数据根：模型、输出、配置与历史都保存在同一个根目录。"""
    import os
    import pathlib

    configured = os.environ.get("SYNTHV_TOOLBOX_DATA_ROOT")
    return pathlib.Path(configured).expanduser().resolve() if configured else pathlib.Path.home() / ".SynthVcopilot"


def safe_output_path(name_or_rel: str, subdir: str = "output", suffix: str | None = None,
                     allow_external: bool = False):
    """把（可能来自外部的）输出路径安全落到组件数据根下。

    规则：硬禁止 `..` 穿透；相对路径落到 `<root>/<subdir>/` 下；
    绝对路径默认仅当**已在数据根内**时放行；经受信任调用方验证的
    `allow_external` 路径可写到用户选择的目录。
    可选强制扩展名。
    """
    import pathlib

    root = data_root()
    p = pathlib.PurePath(name_or_rel)
    if any(part == ".." for part in p.parts):
        raise ValueError(f"路径含 '..'，禁止穿透: {name_or_rel}")
    if p.is_absolute():
        resolved = pathlib.Path(name_or_rel).resolve()
        if allow_external:
            if suffix and resolved.suffix.lower() != suffix:
                resolved = resolved.with_suffix(suffix)
            resolved.parent.mkdir(parents=True, exist_ok=True)
            return resolved
        try:
            resolved.relative_to(root.resolve())
        except ValueError:
            raise ValueError(f"绝对路径不在数据根 {root} 内，拒绝: {name_or_rel}")
        out = resolved
    else:
        out = root / subdir / p
    out = pathlib.Path(out)
    if suffix and out.suffix.lower() != suffix:
        out = out.with_suffix(suffix)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        raise FileExistsError(f"输出文件已存在，拒绝覆盖: {out}")
    return out


def _download(dest, url):
    import os
    import urllib.request

    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return
    print(f"downloading {os.path.basename(dest)} ...", file=sys.stderr)
    tmp = str(dest) + ".part"
    urllib.request.urlretrieve(url, tmp)
    os.replace(tmp, dest)


PANNS_CKPT_URL = "https://zenodo.org/record/3987831/files/Cnn14_mAP%3D0.431.pth?download=1"
PANNS_CSV_URL = "https://raw.githubusercontent.com/qiuqiangkong/audioset_tagging_cnn/master/metadata/class_labels_indices.csv"


def _ensure_panns_assets():
    """预置 PANNs 资产。checkpoint(~300MB) 放统一数据根 models/panns/ 下；
    标签 CSV 因 panns_inference 库在 import 时硬编码读 ~/panns_data/，只能放在
    该处（唯一的根外例外，~60KB，已在 README 说明）。
    下载用标准库 urllib（库自带的 wget 在 Windows 上不可用）。

    返回 checkpoint 绝对路径（显式传给 AudioTagging，避免库把大模型下到根外）。
    """
    import os

    if os.environ.get("SYNTHV_TOOLBOX_DATA_ROOT"):
        raise RuntimeError("PANNs labels require a home-directory data path; isolated desktop runs do not write there.")

    models = data_root() / "models" / "panns"
    models.mkdir(parents=True, exist_ok=True)
    ckpt = models / "Cnn14_mAP=0.431.pth"
    _download(ckpt, PANNS_CKPT_URL)

    legacy = os.path.join(os.path.expanduser("~"), "panns_data")
    os.makedirs(legacy, exist_ok=True)
    _download(os.path.join(legacy, "class_labels_indices.csv"), PANNS_CSV_URL)
    return str(ckpt)


def extract_notes(path: str):
    """basic-pitch 音符提取 → [{pitch,start,end,velocity}]，按 start 排序。"""
    import contextlib

    from basic_pitch import FilenameSuffix, build_icassp_2022_model_path
    from basic_pitch.inference import Model, predict

    # basic-pitch 会往 stdout 打印进度行，污染本工具的纯 JSON 输出——改道 stderr。
    with contextlib.redirect_stdout(sys.stderr):
        model = basic_pitch_model(Model, build_icassp_2022_model_path(FilenameSuffix.onnx))
        _, _, note_events = predict(path, model_or_model_path=model)
    notes = [
        {
            "pitch": int(p),
            "start": round(float(s), 3),
            "end": round(float(e), 3),
            "velocity": int(a * 127),
        }
        for (s, e, p, a, _bends) in note_events
    ]
    notes.sort(key=lambda n: n["start"])
    return notes, model.inference_info


@lru_cache(maxsize=1)
def basic_pitch_model(model_type, model_path):
    import onnxruntime as ort

    class HardwareOnnxModel(model_type):
        def __init__(self, path):
            mode = os.environ.get("SYNTHV_TOOLBOX_INFERENCE_DEVICE", "auto").strip().lower() or "auto"
            if mode not in {"auto", "cpu"}:
                raise ValueError("SYNTHV_TOOLBOX_INFERENCE_DEVICE must be 'auto' or 'cpu'.")
            available = ort.get_available_providers()
            if "CPUExecutionProvider" not in available:
                raise RuntimeError("ONNX Runtime does not provide CPUExecutionProvider.")
            preferred = hardware_provider_priority()
            hardware_available = [provider for provider in preferred if provider in available]
            selected = [] if mode == "cpu" else hardware_available
            requested = [*selected, "CPUExecutionProvider"]
            options = ort.SessionOptions()
            if "DmlExecutionProvider" in selected:
                options.enable_mem_pattern = False
                options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            self.model_type = model_type.MODEL_TYPES.ONNX
            self.model = ort.InferenceSession(
                str(path),
                sess_options=options,
                providers=requested,
                enable_fallback=0,
            )
            self.model.disable_fallback()
            actual = self.model.get_providers()
            self.inference_info = {
                "deviceMode": mode,
                "availableProviders": available,
                "availableHardwareProviders": hardware_available,
                "hardwareAvailable": bool(hardware_available),
                "requestedProviders": requested,
                "actualProviders": actual,
                "hardwareProvider": next((provider for provider in actual if provider != "CPUExecutionProvider"), None),
                "hardwareEnabled": any(provider != "CPUExecutionProvider" for provider in actual),
            }

    return HardwareOnnxModel(model_path)


def hardware_provider_priority():
    if sys.platform == "darwin":
        return ["CoreMLExecutionProvider"]
    if sys.platform == "win32":
        return ["CUDAExecutionProvider", "DmlExecutionProvider"]
    return ["CUDAExecutionProvider"]


def cmd_probe(args) -> dict:
    import librosa

    y, sr = librosa.load(args.audio, sr=22050, mono=True)
    duration = len(y) / sr

    tempo, _ = librosa.beat.beat_track(y=y, sr=sr)
    tempo = float(np.atleast_1d(tempo)[0])

    harmonic, percussive = librosa.effects.hpss(y)
    h_rms = float(np.sqrt(np.mean(harmonic**2)))
    p_rms = float(np.sqrt(np.mean(percussive**2)))
    perc_ratio = p_rms / (h_rms + p_rms) if (h_rms + p_rms) > 0 else 0.0

    chroma = librosa.feature.chroma_cqt(y=y, sr=sr).mean(axis=1)
    key = NOTE_NAMES[int(np.argmax(chroma))]

    # 六段能量弧（0-9 归一化）；极短音频段可能为空 → 回退 0.0，避免 NaN→int 崩溃
    rms = librosa.feature.rms(y=y)[0]
    seg = np.array_split(rms, 6)
    seg_e = [float(np.mean(s)) if s.size else 0.0 for s in seg]
    mx = max(seg_e) or 1.0
    energy_arc = "".join(str(min(9, int(e / mx * 9.99))) for e in seg_e)
    epsilon = 1e-12
    peak = float(np.max(np.abs(y))) if y.size else 0.0
    peak_dbfs = 20.0 * np.log10(max(peak, epsilon))
    rms_total = float(np.sqrt(np.mean(y**2))) if y.size else 0.0
    rms_dbfs = 20.0 * np.log10(max(rms_total, epsilon))
    clipped_ratio = float(np.mean(np.abs(y) >= 0.999)) if y.size else 0.0
    silent_frame_ratio = float(np.mean(rms <= 10 ** (-60 / 20))) if rms.size else 1.0
    energy_dbfs = [round(20.0 * np.log10(max(value, epsilon)), 1) for value in seg_e]

    centroid = librosa.feature.spectral_centroid(y=y, sr=sr)[0]
    half = len(centroid) // 2
    trend = float(np.mean(centroid[half:]) - np.mean(centroid[:half]))
    brightness = "rising" if trend > 150 else ("falling" if trend < -150 else "flat")

    result = {
        "tool": "pi-audio/probe",
        "audio": args.audio,
        "duration_sec": round(duration, 1),
        "bpm": round(tempo),
        "bpm_note": "beat-tracking 存在 2x/0.5x 歧义；有配对版本时以一致者为准",
        "key_guess": key,
        "percussive_ratio": round(perc_ratio, 3),
        "energy_arc_6seg": energy_arc,
        "energy_dbfs_6seg": energy_dbfs,
        "peak_dbfs": round(float(peak_dbfs), 2),
        "rms_dbfs": round(float(rms_dbfs), 2),
        "clipped_sample_ratio": round(clipped_ratio, 8),
        "silent_frame_ratio": round(silent_frame_ratio, 5),
        "brightness_trend": brightness,
    }

    if args.notes:
        notes, inference_info = extract_notes(args.audio)
        pitches = [n["pitch"] for n in notes]
        octs: dict[int, int] = {}
        for p in pitches:
            octs[p // 12 - 1] = octs.get(p // 12 - 1, 0) + 1
        long_n = sum(1 for n in notes if n["end"] - n["start"] > 0.8)
        result["notes"] = {
            "total": len(notes),
            "per_minute": round(len(notes) / (duration / 60)) if duration else 0,
            "range": f"{note_name(min(pitches))}-{note_name(max(pitches))}" if pitches else None,
            "long_over_800ms": long_n,
            "octave_histogram": {f"O{o}": c for o, c in sorted(octs.items())},
        }
        result["inference"] = inference_info

    if args.panns:
        import contextlib

        # panns_inference 的 import/构造会向 stdout 打印（Checkpoint path/Using CPU），
        # 且首次下载走 os.system('wget')（Windows 无 wget 会静默失败）——
        # 先用 urllib 预置资产（checkpoint 落统一数据根），再整体改道 stderr
        # 保证本工具 stdout 纯 JSON。
        ckpt_path = _ensure_panns_assets()
        with contextlib.redirect_stdout(sys.stderr):
            from panns_inference import AudioTagging
            from panns_inference.config import labels

            y32, _ = librosa.load(args.audio, sr=32000, mono=True)
            at = AudioTagging(checkpoint_path=ckpt_path, device="cpu")
            clipwise, _ = at.inference(y32[None, :])
        probs = clipwise[0]
        order = np.argsort(probs)[::-1]

        def pick(pool, k):
            return [
                {"label": labels[i], "p": round(float(probs[i]), 3)}
                for i in order
                if labels[i] in pool
            ][:k]

        vocal_p = float(sum(probs[i] for i, l in enumerate(labels) if l in VOCALISH))
        result["panns"] = {
            "instruments": pick(INSTRUMENTISH, 6),
            "genre_hints": pick(GENREISH, 6),
            "genre_note": "AudioSet genre 概率普遍偏低且对 VOCALOID 音色有儿歌偏置，仅供相对排序；风格命名交给上层 LLM 结合本 JSON 判断",
            "vocal_prob_sum": round(vocal_p, 3),
            # 实测样本分布（12 对中V样本，2026-08）：有词 ≥0.35，无词 ≤0.05。
            # 判决边界有意放宽留余量：≥0.2 判 vocal，≤0.08 判 instrumental，其余 uncertain。
            "has_vocals_verdict": "vocal" if vocal_p >= 0.2 else ("instrumental" if vocal_p <= 0.08 else "uncertain"),
        }

    return result


def _finite_bound(value, lower: float, upper: float, default: float = 0.0) -> float:
    """Return a finite float constrained to the public feature range."""
    value = float(value)
    if not np.isfinite(value):
        return float(default)
    return float(np.clip(value, lower, upper))


def _vibrato_features(f0, voiced, sr: int, hop_length: int):
    """Estimate the 3–9 Hz component of detrended voiced F0 in cents."""
    voiced = np.asarray(voiced, dtype=bool)
    f0 = np.asarray(f0, dtype=float)
    valid = voiced & np.isfinite(f0) & (f0 > 0.0)
    if int(valid.sum()) < 8:
        return 0.0, 0.0

    usable = np.flatnonzero(valid)
    # Interpolate only across the voiced span; outside it there is no made-up F0.
    first, last = int(usable[0]), int(usable[-1])
    span = np.arange(first, last + 1, dtype=float)
    semitones = 12.0 * np.log2(f0[usable] / 440.0) + 69.0
    contour = np.interp(span, usable.astype(float), semitones)
    if contour.size < 8:
        return 0.0, 0.0
    x = span - span.mean()
    if contour.size >= 2:
        slope, intercept = np.polyfit(x, contour, 1)
        residual = contour - (slope * x + intercept)
    else:
        residual = contour - contour.mean()

    sample_rate = float(sr) / max(1, int(hop_length))
    frequencies = np.fft.rfftfreq(residual.size, d=1.0 / sample_rate)
    spectrum = np.fft.rfft(residual - residual.mean())
    band = (frequencies >= 3.0) & (frequencies <= 9.0)
    if not np.any(band):
        return 0.0, 0.0
    power = np.abs(spectrum[band]) ** 2
    if not np.any(np.isfinite(power)) or float(np.max(power)) <= 0.0:
        return 0.0, 0.0
    band_frequencies = frequencies[band]
    rate = float(band_frequencies[int(np.argmax(power))])
    # RMS semitone deviation converted to a peak-to-peak-like cents proxy.
    depth = float(np.std(residual) * np.sqrt(2.0) * 100.0)
    return _finite_bound(rate, 0.0, 9.0), _finite_bound(depth, 0.0, 1200.0)


def cmd_source_style(args) -> dict:
    """Extract bounded reference-singing features using local librosa/numpy only."""
    import librosa

    target_sr = 22050
    frame_length = 2048
    hop_length = 256
    y, sr = librosa.load(args.audio, sr=target_sr, mono=True)
    y = np.asarray(y, dtype=float)
    duration = _finite_bound(y.size / float(sr) if sr else 0.0, 0.0, 86400.0)
    if y.size == 0:
        return {
            "tool": "pi-audio/source-style",
            "audio": args.audio,
            "durationSec": duration,
            "medianPitchMidi": 0.0,
            "pitchRangeSemitones": 0.0,
            "vibratoRateHz": 0.0,
            "vibratoDepthCents": 0.0,
            "dynamicRangeDb": 0.0,
            "breathinessProxy": 0.0,
            "breathinessProxyNote": "有声区谱平坦度代理；不是直接的气声测量",
            "brightnessHz": 0.0,
            "voicedRatio": 0.0,
        }

    # Bound synchronous analysis so MCP clients do not time out on full songs.
    analysis_samples = SOURCE_STYLE_ANALYSIS_SECONDS * sr
    if y.size > analysis_samples:
        start = (y.size - analysis_samples) // 2
        analysis_source = y[start:start + analysis_samples]
    else:
        analysis_source = y
    # pyin needs a meaningful analysis window; padding does not change duration_sec.
    analysis_y = np.pad(analysis_source, (0, max(0, frame_length - analysis_source.size)))
    try:
        f0, voiced_flag, _voiced_prob = librosa.pyin(
            analysis_y,
            fmin=librosa.note_to_hz("C2"),
            fmax=librosa.note_to_hz("C7"),
            sr=sr,
            frame_length=frame_length,
            hop_length=hop_length,
            fill_na=np.nan,
        )
    except Exception:
        # pyin can reject a pathological very short/empty decoder result.
        f0 = np.empty(0, dtype=float)
        voiced_flag = np.empty(0, dtype=bool)

    f0 = np.asarray(f0, dtype=float)
    voiced_flag = np.asarray(voiced_flag, dtype=bool)
    valid_f0 = np.isfinite(f0) & (f0 > 0.0) & voiced_flag
    if valid_f0.any():
        midi = 69.0 + 12.0 * np.log2(f0[valid_f0] / 440.0)
        median_pitch = _finite_bound(np.median(midi), 0.0, 127.0)
        pitch_range = _finite_bound(np.percentile(midi, 95) - np.percentile(midi, 5), 0.0, 127.0)
    else:
        median_pitch = 0.0
        pitch_range = 0.0

    rms = np.asarray(librosa.feature.rms(
        y=analysis_y, frame_length=frame_length, hop_length=hop_length, center=True
    )[0], dtype=float)
    rms = np.maximum(rms, 1e-12)
    rms_db = 20.0 * np.log10(rms)
    dynamic_range = _finite_bound(np.percentile(rms_db, 95) - np.percentile(rms_db, 5), 0.0, 120.0)

    centroid = np.asarray(librosa.feature.spectral_centroid(
        y=analysis_y, sr=sr, n_fft=frame_length, hop_length=hop_length, center=True
    )[0], dtype=float)
    flatness = np.asarray(librosa.feature.spectral_flatness(
        y=analysis_y, n_fft=frame_length, hop_length=hop_length, center=True
    )[0], dtype=float)
    frame_count = min(len(valid_f0), len(centroid), len(flatness))
    if frame_count:
        valid_frames = valid_f0[:frame_count]
        voiced_ratio = _finite_bound(np.mean(valid_frames), 0.0, 1.0)
        if valid_frames.any():
            breathiness = _finite_bound(np.mean(flatness[:frame_count][valid_frames]), 0.0, 1.0)
            brightness = _finite_bound(np.mean(centroid[:frame_count][valid_frames]), 0.0, sr / 2.0)
        else:
            breathiness = 0.0
            brightness = 0.0
    else:
        voiced_ratio = breathiness = brightness = 0.0

    vibrato_rate, vibrato_depth = _vibrato_features(f0, valid_f0, sr, hop_length)
    return {
        "tool": "pi-audio/source-style",
        "audio": args.audio,
        "durationSec": round(duration, 6),
        "medianPitchMidi": round(median_pitch, 4),
        "pitchRangeSemitones": round(pitch_range, 4),
        "vibratoRateHz": round(vibrato_rate, 4),
        "vibratoDepthCents": round(vibrato_depth, 4),
        "dynamicRangeDb": round(dynamic_range, 4),
        "breathinessProxy": round(breathiness, 6),
        "breathinessProxyNote": "有声区谱平坦度代理；不是直接的气声测量",
        "brightnessHz": round(brightness, 4),
        "voicedRatio": round(voiced_ratio, 6),
    }


def diff_notes(vnotes, inotes, tol):
    """人声版音符中去除能在 INST 里按 (pitch, start±tol) 匹配到的（一对一消耗）。"""
    import bisect

    by_pitch: dict[int, list[float]] = {}
    for n in inotes:
        by_pitch.setdefault(n["pitch"], []).append(n["start"])
    for v in by_pitch.values():
        v.sort()
    residual, matched = [], 0
    for n in vnotes:
        starts = by_pitch.get(n["pitch"], [])
        i = bisect.bisect_left(starts, n["start"] - tol)
        if i < len(starts) and abs(starts[i] - n["start"]) <= tol:
            matched += 1
            starts.pop(i)
        else:
            residual.append(n)
    return residual, matched


def mono_collapse(notes):
    """扫描线单音化：任意时刻只留最高音；低音丢弃、前音截断；清除 <60ms 碎屑。

    注意：低于主线的和声声部会被丢弃——提取和声需按音高聚类分层，另行处理。
    """
    ns = sorted((dict(n) for n in notes), key=lambda n: (n["start"], -n["pitch"]))
    out = []
    for n in ns:
        if not out:
            out.append(n)
            continue
        last = out[-1]
        if n["start"] >= last["end"] - 0.02:
            last["end"] = min(last["end"], n["start"])
            out.append(n)
        elif n["pitch"] > last["pitch"]:
            last["end"] = n["start"]
            out.append(n)
    return [n for n in out if n["end"] - n["start"] >= 0.06]


def monophony_rate(ns):
    if len(ns) < 2:
        return 1.0
    ns = sorted(ns, key=lambda n: n["start"])
    ok = sum(1 for a, b in zip(ns, ns[1:]) if a["end"] <= b["start"])
    return ok / (len(ns) - 1)


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2FA1F
    )


def tokenize_lyrics(text: str):
    """确定性歌词 token 化：CJK 逐字，拉丁/数字连续词，其他字符分隔。"""
    import unicodedata

    tokens = []
    word = []

    def flush_word():
        if word:
            tokens.append("".join(word))
            word.clear()

    for char in text:
        if _is_cjk(char):
            flush_word()
            tokens.append(char)
            continue
        category = unicodedata.category(char)
        if category[0] in {"L", "N"} and (
            category[0] == "N" or "LATIN" in unicodedata.name(char, "")
        ):
            word.append(char)
            continue
        # 空白、标点以及非拉丁/数字符号都不生成 token，并结束当前词。
        flush_word()
    flush_word()
    return tokens


def read_lyrics_file(path: str):
    """读取受限的 UTF-8 普通文件，拒绝符号链接和过大输入。"""
    import pathlib
    import stat

    file_path = pathlib.Path(path)
    try:
        info = file_path.lstat()
    except FileNotFoundError as exc:
        raise ValueError(f"歌词文件不存在: {path}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise ValueError(f"歌词文件不得为符号链接: {path}")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"歌词路径必须是普通文件: {path}")
    if info.st_size > 256 * 1024:
        raise ValueError(f"歌词文件超过 256 KiB 上限: {path}")
    try:
        return file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"歌词文件不是有效 UTF-8: {path}") from exc


def map_lyrics_to_notes(lyrics_file: str, notes):
    """按音符顺序映射歌词；未覆盖音符使用 Synthesizer V 的连字符占位。"""
    tokens = tokenize_lyrics(read_lyrics_file(lyrics_file))
    if len(tokens) > len(notes):
        raise ValueError(
            f"歌词 token 数量 ({len(tokens)}) 多于可用 mono notes ({len(notes)})"
        )
    mapped = tokens + ["-"] * (len(notes) - len(tokens))
    return mapped, {
        "lyric_tokens": len(tokens),
        "lyric_notes": len(notes),
        "lyric_fill_hyphens": len(notes) - len(tokens),
    }


WHISPER_MODELS = {
    "small": {
        "faster_whisper_repo": "Systran/faster-whisper-small",
        "mlx_repo": "mlx-community/whisper-small-mlx",
    },
    "large-v3-turbo": {
        "faster_whisper_repo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
        "mlx_repo": "mlx-community/whisper-large-v3-turbo",
    },
    "large-v3": {
        "faster_whisper_repo": "Systran/faster-whisper-large-v3",
        "mlx_repo": "mlx-community/whisper-large-v3-mlx",
    },
}
WHISPER_MODEL_ALIASES = {"turbo": "large-v3-turbo"}


def resolve_whisper_model(requested: str | None = None):
    raw = (requested if requested is not None else os.environ.get("SYNTHV_TOOLBOX_WHISPER_MODEL", "")).strip().lower()
    if not raw:
        raw = "small"
    model_id = WHISPER_MODEL_ALIASES.get(raw, raw)
    if model_id not in WHISPER_MODELS:
        allowed = ", ".join(WHISPER_MODELS.keys())
        raise ValueError(f"不支持的 Whisper 模型 '{requested or raw}'；可选值：{allowed}。")
    return model_id, WHISPER_MODELS[model_id]


def _is_mlx_apple_silicon() -> bool:
    return sys.platform == "darwin" and __import__("platform").machine() == "arm64"


def _whisper_cache_dir() -> str | None:
    explicit = os.environ.get("HF_HUB_CACHE", "").strip()
    if explicit:
        return explicit
    if os.environ.get("SYNTHV_TOOLBOX_DATA_ROOT", "").strip():
        return str(data_root() / "models" / "huggingface" / "hub")
    return None


def cmd_download_whisper(args):
    import contextlib
    import pathlib

    model_id, spec = resolve_whisper_model(args.model)
    cache_dir = _whisper_cache_dir()
    if cache_dir:
        pathlib.Path(cache_dir).mkdir(parents=True, exist_ok=True)
    if _is_mlx_apple_silicon():
        try:
            from huggingface_hub import snapshot_download
        except ImportError as exc:
            raise RuntimeError("Apple Silicon 下载 Whisper 模型依赖 huggingface-hub 缺失。") from exc
        repo = spec["mlx_repo"]
        with contextlib.redirect_stdout(sys.stderr):
            snapshot_path = snapshot_download(repo_id=repo, cache_dir=cache_dir)
        backend = "mlx-whisper"
    else:
        try:
            from faster_whisper import download_model
        except ImportError as exc:
            raise RuntimeError("下载 Whisper 模型依赖 faster-whisper 缺失；请先准备本地音频运行环境。") from exc
        repo = spec["faster_whisper_repo"]
        with contextlib.redirect_stdout(sys.stderr):
            snapshot_path = download_model(repo, cache_dir=cache_dir)
        backend = "faster-whisper"
    resolved = pathlib.Path(snapshot_path).resolve()
    if not resolved.is_dir():
        raise RuntimeError(f"Whisper 模型目录无效：{resolved}")
    return {
        "tool": "pi-audio/download-whisper",
        "model": model_id,
        "backend": backend,
        "repo": repo,
        "snapshotPath": str(resolved),
    }


def transcribe_words(audio_path: str, whisper_model: str | None = None):
    """Return local Whisper word timing evidence and the backend actually used."""
    mode = os.environ.get("SYNTHV_TOOLBOX_INFERENCE_DEVICE", "auto").strip().lower() or "auto"
    if mode not in {"auto", "cpu"}:
        raise ValueError("SYNTHV_TOOLBOX_INFERENCE_DEVICE must be 'auto' or 'cpu'.")
    model_id, spec = resolve_whisper_model(whisper_model)
    cache_dir = _whisper_cache_dir()
    if mode == "auto" and _is_mlx_apple_silicon():
        try:
            import mlx_whisper
        except ImportError as exc:
            raise RuntimeError("Apple Silicon 自动歌词识别依赖 mlx-whisper 缺失。") from exc
        import contextlib

        explicit_mlx_repo = os.environ.get("SYNTHV_TOOLBOX_MLX_WHISPER_MODEL", "").strip()
        explicit_model = whisper_model is not None or bool(os.environ.get("SYNTHV_TOOLBOX_WHISPER_MODEL", "").strip())
        model_repo = spec["mlx_repo"] if explicit_model or not explicit_mlx_repo else explicit_mlx_repo
        with contextlib.redirect_stdout(sys.stderr):
            result = mlx_whisper.transcribe(
                audio_path, path_or_hf_repo=model_repo, word_timestamps=True,
                verbose=False, condition_on_previous_text=False,
            )
        words = []
        for segment in result.get("segments", []):
            for word in segment.get("words", []):
                text = str(word.get("word", "")).strip()
                start, end = word.get("start"), word.get("end")
                if text and start is not None and end is not None:
                    words.append({"text": text, "start": float(start), "end": float(end), "probability": word.get("probability")})
        if not words:
            raise RuntimeError("MLX Whisper 没有返回带时间戳的词；未写入猜测的歌词或音素。")
        return words, str(result.get("language", "unknown")), {
            "backend": "mlx-whisper", "model": model_id, "modelRepo": model_repo, "device": "mps",
            "languageProbability": result.get("language_probability"),
            "wordCount": len(words), "timingBasis": "whisper word timestamps",
        }, result.get("segments", [])

    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError("自动歌词识别依赖缺失；请更新 pi-audio 组件。") from exc
    if mode == "cpu":
        device, compute_type = "cpu", "int8"
    else:
        try:
            import ctranslate2
            cuda_devices = ctranslate2.get_cuda_device_count()
        except Exception as exc:
            raise RuntimeError("无法确认 Whisper 的 CUDA 执行后端；CPU 仅支持显式测试覆盖。") from exc
        if cuda_devices < 1:
            raise RuntimeError("当前平台没有受支持的 Whisper 硬件后端；CPU 仅支持显式测试覆盖。")
        device, compute_type = "cuda", "float16"
    repo = spec["faster_whisper_repo"]
    model = WhisperModel(repo, device=device, compute_type=compute_type, download_root=cache_dir)
    segments, info = model.transcribe(
        audio_path, beam_size=5, word_timestamps=True, vad_filter=False,
        condition_on_previous_text=False,
    )
    words = []
    segment_rows = []
    for segment in segments:
        segment_rows.append({"start": float(segment.start), "end": float(segment.end), "text": segment.text.strip()})
        for word in segment.words or []:
            text = word.word.strip()
            if text and word.start is not None and word.end is not None:
                words.append({"text": text, "start": float(word.start), "end": float(word.end), "probability": getattr(word, "probability", None)})
    if not words:
        raise RuntimeError("自动歌词识别没有返回带时间戳的词；未写入猜测的歌词或音素。")
    return words, str(info.language or "unknown"), {
        "backend": "faster-whisper", "model": model_id, "modelRepo": repo, "device": device,
        "languageProbability": getattr(info, "language_probability", None),
        "wordCount": len(words), "timingBasis": "whisper word timestamps",
    }, segment_rows


@lru_cache(maxsize=1)
def _cmudict():
    import cmudict
    return cmudict.dict()


def _english_phonemes(word: str):
    spelling = "".join(char for char in word.lower() if char.isalpha() or char == "'")
    pronunciations = _cmudict().get(spelling)
    if not pronunciations:
        return None
    return " ".join(pronunciations[0])


def _word_marker(word: str, language: str):
    if language.startswith("zh"):
        from pypinyin import Style, lazy_pinyin
        chars = [char for char in word if _is_cjk(char)]
        phones = lazy_pinyin(chars, style=Style.TONE3, neutral_tone_with_five=True)
        return [(char, "pinyin-tone3", phone) for char, phone in zip(chars, phones)]
    if language.startswith("en"):
        phonemes = _english_phonemes(word)
        return [(word, "arpabet", phonemes)] if phonemes else [(word, None, None)]
    return [(word, None, None)]


def map_transcription_to_notes(words, notes, language):
    """Assign each note to its greatest-overlap recognized word before lyric expansion."""
    groups = [[] for _ in words]
    for note_index, note in enumerate(notes):
        overlaps = [max(0.0, min(note["end"], word["end"]) - max(note["start"], word["start"])) for word in words]
        if max(overlaps, default=0.0) > 0.0:
            groups[overlaps.index(max(overlaps))].append(note_index)
    assigned = [None] * len(notes)
    unaligned_words = 0
    dictionary_missing_words = 0
    dictionary_phoneme_words = 0
    for word, slots in zip(words, groups):
        syllables = _word_marker(word["text"], language)
        if not slots or not syllables:
            unaligned_words += 1
            continue
        if len(syllables) > 1:
            for ordinal, index in enumerate(slots):
                lyric, phoneset, phoneme = syllables[min(ordinal, len(syllables) - 1)]
                assigned[index] = {"lyric": lyric if ordinal < len(syllables) else "-", "phoneset": None, "phoneme": None}
            dictionary_phoneme_words += 1
            continue
        lyric, phoneset, phoneme = syllables[0]
        if phoneset is None:
            dictionary_missing_words += 1
        assigned[slots[0]] = {"lyric": lyric, "phoneset": phoneset if len(slots) == 1 else None, "phoneme": phoneme if len(slots) == 1 else None}
        syllable_count = sum(phone[-1:].isdigit() for phone in phoneme.split()) if phoneme else 1
        for ordinal, index in enumerate(slots[1:], start=1):
            assigned[index] = {"lyric": "+" if ordinal < syllable_count else "-", "phoneset": None, "phoneme": None}
        if phoneme and len(slots) > 1:
            dictionary_phoneme_words += 1
    markers = [entry or {"lyric": None, "phoneset": None, "phoneme": None} for entry in assigned]
    return markers, {
        "recognized_words": len(words),
        "lyric_markers": sum(entry["lyric"] is not None for entry in markers),
        "phoneme_markers": sum(entry["phoneme"] is not None for entry in markers),
        "unmarked_notes": sum(entry["lyric"] is None for entry in markers),
        "unaligned_words": unaligned_words,
        "dictionary_missing_words": dictionary_missing_words,
        "dictionary_phoneme_words": dictionary_phoneme_words,
        "language": language,
    }


def write_midi(path, notes, markers):
    import mido
    midi = mido.MidiFile(ticks_per_beat=480)
    midi.charset = "utf-8"
    track = mido.MidiTrack()
    midi.tracks.append(track)
    track.append(mido.MetaMessage("track_name", name="vocal-mono", time=0))
    track.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    events = []
    for index, note in enumerate(notes):
        start, end = round(note["start"] * 960), max(round(note["end"] * 960), round(note["start"] * 960) + 1)
        marker = markers[index] if markers else None
        events.append((end, 0, mido.Message("note_off", note=note["pitch"], velocity=0)))
        events.append((start, 1, mido.Message("note_on", note=note["pitch"], velocity=max(1, min(127, int(note.get("velocity", 90)))))))
        if marker and marker["lyric"] is not None:
            events.append((start, 2, mido.MetaMessage("lyrics", text=marker["lyric"])))
        if marker and marker["phoneme"]:
            payload = ("SynthVPhoneme\0" + marker["phoneset"] + "\0" + marker["phoneme"]).encode("ascii")
            events.append((start, 3, mido.MetaMessage("sequencer_specific", data=payload)))
    previous = 0
    for tick, _order, event in sorted(events, key=lambda value: (value[0], value[1])):
        event.time, previous = tick - previous, tick
        track.append(event)
    track.append(mido.MetaMessage("end_of_track", time=0))
    with open(path, "xb") as output:
        midi.save(file=output)


def automatic_correct(notes):
    """Conservative melody cleanup used by the AI-mode advanced workflow.

    It corrects isolated octave slips only when the alternative is materially closer to
    the surrounding melody, joins near-contiguous repeated notes, and removes overlap
    fragments introduced by the correction. Every mutation is counted for review.
    """
    corrected = [dict(note) for note in sorted(notes, key=lambda note: note["start"])]
    octave_shifts = 0
    for index in range(1, len(corrected)):
        previous = corrected[index - 1]["pitch"]
        current = corrected[index]["pitch"]
        candidates = [current]
        if current - 12 >= 48:
            candidates.append(current - 12)
        if current + 12 <= 84:
            candidates.append(current + 12)
        best = min(candidates, key=lambda pitch: abs(pitch - previous))
        if best != current and abs(current - previous) - abs(best - previous) >= 7:
            corrected[index]["pitch"] = best
            octave_shifts += 1

    joined = []
    joined_notes = 0
    for note in corrected:
        if joined and note["pitch"] == joined[-1]["pitch"] and note["start"] - joined[-1]["end"] <= 0.10:
            joined[-1]["end"] = max(joined[-1]["end"], note["end"])
            joined[-1]["velocity"] = max(joined[-1].get("velocity", 90), note.get("velocity", 90))
            joined_notes += 1
        else:
            joined.append(note)

    cleaned = []
    overlap_trims = 0
    dropped_fragments = 0
    for index, note in enumerate(joined):
        if index + 1 < len(joined) and note["end"] > joined[index + 1]["start"]:
            note["end"] = max(note["start"], joined[index + 1]["start"])
            overlap_trims += 1
        if note["end"] - note["start"] < 0.06:
            dropped_fragments += 1
            continue
        cleaned.append(note)
    return cleaned, {
        "octave_shifts": octave_shifts,
        "joined_repeats": joined_notes,
        "overlap_trims": overlap_trims,
        "dropped_fragments": dropped_fragments,
    }


def advanced_pair_diff(vnotes, inotes, requested_tol):
    tolerances = sorted({round(max(0.02, min(0.25, requested_tol + delta)), 3)
                         for delta in (-0.04, -0.02, 0.0, 0.02, 0.04)})
    trials = []
    for tolerance in tolerances:
        residual, matched = diff_notes(vnotes, inotes, tolerance)
        in_range = [note for note in residual if 48 <= note["pitch"] <= 84]
        collapsed = mono_collapse(in_range)
        corrected, corrections = automatic_correct(collapsed)
        match_rate = matched / max(1, len(vnotes))
        coverage = min(1.0, len(corrected) / max(12.0, len(vnotes) * 0.35))
        separation = max(0.0, 1.0 - abs(match_rate - 0.55) / 0.55)
        correction_ratio = sum(corrections.values()) / max(1, len(collapsed))
        score = 0.48 * coverage + 0.32 * separation + 0.20 * max(0.0, 1.0 - correction_ratio)
        trials.append({
            "tolerance": tolerance,
            "score": score,
            "residual": residual,
            "matched": matched,
            "in_range": in_range,
            "mono": corrected,
            "corrections": corrections,
        })

    counts = [len(trial["mono"]) for trial in trials]
    stability = 1.0 - ((max(counts) - min(counts)) / max(1, max(counts)))
    for trial in trials:
        trial["score"] = 0.82 * trial["score"] + 0.18 * stability
    selected = max(trials, key=lambda trial: (trial["score"], -abs(trial["tolerance"] - requested_tol)))
    confidence = max(0.0, min(1.0, selected["score"]))
    level = "high" if confidence >= 0.78 else ("medium" if confidence >= 0.55 else "low")
    public_trials = [{
        "tolerance": trial["tolerance"],
        "mono_notes": len(trial["mono"]),
        "match_rate": round(trial["matched"] / max(1, len(vnotes)), 3),
        "score": round(trial["score"], 3),
    } for trial in trials]
    return selected, {
        "score": round(confidence, 3),
        "level": level,
        "tolerance_stability": round(stability, 3),
        "checks": {
            "has_output": bool(selected["mono"]),
            "within_sv_import_limit": len(selected["mono"]) <= 512,
            "correction_ratio": round(min(1.0, sum(selected["corrections"].values()) / max(1, len(selected["mono"]))), 3),
        },
    }, public_trials


def cmd_pair_diff(args) -> dict:
    vnotes, inference_info = extract_notes(args.vocal)
    inotes = extract_notes(args.inst)[0] if args.inst else []
    advanced = None
    if args.advanced and args.inst:
        selected, confidence, trials = advanced_pair_diff(vnotes, inotes, args.tol)
        residual = selected["residual"]
        matched = selected["matched"]
        in_range = selected["in_range"]
        mono = selected["mono"]
        selected_tolerance = selected["tolerance"]
        advanced = {
            "requested_tolerance": args.tol,
            "selected_tolerance": selected_tolerance,
            "automatic_corrections": selected["corrections"],
            "confidence": confidence,
            "parameter_trials": trials,
        }
    elif args.inst:
        residual, matched = diff_notes(vnotes, inotes, args.tol)
        in_range = [n for n in residual if 48 <= n["pitch"] <= 84]  # C3–C6
        mono = mono_collapse(in_range)
        selected_tolerance = args.tol
    else:
        residual, matched = vnotes, 0
        in_range = [n for n in vnotes if 48 <= n["pitch"] <= 84]
        mono = mono_collapse(in_range)
        selected_tolerance = None

    lyric_texts = None
    lyric_result = {
        "lyric_tokens": 0,
        "lyric_notes": 0,
        "lyric_fill_hyphens": 0,
    }
    if args.lyrics_file:
        lyric_texts, lyric_result = map_lyrics_to_notes(args.lyrics_file, mono)
        markers = [{"lyric": lyric, "phoneset": None, "phoneme": None} for lyric in lyric_texts]
    elif args.transcribe:
        words, language, _transcription, _segments = transcribe_words(args.vocal, getattr(args, "whisper_model", None))
        markers, lyric_result = map_transcription_to_notes(words, mono, language)
        lyric_texts = [marker["lyric"] for marker in markers]
    else:
        markers = None

    result = {
        "tool": "pi-audio/pair-diff",
        "vocal": args.vocal,
        "inst": args.inst,
        "vocal_notes": len(vnotes),
        "inst_notes": len(inotes),
        "matched_to_inst": matched,
        "match_rate": round(matched / max(1, len(vnotes)), 2),
        "selected_tolerance": selected_tolerance,
        "residual": len(residual),
        "residual_in_C3_C6": len(in_range),
        "mono_notes": len(mono),
        "mono_rate": round(monophony_rate(mono), 2),
        "sv_importable_whole": len(mono) <= 512,  # import_monophonic_score 上限
        "note": "歌词来自词级时间戳识别；词典音素不是声学对齐。未提供伴奏时直接提取演唱旋律。",
    }
    result.update(lyric_result)
    result["inference"] = inference_info
    if args.lyrics_file:
        result["lyrics_file"] = args.lyrics_file
    if advanced is not None:
        result["advanced"] = advanced
    if mono:
        ps = [n["pitch"] for n in mono]
        result["mono_range"] = f"{note_name(min(ps))}-{note_name(max(ps))}"

    if args.midi:
        out_path = safe_output_path(args.midi, subdir="output", suffix=".mid", allow_external=args.output_external)
        write_midi(out_path, mono, markers)
        result["midi_out"] = str(out_path)

    return result


def collapse_with_evidence(notes):
    ordered = sorted((dict(note) for note in notes), key=lambda note: (note["start"], -note["pitch"]))
    mono = []
    truncated = 0
    discarded_overlap = 0
    for note in ordered:
        if not mono:
            mono.append(note)
            continue
        previous = mono[-1]
        if note["start"] >= previous["end"] - 0.02:
            new_end = min(previous["end"], note["start"])
            if new_end < previous["end"]:
                truncated += 1
            previous["end"] = new_end
            mono.append(note)
        elif note["pitch"] > previous["pitch"]:
            previous["end"] = note["start"]
            truncated += 1
            mono.append(note)
        else:
            discarded_overlap += 1
    before_fragment_filter = len(mono)
    mono = [note for note in mono if note["end"] - note["start"] >= 0.06]
    return mono, {
        "rawCandidateCount": len(notes),
        "monophonicCandidateCount": before_fragment_filter,
        "processedNoteCount": len(mono),
        "overlapTrims": truncated,
        "discardedOverlaps": discarded_overlap,
        "droppedShortFragments": before_fragment_filter - len(mono),
        "mergedNotes": 0,
        "pitchRangeFiltering": 0,
        "confidenceHint": "Basic Pitch candidate confidences are not exposed by this API; no confidence threshold or pitch-range filter was applied.",
    }


def _note_seconds(note, marker=None):
    value = {
        "startSeconds": round(float(note["start"]), 6),
        "endSeconds": round(float(note["end"]), 6),
        "pitch": int(note["pitch"]),
        "velocity": int(note.get("velocity", 90)),
    }
    if marker is not None:
        value["lyric"] = marker.get("lyric") or ""
    if marker and marker.get("phoneme"):
        value["phoneme"] = marker["phoneme"]
        value["phoneset"] = marker["phoneset"]
        value["phonemeSource"] = "pronunciation dictionary; not acoustic alignment"
    return value


def _word_note_evidence(words, notes):
    evidence = []
    for word in words:
        overlaps = []
        for index, note in enumerate(notes):
            duration = max(0.0, min(note["end"], word["end"]) - max(note["start"], word["start"]))
            if duration > 0:
                overlaps.append({"noteIndex": index, "overlapSeconds": round(duration, 6)})
        evidence.append({**word, "overlappingNotes": overlaps})
    return evidence


def cmd_transcribe_extract(args):
    import hashlib
    import pathlib
    import shutil
    import uuid

    source = pathlib.Path(args.audio).expanduser()
    if not source.is_absolute() or source.is_symlink() or not source.is_file():
        raise ValueError("音频输入必须是存在的绝对路径普通文件，且不得是符号链接。")
    if not os.environ.get("SYNTHV_TOOLBOX_DATA_ROOT"):
        raise RuntimeError("transcribe-extract requires SYNTHV_TOOLBOX_DATA_ROOT.")
    root = data_root()
    out_root = root / "output" / "cover-audio"
    out_root.mkdir(parents=True, exist_ok=True)
    run_id = str(uuid.UUID(args.run_id)) if args.run_id else str(uuid.uuid4())
    staging = out_root / f".{run_id}.tmp"
    final = out_root / run_id
    staging.mkdir(mode=0o700)
    try:
        raw_notes, inference = extract_notes(str(source))
        mono, transformations = collapse_with_evidence(raw_notes)
        if args.lyrics_file:
            transcript = read_lyrics_file(args.lyrics_file)
            provided_markers, _ = map_lyrics_to_notes(args.lyrics_file, mono)
            markers = [{"lyric": lyric, "phoneset": None, "phoneme": None} for lyric in provided_markers]
            words, language, segments = [], "provided", []
            asr = {"backend": "manual-input", "model": None, "device": None, "wordCount": 0, "timingBasis": None}
            alignment = {"recognized_words": 0, "lyric_markers": sum(marker["lyric"] is not None for marker in markers),
                         "phoneme_markers": 0, "unmarked_notes": sum(marker["lyric"] is None for marker in markers),
                         "unaligned_words": 0, "dictionary_missing_words": 0, "dictionary_phoneme_words": 0,
                         "language": language, "source": "manual sequence mapping; no acoustic timing evidence"}
            lyric_source = "provided"
        else:
            words, language, asr, segments = transcribe_words(str(source), getattr(args, "whisper_model", None))
            markers, alignment = map_transcription_to_notes(words, mono, language)
            transcript = " ".join(str(segment.get("text", "")).strip() for segment in segments).strip()
            lyric_source = "automatic-transcription"
        notes = [_note_seconds(note, marker) for note, marker in zip(mono, markers)]
        raw = [_note_seconds(note) for note in raw_notes]
        midi_path = staging / "melody.mid"
        write_midi(midi_path, mono, markers)
        lyrics_path = staging / "lyrics.txt"
        lyrics_path.write_text(transcript, encoding="utf-8")
        segments_path = staging / "segments.json"
        segments_path.write_text(json.dumps({
            "language": language, "backend": asr, "segments": segments,
            "words": _word_note_evidence(words, mono),
            "alignment": alignment,
            "alignmentDescription": "Whisper word timestamps are acoustic timing evidence; dictionary-derived phonemes are lexical hints only. Manually supplied lyrics are sequence-mapped without acoustic timing.",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        notes_path = staging / "notes.json"
        notes_path.write_text(json.dumps({
            "timingBasis": "seconds", "noteCount": len(notes), "notes": notes,
            "transformations": transformations,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        raw_notes_path = staging / "raw-notes.json"
        raw_notes_path.write_text(json.dumps({
            "timingBasis": "seconds", "noteCount": len(raw), "notes": raw,
            "description": "All Basic Pitch candidates are preserved before monophonic selection; no user-range filter was applied.",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        probe = cmd_probe(argparse.Namespace(audio=str(source), panns=False, notes=False))
        try:
            import soundfile as sf
            audio_info = sf.info(str(source))
            duration_seconds = float(audio_info.duration)
            sample_rate = int(audio_info.samplerate)
        except (RuntimeError, OSError):
            duration_seconds = float(probe.get("duration_sec", 0.0))
            sample_rate = None
        word_probabilities = [float(word["probability"]) for word in words if isinstance(word.get("probability"), (int, float))]
        analysis = {
            "tool": "pi-audio/transcribe-extract", "sourcePath": str(source),
            "durationSeconds": duration_seconds, "sampleRate": sample_rate,
            "audioAnalysis": probe, "noteCount": len(notes), "rawNoteCount": len(raw),
            "monoRate": round(monophony_rate(mono), 4), "pitchRange": [min((n["pitch"] for n in mono), default=None), max((n["pitch"] for n in mono), default=None)],
            "transformations": transformations, "inference": inference,
            "transcription": {
                **asr, "language": language, "source": lyric_source,
                "lowConfidenceWordCount": sum(probability < 0.4 for probability in word_probabilities),
                "meanWordProbability": round(sum(word_probabilities) / len(word_probabilities), 4) if word_probabilities else None,
            },
            "alignment": alignment,
            "qualityWarnings": [
                "Whisper word timestamps do not guarantee syllable- or phoneme-level alignment.",
                "Basic Pitch candidate confidence scores are unavailable; review raw candidates and recorded cleanup counts.",
            ],
        }
        analysis_path = staging / "analysis.json"
        analysis_path.write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
        for item in staging.iterdir():
            if not item.is_file() or item.stat().st_size == 0:
                raise RuntimeError(f"生成结果无效: {item.name}")
        shutil.move(str(staging), str(final))
        def output_path(name):
            return str(final / name)
        digest = hashlib.sha256((final / "notes.json").read_bytes()).hexdigest()
        return {
            "tool": "pi-audio/transcribe-extract", "runId": run_id,
            "midiPath": output_path("melody.mid"), "lyricsPath": output_path("lyrics.txt"),
            "segmentsPath": output_path("segments.json"), "analysisPath": output_path("analysis.json"),
            "notesPath": output_path("notes.json"), "notesSha256": digest,
            "rawNotesPath": output_path("raw-notes.json"),
            "noteCount": len(notes), "rawNoteCount": len(raw), "timingBasis": "seconds",
            "durationSeconds": analysis["durationSeconds"], "language": language,
            "transcription": analysis["transcription"], "transformations": transformations,
            "inference": inference,
        }
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(final, ignore_errors=True)
        raise


def main():
    ap = argparse.ArgumentParser(prog="pi-audio", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("probe", help="特征指纹 + 可选 PANNs 判别")
    p.add_argument("audio")
    p.add_argument("--panns", action="store_true", help="加 PANNs 乐器/genre/有词判别（需 torch）")
    p.add_argument("--notes", action="store_true", help="加 basic-pitch 音符统计（慢 ~20s）")
    p.set_defaults(fn=cmd_probe)

    d = sub.add_parser("pair-diff", help="有词/无词配对差分 → 单音人声轨")
    d.add_argument("vocal")
    d.add_argument("inst", nargs="?", help="可选伴奏；省略时直接提取演唱旋律")
    d.add_argument("--midi", help="导出单音化 MIDI 路径")
    d.add_argument("--tol", type=float, default=0.08, help="起始时间匹配容差秒 (默认 0.08)")
    d.add_argument("--advanced", action="store_true", help="多容差寻优、保守自动纠正与置信度检查")
    d.add_argument(
        "--lyrics-file",
        help="UTF-8 歌词文本（普通文件、非符号链接，最大 256 KiB）",
    )
    d.add_argument("--output-external", action="store_true", help="允许调用方验证过的外部输出路径")
    d.add_argument("--transcribe", action="store_true", help="自动识别歌词并写入词典音素标记")
    d.add_argument("--whisper-model", choices=["small", "large-v3-turbo", "turbo", "large-v3"], help="可选 Whisper 识别模型（默认读取环境变量或 small）")
    d.set_defaults(fn=cmd_pair_diff)

    s = sub.add_parser("source-style", help="离线提取参考演唱特征")
    s.add_argument("audio", help="现有本地音频路径")
    s.set_defaults(fn=cmd_source_style)

    c = sub.add_parser("transcribe-extract", help="本地词级转录 + 全音域旋律 MIDI 与音符 JSON")
    c.add_argument("audio")
    c.add_argument("--lyrics-file", help="可选 UTF-8 歌词文本；自动识别仍会生成分词时间证据")
    c.add_argument("--run-id", help="调用方提供的 UUID 输出目录标识")
    c.add_argument("--whisper-model", choices=["small", "large-v3-turbo", "turbo", "large-v3"], help="可选 Whisper 识别模型（默认读取环境变量或 small）")
    c.set_defaults(fn=cmd_transcribe_extract)

    w = sub.add_parser("download-whisper", help="下载指定可选 Whisper 模型到本地 HuggingFace 缓存")
    w.add_argument("--model", required=True, choices=["small", "large-v3-turbo", "turbo", "large-v3"], help="要下载的 Whisper 模型标识")
    w.set_defaults(fn=cmd_download_whisper)

    args = ap.parse_args()
    try:
        print(json.dumps(args.fn(args), ensure_ascii=False, indent=1))
    except Exception as e:  # 出错也保证输出合法 JSON，方便 agent 消费
        print(json.dumps({"tool": "pi-audio", "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
