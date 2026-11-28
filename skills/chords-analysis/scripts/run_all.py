#!/usr/bin/env python3
"""一键跑完整分析管线(每一步独立降级,最后汇总哪些层成功/降级)。

用法:
  python run_all.py <audio文件或目录> [--outdir out] [--skip stems,transcribe,quality]

步骤顺序:
  01_extract      和弦 ensemble(BTC-170 + madmom / madmom 双引擎)
  01c_voices      对齐分轨 + 旋律和低音
  01b_structure   复用分轨分析段落、节拍、拍号和速度
  01d_quality     质量推断(模板;BTC 成功时自动跳过,避免覆盖大词汇结果)
  01e_transcribe  扒谱(Basic Pitch,per-stem)
  02_format       融合为 chords-v1
  03_summarize    摘要
  04_map          和声地图
  06_local_keys   段级 key 覆盖率缺口 + 离调
  07_sections     乐段材料(旋律轮廓)+ 标签对照
  08_score        功能谱/总谱 MusicXML + 带速度表的 MIDI
  09_review       人工核对页(HTML)
  11_player       跟随播放的谱面(HTML + 音频预览)
  10_bundle       汇总入口页(out/index.html)
"""
import argparse, json, os, subprocess, sys
from pathlib import Path

from score_analysis import PRINTED_SCORE_EXTENSIONS, SCORE_EXTENSIONS
from transcription_score import TRANSCRIPTION_SUFFIX

SCRIPTS = Path(__file__).resolve().parent
AUDIO_EXT = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aiff", ".aif", ".wma"}


def find_audio(path: Path):
    if path.is_file():
        return [path]
    return sorted(p for p in path.rglob("*") if p.suffix.lower() in AUDIO_EXT)


def py() -> str:
    return sys.executable


def use_deploy_cache():
    root = SCRIPTS.parents[2]
    if Path(sys.prefix).resolve() == root / ".venv39":
        cache = root / ".cache"
        os.environ.setdefault("CHORDS_MODEL_DIR", str(cache / "models"))
        os.environ.setdefault("TORCH_HOME", str(cache / "torch"))
        os.environ.setdefault("HF_HOME", str(cache / "huggingface"))
        os.environ.setdefault("MPLCONFIGDIR", str(cache / "matplotlib"))


def preflight():
    """环境预检:解释器可用性 + 关键依赖。损坏的环境要立刻暴露,而不是跑到一半崩。"""
    print(f"python: {sys.version.split()[0]}  ({sys.executable})")
    ok = True
    if not Path(sys.executable).exists():
        print("[FATAL] interpreter missing — conda env was removed/damaged. "
              "Re-run scripts/setup_env.py", file=sys.stderr)
        ok = False
    checks = [("madmom", "chords"), ("librosa", "audio io"),
              ("allin1_infer", "structure"), ("transformers", "BTC-170"),
              ("basic_pitch", "transcription"), ("mir_eval", "evaluation"),
              ("music21", "score export / MusicXML")]
    for mod, purpose in checks:
        try:
            __import__(mod)
            print(f"  ok   {mod:14s} ({purpose})")
        except Exception:
            print(f"  MISS {mod:14s} ({purpose}) -> that layer will degrade")
    if not ok:
        sys.exit(2)
    print()


def run(label, args):
    print(f"\n=== {label} ===", flush=True)
    r = subprocess.run([py(), "-W", "ignore", *args], text=True)
    ok = r.returncode == 0
    print(f"[{'OK' if ok else 'DEGRADED'}] {label}", flush=True)
    return ok


