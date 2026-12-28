#!/usr/bin/env python3
"""一键跑完整分析管线(每一步独立降级,最后汇总哪些层成功/降级)。

用法:
  python run_all.py <audio文件或目录> [--outdir out] [--skip stems,transcribe,quality]

步骤顺序:
  instrumentation 配器候选与分轨路由
  01_extract      和弦 ensemble(BTC-170 + madmom / madmom 双引擎)
  01c_voices      可选的模型分轨与旋律、低音候选
  01b_structure   复用分轨分析段落、节拍、拍号和速度
  01d_quality     质量推断(模板;BTC 成功时自动跳过,避免覆盖大词汇结果)
  01e_transcribe  Basic Pitch 转写原音或指定的分轨候选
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

from i18n import add_language_argument, translator
from instrumentation import analyze as analyze_instrumentation, check_stems, select_profile, write_report
from performance_midi import PERFORMANCE_SUFFIX
from rhythm_snap import RHYTHM_STRUCT_SUFFIX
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


def score_export_options(args, skip):
    options = ["--no-pdf"] if "pdf" in skip else []
    if args.musescore_bin:
        options += ["--musescore-bin", args.musescore_bin]
    return options


def export_transcription(path, args, skip, audio=None, routing=None):
    command = [str(SCRIPTS / "transcription_score.py"), str(path), "--outdir", args.outdir,
               "--lang", args.lang]
    if audio:
        command.extend(["--audio", str(audio)])
    if args.transcription_mscz:
        command.append("--mscz")
    if args.balance_stems:
        command.append("--balance-stems")
    if routing and routing["piano_solo"]:
        command.append("--piano-layout")
    if "rhythm-snap" in skip or (routing and routing["requested_profile"] == "auto"
                                 and not routing["piano_solo"]):
        command.append("--no-rhythm-snap")
    return run("transcription score", command + score_export_options(args, skip))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--skip", default="",
                    help="逗号分隔,可含 stems/transcribe/rhythm-snap/transcription-score/quality/map/keys/materials/score/pdf/review/player/bundle")
    ap.add_argument("--extended-harmony", action="store_true",
                    help="即使 BTC 生效也跑 01d 的扩展语汇(9/11/13/变化音)")
    ap.add_argument("--harmony-review", action="store_true",
                    help="用原录音复核整曲和弦并生成独立的试听稿")
    ap.add_argument("--bachi-checkout", type=Path, help="BACHI 源码目录")
    ap.add_argument("--bachi-checkpoint", type=Path, help="BACHI 权重目录")
    ap.add_argument("--bachi-python", help="BACHI 环境 Python 的路径")
    ap.add_argument("--transcription-profile", choices=["auto", "mix", "standard", "detailed"], default="auto",
                    help="auto 按配器选择 (默认)；mix 转写原音；standard 四源；detailed 六源")
    ap.add_argument("--transcription-mscz", action="store_true",
                    help="用已安装的 MuseScore 额外导出转写草稿工程 .transcribed.mscz")
    ap.add_argument("--musescore-bin", help="用于 PDF 和 MSCZ 导出的 MuseScore Studio 可执行文件")
    ap.add_argument("--adtof-bin", help="用于分轨鼓组 MIDI 的 ADTOF 可执行文件，也可用 ADTOF_BIN")
    ap.add_argument("--reduce-accompaniment-bleed", action="store_true",
                    help="对齐分轨里同时有钢琴和吉他时减弱相互串音")
    ap.add_argument("--balance-stems", action="store_true", help="按对齐分轨的响度设置 MIDI 音量")
    ap.add_argument("--meter-map", type=Path, help="单个音频的 JSON 手动拍号表")
    ap.add_argument("--prepare-band", action="store_true",
                    help="分析音频后生成五件乐队编配所需的候选证据，并运行详细分轨")
    ap.add_argument("--score-audio", type=Path, help="用于既有谱面或转写的对应录音")
    ap.add_argument("--omr-bin", type=Path, help="识别 PDF 或图片谱面的 Audiveris 可执行文件")
    add_language_argument(ap)
    args = ap.parse_args()
    if bool(args.bachi_checkout) != bool(args.bachi_checkpoint) or (args.bachi_python and not args.bachi_checkout):
        ap.error("Supply --bachi-checkout and --bachi-checkpoint together")
    language_options = ["--lang", args.lang]
    tr = translator(args.lang)
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    requested_profile = "detailed" if args.prepare_band else args.transcription_profile

    use_deploy_cache()
    source = Path(args.input)
    if args.meter_map and (not source.is_file() or source.suffix.lower() not in AUDIO_EXT):
        ap.error("--meter-map requires a single audio file")
    if args.meter_map and not args.meter_map.is_file():
        ap.error(f"meter map not found: {args.meter_map}")
    if source.is_file() and source.name.endswith(TRANSCRIPTION_SUFFIX):
        sys.exit(0 if export_transcription(source, args, skip, args.score_audio) else 2)
    if source.is_file() and source.suffix.lower() in SCORE_EXTENSIONS | PRINTED_SCORE_EXTENSIONS:
        options = [str(SCRIPTS / "score_workbench.py"), str(source), "--outdir", args.outdir,
                   *language_options]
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

        print("\n=== instrumentation (before separation) ===", flush=True)
        instrumentation = analyze_instrumentation(audio)
        routing = select_profile(instrumentation, requested_profile, skip_stems="stems" in skip)
        instrumentation["routing"] = routing
        report = write_report(audio, Path(args.outdir), instrumentation)
        profile = routing["profile"]
        layers["instrumentation"] = instrumentation["status"] == "analyzed"
        print(f"[{audio.name}] {instrumentation['ensemble']} → {profile} ({report})", flush=True)
        if instrumentation.get("reason"):
            print(f"[DEGRADED] instrumentation: {instrumentation['reason']}", file=sys.stderr)

        layers["chords"] = run("01_extract (chords)", [
            str(SCRIPTS / "01_extract.py"), str(audio), "--outdir", args.outdir])
        if profile != "mix" and "stems" not in skip:
            layers["voices"] = run("01c_voices (stem candidates)", [
                str(SCRIPTS / "01c_voices.py"), str(audio), "--outdir", args.outdir])
        voice_opts = [] if layers.get("voices") else ["--no-voices"]
        structure_args = [str(SCRIPTS / "01b_structure.py"), str(audio), "--outdir", args.outdir]
        if args.meter_map:
            structure_args += ["--meter-map", str(args.meter_map)]
        layers["structure"] = run("01b_structure", structure_args)
        if args.meter_map and not layers["structure"]:
            sys.exit(2)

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

        updated_transcription = None
        if "transcribe" not in skip:
            transcription = Path(args.outdir) / f"{stem}{TRANSCRIPTION_SUFFIX}"
            previous = transcription.stat().st_mtime_ns if transcription.is_file() else None
            drum_options = ["--adtof-bin", args.adtof_bin] if args.adtof_bin else []
            accompaniment_options = ["--reduce-accompaniment-bleed"] if args.reduce_accompaniment_bleed else []
            layers["transcription"] = run("01e_transcribe (basic-pitch)", [
                str(SCRIPTS / "01e_transcribe.py"), str(audio), "--outdir", args.outdir,
                "--profile", profile, *drum_options, *accompaniment_options])
            # A partial run can still write usable notes from successful stems.
            if transcription.is_file() and transcription.stat().st_mtime_ns != previous:
                updated_transcription = transcription

        stem_evidence = check_stems(audio, Path(args.outdir), instrumentation)
        if stem_evidence:
            instrumentation["stem_evidence"] = stem_evidence
            write_report(audio, Path(args.outdir), instrumentation)
        fmt_cmd = [str(SCRIPTS / "02_format.py"), str(raw), "--outdir", args.outdir,
                   "--instrumentation", str(report), *voice_opts]
        if updated_transcription:
            fmt_cmd += ["--transcription", str(updated_transcription)]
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
        chords_path = Path(args.outdir) / f"{stem}.chords.json"
        if args.bachi_checkout and layers["format"]:
            python_override = ["--python", args.bachi_python] if args.bachi_python else []
            layers["bachi"] = run("BACHI (transcribed notes)", [
                str(SCRIPTS / "bachi_evidence.py"), str(chords_path),
                "--checkout", str(args.bachi_checkout), "--checkpoint", str(args.bachi_checkpoint),
                *python_override])
        layers["summary"] = run("03_summarize", [str(SCRIPTS / "03_summarize.py"), str(chords_path),
                                                 *language_options])
        json_only = ["--json-only"] if "map" not in skip else []
        if "keys" not in skip:
            layers["local_keys"] = run("06_local_keys", [
                str(SCRIPTS / "06_local_keys.py"), str(chords_path), "--outdir", args.outdir,
                *json_only, *language_options])
        if "materials" not in skip:
            layers["materials"] = run("07_sections", [
                str(SCRIPTS / "07_sections.py"), str(chords_path), "--outdir", args.outdir,
                *json_only, *language_options])
        if "map" not in skip:
            report = [str(SCRIPTS / "04_map.py"), str(chords_path),
                      "--outdir", args.outdir, "--combined", *language_options]
            if layers.get("local_keys"):
                report += ["--local-keys", str(chords_path.with_name(f"{stem}.localkeys.json"))]
            if layers.get("materials"):
                report += ["--materials", str(chords_path.with_name(f"{stem}.materials.json"))]
            layers["analysis"] = run("combined analysis report", report)
        if updated_transcription and "transcription-score" not in skip:
            layers["transcription_score"] = export_transcription(updated_transcription, args, skip, audio, routing)
        if "score" not in skip:
            transcription_opts = (["--transcription", str(updated_transcription)]
                                  if updated_transcription else ["--no-transcription"])
            if layers.get("transcription_score"):
                transcription_opts += ["--performance-midi", str(Path(args.outdir) / f"{stem}{PERFORMANCE_SUFFIX}"),
                                       "--struct", str(Path(args.outdir) / f"{stem}{RHYTHM_STRUCT_SUFFIX}")]
            layers["score"] = run("08_score (MusicXML)", [
                str(SCRIPTS / "08_score.py"), str(chords_path), "--outdir", args.outdir,
                "--audio", str(audio),
                *voice_opts, *transcription_opts, *score_export_options(args, skip), *language_options])
            if layers["score"]:
                score = Path(args.outdir) / f"{stem}.score.musicxml"
                layers["score_analysis"] = run("score analysis", [
                    str(SCRIPTS / "score_workbench.py"), str(score), "--outdir", args.outdir,
                    *language_options])
        if "player" in skip and "review" not in skip:
            layers["review"] = run("09_review (HTML)", [
                str(SCRIPTS / "09_review.py"), str(chords_path), "--outdir", args.outdir,
                *voice_opts, *language_options])
        if "player" not in skip:
            player = [str(SCRIPTS / "11_player.py"), str(chords_path),
                      "--outdir", args.outdir, "--audio", str(audio), *voice_opts, *language_options]
            if "review" not in skip:
                player.append("--include-review")
            layers["player"] = run("11_player (audio-following score)", player)
        if args.harmony_review and layers.get("format"):
            review_dir = Path(args.outdir) / f"{stem}.harmony-review"
            # Each release is immutable. A repeated analysis starts a separate review.
            suffix = 2
            while review_dir.exists():
                review_dir = Path(args.outdir) / f"{stem}.harmony-review-{suffix}"
                suffix += 1
            layers["harmony_review"] = run("whole-track harmony review", [
                str(SCRIPTS / "review_publish.py"), str(chords_path), str(review_dir), "--auto"])

        summary.append((audio.name, engine, layers))

    if "bundle" not in skip:
        run("10_bundle (index)", [str(SCRIPTS / "10_bundle.py"),
                                  "--outdir", args.outdir, *language_options])

    print("\n================ PIPELINE SUMMARY ================")
    for name, engine, layers in summary:
        bad = [k for k, v in layers.items() if not v]
        print(f"{name}\n  engine: {engine or '?'}")
        layer_txt = ", ".join("{}={}".format(k, "OK" if v else "SKIP")
                              for k, v in layers.items())
        print("  layers: " + layer_txt)
        if bad:
            print(f"  DEGRADED: {', '.join(bad)} " + tr("(downstream steps continued)", "(下游已按降级链继续)"))


if __name__ == "__main__":
    main()
