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
import argparse, json, os, subprocess, sys, time
from pathlib import Path

from i18n import add_language_argument, translator
from instrumentation import (
    DETAILED_STEMS,
    STANDARD_STEMS,
    analyze as analyze_instrumentation,
    check_stems,
    select_profile,
    write_report,
)
from performance_midi import PERFORMANCE_SUFFIX
from pipeline_io import (
    RUN_MANIFEST_SCHEMA,
    RUN_MANIFEST_SUFFIX,
    atomic_write_json,
    file_sha256,
    generate_run_id,
    utc_now_iso,
    verify_track_artifacts,
)
from rhythm_snap import RHYTHM_STRUCT_SUFFIX
from score_analysis import PRINTED_SCORE_EXTENSIONS, SCORE_EXTENSIONS
from transcription_score import TRANSCRIPTION_SUFFIX

SCRIPTS = Path(__file__).resolve().parent
AUDIO_EXT = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aiff", ".aif", ".wma"}
AUDIO_MODEL_OPTIONAL_MODULES = frozenset({
    "instrumentation",
    "quality",
    "materials",
    "summary",
    "score-analysis",
})


def env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def routing_without_instrumentation(requested="auto", *, skip_stems=False, piano_solo=False):
    if skip_stems:
        profile = "mix"
    elif requested == "auto":
        profile = "mix" if piano_solo else "standard"
    else:
        profile = requested
    stems = {"mix": ("mix",), "standard": STANDARD_STEMS, "detailed": DETAILED_STEMS}[profile]
    models = {"mix": (), "standard": ("htdemucs",), "detailed": ("htdemucs", "htdemucs_6s")}[profile]
    return {
        "requested_profile": requested,
        "profile": profile,
        "stems": list(stems),
        "separation_models": list(models),
        "piano_solo": bool(piano_solo and profile == "mix"),
    }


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
                    help="逗号分隔,可含 instrumentation/stems/transcribe/rhythm-snap/transcription-score/quality/summary/map/keys/materials/score/score-analysis/pdf/review/player/bundle")
    ap.add_argument("--audio-model", action="store_true", default=env_flag("CHORDS_AUDIO_MODEL"),
                    help="由具备音频理解能力的模型调用时关闭冗余/易误导的可选模块(instrumentation/quality/materials/summary/score-analysis);也可设 CHORDS_AUDIO_MODEL=1")
    ap.add_argument("--include", default="",
                    help="逗号分隔,在 --audio-model 模式下显式重新开启指定可选模块")
    ap.add_argument("--piano-solo", action="store_true",
                    help="直接声明录音为钢琴独奏(跳过 instrumentation 时启用 mix 与钢琴单轨排版)")
    ap.add_argument("--strict", action="store_true",
                    help="任意可降级阶段失败时也返回非零退出码")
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
    explicit_skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    include = {s.strip() for s in args.include.split(",") if s.strip()}
    auto_skip = (set(AUDIO_MODEL_OPTIONAL_MODULES) - include) if args.audio_model else set()
    if args.extended_harmony:
        auto_skip.discard("quality")
    skip = explicit_skip | auto_skip
    requested_profile = "detailed" if args.prepare_band else args.transcription_profile
    if args.audio_model and auto_skip:
        disabled = ", ".join(sorted(auto_skip))
        print(f"[audio-model] optional modules disabled by default: {disabled}", flush=True)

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
    any_failed = False
    any_degraded = False
    any_formatted = False
    outdir_path = Path(args.outdir)

    def run_stage(stages, key, label, cmd, *, critical=False, artifact=None):
        t0 = time.monotonic()
        ok = run(label, cmd)
        dt = round(time.monotonic() - t0, 3)
        status = "ok" if ok else ("failed" if critical else "degraded")
        entry = {"status": status, "duration_sec": dt}
        if artifact:
            entry["artifact"] = artifact
        stages[key] = entry
        return ok

    def mark_stage(stages, key, status, *, reason=None, duration_sec=0.0, artifact=None):
        entry = {"status": status, "duration_sec": round(duration_sec, 3)}
        if reason:
            entry["reason"] = reason
        if artifact:
            entry["artifact"] = artifact
        stages[key] = entry

    def finalize_track(audio, stem, run_id, started_at, track_t0, engine, routing, stages):
        nonlocal any_failed, any_degraded
        statuses = [s["status"] for s in stages.values()]
        if "failed" in statuses:
            track_status = "failed"
            any_failed = True
        elif "degraded" in statuses:
            track_status = "degraded"
            any_degraded = True
        else:
            track_status = "ok"
        audio_sha = file_sha256(audio)
        manifest_path = outdir_path / f"{stem}{RUN_MANIFEST_SUFFIX}"
        manifest = {
            "schema": RUN_MANIFEST_SCHEMA,
            "run_id": run_id,
            "started_at": started_at,
            "finished_at": utc_now_iso(),
            "duration_sec": round(time.monotonic() - track_t0, 3),
            "status": track_status,
            "python": sys.version.split()[0],
            "engine": engine or None,
            "input": {"file": str(audio), "name": audio.name, "source_sha256": audio_sha},
            "options": {
                "audio_model": bool(args.audio_model),
                "requested_profile": requested_profile,
                "resolved_profile": routing["profile"],
                "piano_solo": bool(routing["piano_solo"]),
                "lang": args.lang,
                "skip": sorted(skip),
                "include": sorted(include),
                "extended_harmony": bool(args.extended_harmony),
                "harmony_review": bool(args.harmony_review),
                "prepare_band": bool(args.prepare_band),
                "meter_map": str(args.meter_map) if args.meter_map else None,
            },
            "stages": stages,
        }
        atomic_write_json(manifest_path, manifest)
        check = verify_track_artifacts(outdir_path, stem, expected_sha256=audio_sha)
        manifest["artifacts"] = check
        atomic_write_json(manifest_path, manifest)
        summary.append((audio.name, engine, track_status, stages, manifest_path))

    for audio in files:
        stem = audio.stem
        run_id = generate_run_id()
        started_at = utc_now_iso()
        track_t0 = time.monotonic()
        print(f"\n########## {audio.name} (run={run_id}) ##########")
        layers = {}
        stages = {}

        report = None
        instrumentation = None
        if "instrumentation" in skip:
            routing = routing_without_instrumentation(
                requested_profile, skip_stems="stems" in skip, piano_solo=args.piano_solo)
            profile = routing["profile"]
            mode_note = "audio-model" if args.audio_model else "skipped"
            mark_stage(stages, "instrumentation", "skipped", reason=mode_note)
            print(f"\n=== instrumentation ({mode_note} -> {profile}) ===", flush=True)
            if requested_profile == "auto" and not args.piano_solo and "stems" not in skip:
                print(f"[{audio.name}] instrumentation skipped; defaulting to {profile}. "
                      "Pass --transcription-profile mix|standard|detailed or --piano-solo to override.",
                      flush=True)
        else:
            print("\n=== instrumentation (before separation) ===", flush=True)
            t0 = time.monotonic()
            instrumentation = analyze_instrumentation(audio)
            routing = select_profile(instrumentation, requested_profile, skip_stems="stems" in skip)
            if args.piano_solo and routing["profile"] == "mix":
                routing["piano_solo"] = True
            instrumentation["routing"] = routing
            report = write_report(audio, outdir_path, instrumentation)
            profile = routing["profile"]
            inst_ok = instrumentation["status"] == "analyzed"
            layers["instrumentation"] = inst_ok
            mark_stage(stages, "instrumentation", "ok" if inst_ok else "degraded",
                       reason=instrumentation.get("reason"), duration_sec=time.monotonic() - t0,
                       artifact=report.name)
            print(f"[{audio.name}] {instrumentation['ensemble']} → {profile} ({report})", flush=True)
            if instrumentation.get("reason"):
                print(f"[DEGRADED] instrumentation: {instrumentation['reason']}", file=sys.stderr)

        raw = outdir_path / f"{stem}.raw.json"
        engine = ""
        layers["chords"] = run_stage(
            stages, "chords", "01_extract (chords)",
            [str(SCRIPTS / "01_extract.py"), str(audio), "--outdir", args.outdir],
            critical=True, artifact=raw.name)
        if not layers["chords"]:
            for blocked in ("voices", "structure", "quality", "transcription", "format",
                            "summary", "local_keys", "materials", "analysis",
                            "transcription_score", "score", "score_analysis", "review", "player"):
                mark_stage(stages, blocked, "blocked", reason="upstream chords failed")
            finalize_track(audio, stem, run_id, started_at, track_t0, engine, routing, stages)
            continue

        if profile != "mix" and "stems" not in skip:
            layers["voices"] = run_stage(
                stages, "voices", "01c_voices (stem candidates)",
                [str(SCRIPTS / "01c_voices.py"), str(audio), "--outdir", args.outdir],
                artifact=f"{stem}.voices.json")
        else:
            reason = "skip stems" if "stems" in skip else "mix profile"
            mark_stage(stages, "voices", "skipped", reason=reason)
        voice_opts = [] if layers.get("voices") else ["--no-voices"]

        structure_args = [str(SCRIPTS / "01b_structure.py"), str(audio), "--outdir", args.outdir]
        if args.meter_map:
            structure_args += ["--meter-map", str(args.meter_map)]
        layers["structure"] = run_stage(
            stages, "structure", "01b_structure", structure_args,
            critical=bool(args.meter_map), artifact=f"{stem}.struct.json")
        if args.meter_map and not layers["structure"]:
            for blocked in ("quality", "transcription", "format", "summary", "local_keys",
                            "materials", "analysis", "transcription_score", "score",
                            "score_analysis", "review", "player"):
                mark_stage(stages, blocked, "blocked", reason="upstream meter-map structure failed")
            finalize_track(audio, stem, run_id, started_at, track_t0, engine, routing, stages)
            continue

        # BTC 大词汇已生效时,模板质量推断会被 02_format 优先覆盖,跳过更省时
        if raw.exists():
            engine = json.loads(raw.read_text(encoding="utf-8"))["song"].get("engine", "")
        if "quality" not in skip and ("btc" not in engine or args.extended_harmony):
            q_cmd = [str(SCRIPTS / "01d_quality.py"), str(audio), str(raw),
                     "--outdir", args.outdir]
            if args.extended_harmony:
                q_cmd += ["--vocabulary", "extended"]
            layers["quality"] = run_stage(
                stages, "quality", "01d_quality" + (" (extended)" if args.extended_harmony else ""),
                q_cmd, artifact=f"{stem}.quality.json")
        else:
            q_reason = "skipped" if "quality" in skip else "btc active"
            mark_stage(stages, "quality", "skipped", reason=q_reason)

        updated_transcription = None
        if "transcribe" not in skip:
            transcription = outdir_path / f"{stem}{TRANSCRIPTION_SUFFIX}"
            previous = transcription.stat().st_mtime_ns if transcription.is_file() else None
            drum_options = ["--adtof-bin", args.adtof_bin] if args.adtof_bin else []
            accompaniment_options = ["--reduce-accompaniment-bleed"] if args.reduce_accompaniment_bleed else []
            layers["transcription"] = run_stage(
                stages, "transcription", "01e_transcribe (basic-pitch)",
                [str(SCRIPTS / "01e_transcribe.py"), str(audio), "--outdir", args.outdir,
                 "--profile", profile, *drum_options, *accompaniment_options],
                artifact=transcription.name)
            # A partial run can still write usable notes from successful stems.
            if transcription.is_file() and transcription.stat().st_mtime_ns != previous:
                updated_transcription = transcription
        else:
            mark_stage(stages, "transcription", "skipped", reason="skip transcribe")

        if instrumentation is not None:
            stem_evidence = check_stems(audio, outdir_path, instrumentation)
            if stem_evidence:
                instrumentation["stem_evidence"] = stem_evidence
                write_report(audio, outdir_path, instrumentation)
        fmt_cmd = [str(SCRIPTS / "02_format.py"), str(raw), "--outdir", args.outdir, *voice_opts]
        if not layers.get("structure"):
            fmt_cmd.append("--no-struct")
        if report is not None:
            fmt_cmd += ["--instrumentation", str(report)]
        if updated_transcription:
            fmt_cmd += ["--transcription", str(updated_transcription)]
        elif not layers.get("transcription"):
            fmt_cmd.append("--no-transcription")
        if args.extended_harmony and layers.get("quality"):
            qpath = outdir_path / f"{stem}.quality.json"
            if qpath.exists():
                fmt_cmd += ["--quality", str(qpath)]
        elif not layers.get("quality"):
            fmt_cmd.append("--no-quality")
        chords_path = outdir_path / f"{stem}.chords.json"
        layers["format"] = run_stage(
            stages, "format", "02_format", fmt_cmd,
            critical=True, artifact=chords_path.name)
        if not layers["format"]:
            for blocked in ("band_evidence", "bachi", "summary", "local_keys", "materials",
                            "analysis", "score", "score_analysis", "review", "player", "harmony_review"):
                mark_stage(stages, blocked, "blocked", reason="upstream format failed")
            if updated_transcription and "transcription-score" not in skip:
                t0 = time.monotonic()
                ok = export_transcription(updated_transcription, args, skip, audio, routing)
                layers["transcription_score"] = ok
                mark_stage(stages, "transcription_score", "ok" if ok else "degraded",
                           duration_sec=time.monotonic() - t0)
            finalize_track(audio, stem, run_id, started_at, track_t0, engine, routing, stages)
            continue

        any_formatted = True
        if args.prepare_band:
            layers["band_evidence"] = run_stage(
                stages, "band_evidence", "band score evidence",
                [str(SCRIPTS / "band_score.py"), "prepare", str(chords_path),
                 "--output", str(chords_path.with_name(f"{stem}.band-evidence.json"))],
                artifact=f"{stem}.band-evidence.json")
        if args.bachi_checkout:
            python_override = ["--python", args.bachi_python] if args.bachi_python else []
            layers["bachi"] = run_stage(
                stages, "bachi", "BACHI (transcribed notes)",
                [str(SCRIPTS / "bachi_evidence.py"), str(chords_path),
                 "--checkout", str(args.bachi_checkout), "--checkpoint", str(args.bachi_checkpoint),
                 *python_override])
        if "summary" not in skip:
            layers["summary"] = run_stage(
                stages, "summary", "03_summarize",
                [str(SCRIPTS / "03_summarize.py"), str(chords_path), *language_options])
        else:
            mark_stage(stages, "summary", "skipped", reason="audio-model" if args.audio_model else "skip summary")

        json_only = ["--json-only"] if "map" not in skip else []
        if "keys" not in skip:
            layers["local_keys"] = run_stage(
                stages, "local_keys", "06_local_keys",
                [str(SCRIPTS / "06_local_keys.py"), str(chords_path), "--outdir", args.outdir,
                 *json_only, *language_options],
                artifact=f"{stem}.localkeys.json")
        else:
            mark_stage(stages, "local_keys", "skipped", reason="skip keys")

        if "materials" not in skip:
            layers["materials"] = run_stage(
                stages, "materials", "07_sections",
                [str(SCRIPTS / "07_sections.py"), str(chords_path), "--outdir", args.outdir,
                 *json_only, *language_options],
                artifact=f"{stem}.materials.json")
        else:
            mark_stage(stages, "materials", "skipped",
                       reason="audio-model" if args.audio_model else "skip materials")

        if "map" not in skip:
            report_cmd = [str(SCRIPTS / "04_map.py"), str(chords_path),
                          "--outdir", args.outdir, "--combined", *language_options]
            if layers.get("local_keys"):
                report_cmd += ["--local-keys", str(chords_path.with_name(f"{stem}.localkeys.json"))]
            if layers.get("materials"):
                report_cmd += ["--materials", str(chords_path.with_name(f"{stem}.materials.json"))]
            layers["analysis"] = run_stage(
                stages, "analysis", "combined analysis report", report_cmd,
                artifact=f"{stem}.analysis.md")
        else:
            mark_stage(stages, "analysis", "skipped", reason="skip map")

        if updated_transcription and "transcription-score" not in skip:
            t0 = time.monotonic()
            ok = export_transcription(updated_transcription, args, skip, audio, routing)
            layers["transcription_score"] = ok
            mark_stage(stages, "transcription_score", "ok" if ok else "degraded",
                       duration_sec=time.monotonic() - t0, artifact=f"{stem}.transcribed.musicxml")
        elif "transcription-score" in skip:
            mark_stage(stages, "transcription_score", "skipped", reason="skip transcription-score")

        if "score" not in skip:
            transcription_opts = (["--transcription", str(updated_transcription)]
                                  if updated_transcription else ["--no-transcription"])
            if layers.get("transcription_score"):
                transcription_opts += ["--performance-midi", str(outdir_path / f"{stem}{PERFORMANCE_SUFFIX}"),
                                       "--struct", str(outdir_path / f"{stem}{RHYTHM_STRUCT_SUFFIX}")]
            layers["score"] = run_stage(
                stages, "score", "08_score (MusicXML)",
                [str(SCRIPTS / "08_score.py"), str(chords_path), "--outdir", args.outdir,
                 "--audio", str(audio),
                 *voice_opts, *transcription_opts, *score_export_options(args, skip), *language_options],
                artifact=f"{stem}.score.json")
            if layers["score"] and "score-analysis" not in skip:
                score = outdir_path / f"{stem}.score.musicxml"
                layers["score_analysis"] = run_stage(
                    stages, "score_analysis", "score analysis",
                    [str(SCRIPTS / "score_workbench.py"), str(score), "--outdir", args.outdir,
                     *language_options],
                    artifact=f"{stem}.score-analysis.json")
            elif "score-analysis" in skip:
                mark_stage(stages, "score_analysis", "skipped",
                           reason="audio-model" if args.audio_model else "skip score-analysis")
        else:
            mark_stage(stages, "score", "skipped", reason="skip score")

        if "player" in skip and "review" not in skip:
            layers["review"] = run_stage(
                stages, "review", "09_review (HTML)",
                [str(SCRIPTS / "09_review.py"), str(chords_path), "--outdir", args.outdir,
                 *voice_opts, *language_options],
                artifact=f"{stem}.review.html")
        if "player" not in skip:
            player = [str(SCRIPTS / "11_player.py"), str(chords_path),
                      "--outdir", args.outdir, "--audio", str(audio), *voice_opts, *language_options]
            if "review" not in skip:
                player.append("--include-review")
            layers["player"] = run_stage(
                stages, "player", "11_player (audio-following score)", player,
                artifact=f"{stem}.player.html")
        else:
            mark_stage(stages, "player", "skipped", reason="skip player")

        if args.harmony_review:
            review_dir = outdir_path / f"{stem}.harmony-review"
            # Each release is immutable. A repeated analysis starts a separate review.
            suffix = 2
            while review_dir.exists():
                review_dir = outdir_path / f"{stem}.harmony-review-{suffix}"
                suffix += 1
            layers["harmony_review"] = run_stage(
                stages, "harmony_review", "whole-track harmony review",
                [str(SCRIPTS / "review_publish.py"), str(chords_path), str(review_dir), "--auto"])

        finalize_track(audio, stem, run_id, started_at, track_t0, engine, routing, stages)

    if "bundle" not in skip and any_formatted:
        run("10_bundle (index)", [str(SCRIPTS / "10_bundle.py"),
                                  "--outdir", args.outdir, *language_options])

    print("\n================ PIPELINE SUMMARY ================")
    for name, engine, track_status, stages, manifest_path in summary:
        failed = [k for k, v in stages.items() if v["status"] == "failed"]
        blocked = [k for k, v in stages.items() if v["status"] == "blocked"]
        degraded = [k for k, v in stages.items() if v["status"] == "degraded"]
        print(f"{name} [{track_status.upper()}]\n  engine: {engine or '?'}")
        layer_txt = ", ".join(f"{k}={v['status'].upper()}" for k, v in stages.items())
        print("  layers: " + layer_txt)
        if failed:
            print(f"  FAILED: {', '.join(failed)}")
        if blocked:
            print(f"  BLOCKED: {', '.join(blocked)}")
        if degraded:
            print(f"  DEGRADED: {', '.join(degraded)} " + tr("(downstream steps continued)", "(下游已按降级链继续)"))
        print(f"  manifest: {manifest_path}")

    if any_failed:
        sys.exit(2)
    if args.strict and any_degraded:
        sys.exit(1)


if __name__ == "__main__":
    main()