def export_transcription(path, args):
    command = [str(SCRIPTS / "transcription_score.py"), str(path), "--outdir", args.outdir]
    if args.transcription_mscz:
        command.append("--mscz")
    return run("transcription score", command)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--skip", default="",
                    help="逗号分隔,可含 stems/transcribe/transcription-score/quality/map/keys/materials/score/review/player/bundle")
    ap.add_argument("--extended-harmony", action="store_true",
                    help="即使 BTC 生效也跑 01d 的扩展语汇(9/11/13/变化音)")
    ap.add_argument("--transcription-profile", choices=["standard", "detailed"], default="standard",
                    help="detailed 增加六源分离的吉他和钢琴候选")
    ap.add_argument("--transcription-mscz", action="store_true",
                    help="用已安装的 MuseScore 额外导出分轨扒谱工程 .transcribed.mscz")
    ap.add_argument("--prepare-band", action="store_true",
                    help="分析音频后生成五件乐队编配所需的候选证据，并运行详细分轨")
    ap.add_argument("--score-audio", type=Path, help="用于小节对齐的谱面对应录音")
    ap.add_argument("--omr-bin", type=Path, help="识别 PDF 或图片谱面的 Audiveris 可执行文件")
    args = ap.parse_args()
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}

    use_deploy_cache()
    source = Path(args.input)
    if source.is_file() and source.name.endswith(TRANSCRIPTION_SUFFIX):
        sys.exit(0 if export_transcription(source, args) else 2)
    if source.is_file() and source.suffix.lower() in SCORE_EXTENSIONS | PRINTED_SCORE_EXTENSIONS:
        options = [str(SCRIPTS / "score_workbench.py"), str(source), "--outdir", args.outdir]
        if args.score_audio:
            options += ["--audio", str(args.score_audio)]
        if args.omr_bin:
            options += ["--omr-bin", str(args.omr_bin)]
        ok = run("score analysis", options)
        sys.exit(0 if ok else 2)
    if args.score_audio or args.omr_bin:
        ap.error("--score-audio and --omr-bin require a score as input")

    files = find_audio(source)
    if not files:
        print("no audio found", file=sys.stderr)
        sys.exit(1)

    summary = []
    for audio in files:
        stem = audio.stem
        print(f"\n########## {audio.name} ##########")
        layers = {}

        layers["chords"] = run("01_extract (chords)", [
            str(SCRIPTS / "01_extract.py"), str(audio), "--outdir", args.outdir])
        if "stems" not in skip:
            layers["voices"] = run("01c_voices (melody+bass)", [
                str(SCRIPTS / "01c_voices.py"), str(audio), "--outdir", args.outdir])
        layers["structure"] = run("01b_structure", [
            str(SCRIPTS / "01b_structure.py"), str(audio), "--outdir", args.outdir])

        # BTC 大词汇已生效时,模板质量推断会被 02_format 优先覆盖,跳过更省时
        raw = Path(args.outdir) / f"{stem}.raw.json"
        engine = ""
        if raw.exists():
            engine = json.loads(raw.read_text(encoding="utf-8"))["song"].get("engine", "")
        if "quality" not in skip and ("btc" not in engine or args.extended_harmony):
            q_cmd = [str(SCRIPTS / "01d_quality.py"), str(audio), str(raw),
                     "--outdir", args.outdir]
            if args.extended_harmony:
                q_cmd += ["--vocabulary", "extended"]
            layers["quality"] = run("01d_quality" + (" (extended)" if args.extended_harmony else ""),
                                    q_cmd)

        if "transcribe" not in skip:
            transcription = Path(args.outdir) / f"{stem}{TRANSCRIPTION_SUFFIX}"
            previous = transcription.stat().st_mtime_ns if transcription.is_file() else None
            layers["transcription"] = run("01e_transcribe (basic-pitch)", [
                str(SCRIPTS / "01e_transcribe.py"), str(audio), "--outdir", args.outdir,
                "--profile", "detailed" if args.prepare_band else args.transcription_profile])
            # A partial run can still write usable notes from successful stems.
            if ("transcription-score" not in skip and transcription.is_file()
                    and transcription.stat().st_mtime_ns != previous):
                layers["transcription_score"] = export_transcription(transcription, args)

        fmt_cmd = [str(SCRIPTS / "02_format.py"), str(raw), "--outdir", args.outdir]
        if args.extended_harmony:
            qpath = Path(args.outdir) / f"{stem}.quality.json"
            if qpath.exists():
                fmt_cmd += ["--quality", str(qpath)]
        layers["format"] = run("02_format", fmt_cmd)
        if args.prepare_band and layers["format"]:
            chords = Path(args.outdir) / f"{stem}.chords.json"
            layers["band_evidence"] = run("band score evidence", [
                str(SCRIPTS / "band_score.py"), "prepare", str(chords),
                "--output", str(chords.with_name(f"{stem}.band-evidence.json"))])
        layers["summary"] = run("03_summarize", [
            str(SCRIPTS / "03_summarize.py"),
            str(Path(args.outdir) / f"{stem}.chords.json")])
        if "map" not in skip:
            layers["map"] = run("04_map", [
                str(SCRIPTS / "04_map.py"),
                str(Path(args.outdir) / f"{stem}.chords.json"),
                "--outdir", args.outdir])
        if "keys" not in skip:
            layers["local_keys"] = run("06_local_keys", [
                str(SCRIPTS / "06_local_keys.py"),
                str(Path(args.outdir) / f"{stem}.chords.json"),
                "--outdir", args.outdir])
        if "materials" not in skip:
            layers["materials"] = run("07_sections", [
                str(SCRIPTS / "07_sections.py"),
                str(Path(args.outdir) / f"{stem}.chords.json"),
                "--outdir", args.outdir])
        if "score" not in skip:
            layers["score"] = run("08_score (MusicXML)", [
                str(SCRIPTS / "08_score.py"),
                str(Path(args.outdir) / f"{stem}.chords.json"),
                "--outdir", args.outdir])
            if layers["score"]:
                score = Path(args.outdir) / f"{stem}.score.musicxml"
                layers["score_analysis"] = run("score analysis", [
                    str(SCRIPTS / "score_workbench.py"), str(score), "--outdir", args.outdir])
        if "review" not in skip:
            layers["review"] = run("09_review (HTML)", [
                str(SCRIPTS / "09_review.py"),
                str(Path(args.outdir) / f"{stem}.chords.json"),
                "--outdir", args.outdir])
        if "player" not in skip:
            layers["player"] = run("11_player (audio-following score)", [
                str(SCRIPTS / "11_player.py"),
                str(Path(args.outdir) / f"{stem}.chords.json"),
                "--outdir", args.outdir, "--audio", str(audio)])

        summary.append((audio.name, engine, layers))

    if "bundle" not in skip:
        run("10_bundle (index)", [str(SCRIPTS / "10_bundle.py"),
                                  "--outdir", args.outdir])

    print("\n================ PIPELINE SUMMARY ================")
    for name, engine, layers in summary:
        bad = [k for k, v in layers.items() if not v]
        print(f"{name}\n  engine: {engine or '?'}")
        layer_txt = ", ".join("{}={}".format(k, "OK" if v else "SKIP")
                              for k, v in layers.items())
        print("  layers: " + layer_txt)
        if bad:
            print(f"  DEGRADED: {', '.join(bad)} (下游已按降级链继续)")


if __name__ == "__main__":
    main()
