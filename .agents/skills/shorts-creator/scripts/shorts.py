#!/usr/bin/env python3
"""쇼츠 제작 파이프라인: new → voice → build → verify → preview → render."""

import argparse
import difflib
import hashlib
import html
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
VOICE_SCRIPT = SKILL.parent / "voice-clone/scripts/voice.py"
VOICE_PYTHON = Path.home() / ".venvs/mlx-audio/bin/python"
HYPERFRAMES = "hyperframes@0.10.59"
GSAP_URL = "https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"
TAIL_SEC = 1.2  # 마지막 말 뒤에 화면을 남기는 시간
SNAP_SEC = 0.45  # 추정 시각을 실제 무음 끝에 맞추는 허용 범위
MIN_CAPTION_SEC = 0.4


def fail(message: str) -> None:
    raise SystemExit(f"오류: {message}")


def run(*cmd) -> str:
    result = subprocess.run([str(c) for c in cmd], check=False, capture_output=True, text=True)
    if result.returncode:
        fail(f"{cmd[0]} 실패\n{(result.stderr or result.stdout).strip()[-1500:]}")
    return result.stderr


def hyperframes(project: Path, *args, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["npx", "-y", HYPERFRAMES, *map(str, args)], cwd=project / "hyperframes",
                          check=False, capture_output=capture, text=True)


def norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).lower()


def read_script(project: Path) -> list[list[tuple[str, str]]]:
    """줄마다 [(읽는 말, 자막), ...]을 돌려준다."""
    path = project / "script.txt"
    if not path.is_file():
        fail(f"대본이 없습니다: {path}")
    lines = []
    for row in path.read_text(encoding="utf-8").splitlines():
        if not row.strip() or row.lstrip().startswith("#"):
            continue
        parts = [[x.strip() for x in part.split("=>")] for part in row.split("|")]
        if any(len(p) > 2 or not norm(p[0]) or not p[-1] for p in parts):
            fail(f"대본 형식이 잘못되었습니다: {row}")
        lines.append([(p[0], p[-1]) for p in parts])
    if not lines:
        fail("대본이 비어 있습니다.")
    return lines


def spoken(parts: list[tuple[str, str]]) -> str:
    return " ".join(p[0] for p in parts)


def cmd_new(args) -> None:
    project = args.project
    if project.exists() and any(project.iterdir()):
        fail(f"이미 내용이 있는 폴더입니다: {project}")
    # GSAP은 별도 약관이 있어 저장소에 넣지 않고 처음 쓸 때 받아 둔다.
    gsap = SKILL / "assets/starter/assets/gsap.min.js"
    if not gsap.is_file():
        part = gsap.with_suffix(".part")
        run("curl", "-fsSL", GSAP_URL, "-o", part)
        part.replace(gsap)
    shutil.copytree(SKILL / "assets/starter", project / "hyperframes")
    (project / "source").mkdir(exist_ok=True)
    page = (SKILL / "assets/template.html").read_text(encoding="utf-8")
    (project / "template.html").write_text(page.replace("@title", html.escape(args.title)), encoding="utf-8")
    (project / "script.txt").write_text(
        "# 한 줄 = 한 장면. | 로 자막을 나누고, 표기가 다르면 읽는말=>자막 으로 적는다.\n", encoding="utf-8")
    print(f"생성: {project}")


def cmd_voice(args) -> None:
    lines, source = read_script(args.project), args.project / "source"
    source.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        text = Path(tmp) / "lines.txt"
        text.write_text("\n".join(map(spoken, lines)), encoding="utf-8")
        wav = Path(tmp) / "narration.wav"
        result = subprocess.run(
            [str(VOICE_PYTHON), str(VOICE_SCRIPT), "say", "--file", str(text), "--voice", args.voice,
             "--speed", str(args.speed), "--out", str(wav)],
            check=False, capture_output=True, text=True)
        if result.returncode:
            fail(f"음성 생성 실패\n{result.stderr.strip()[-1500:]}")
        data = json.loads(result.stdout)
        shutil.copyfile(wav, source / "narration.wav")
    data["file"] = "narration.wav"
    (source / "voice.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"음성 {data['duration']}초, 가장 낮은 일치율 {data['match']}")
    for no, line in enumerate(data["timeline"], 1):
        if line["match"] is None or line["match"] < 0.95:
            print(f"확인 필요 {no}번 줄 ({line['match']})\n  대사: {line['text']}\n  인식: {line['transcript']}")


def char_times(audio: Path, model: Path, line: dict) -> list[float]:
    """줄의 글자(공백·문장부호 제외)마다 발화 시각을 추정한다."""
    size = line["end"] - line["start"]
    with tempfile.TemporaryDirectory() as tmp:
        wav, out = Path(tmp) / "a.wav", Path(tmp) / "a"
        run("ffmpeg", "-y", "-ss", line["start"], "-t", size, "-i", audio, "-ac", 1, "-ar", 16000, wav)
        run("whisper-cli", "-m", model, "-l", "ko", "-ml", 1, "-sow", "-np", "-oj", "-of", out, "-f", wav)
        words = json.loads(out.with_suffix(".json").read_text(encoding="utf-8", errors="replace"))
    heard, times = "", []
    for word in words["transcription"]:
        text = norm(word["text"])
        begin, end = (word["offsets"][k] / 1000 for k in ("from", "to"))
        times += [begin + (end - begin) * i / len(text) for i in range(len(text))]
        heard += text
    target = norm(line["text"])
    # 받아쓰기와 일치한 글자를 기준점으로 삼고 나머지는 선형 보간한다.
    points = [(-1, 0.0)]
    for a, b, n in difflib.SequenceMatcher(None, target, heard, autojunk=False).get_matching_blocks():
        points += [(a + i, times[b + i]) for i in range(n)]
    points.append((len(target), size))
    result = []
    for (i0, t0), (i1, t1) in itertools.pairwise(points):
        result += [t0 + (t1 - t0) * (i - i0) / (i1 - i0) for i in range(i0 + 1, i1 + 1)]
    return [round(line["start"] + min(max(t, 0), size), 3) for t in result[: len(target)]]


def align(project: Path, lines: list[dict]) -> tuple[list[list[float]], list[float]]:
    """글자별 시각과 무음이 끝나는 시각. 음성이 그대로면 저장해 둔 결과를 쓴다."""
    audio, cache = project / "source/narration.wav", project / "source/align.json"
    digest = hashlib.sha256(audio.read_bytes()).hexdigest()
    if cache.is_file():
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved["audio"] == digest:
            return saved["chars"], saved["pauses"]
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(VOICE_SCRIPT.parent))
    import voice
    override = os.environ.get("WHISPER_MODEL")
    models = [Path(override).expanduser()] if override else voice.WHISPER_MODELS
    model = next((m for m in models if m.is_file()), None)
    if not model or not shutil.which("whisper-cli"):
        fail("whisper-cli 또는 모델이 없습니다. WHISPER_MODEL에 ggml 모델 경로를 지정하세요.")
    with ThreadPoolExecutor(3) as pool:
        chars = list(pool.map(lambda line: char_times(audio, model, line), lines))
    log = run("ffmpeg", "-hide_banner", "-i", audio, "-af", "silencedetect=noise=-38dB:d=0.09", "-f", "null", "-")
    pauses = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", log)]
    cache.write_text(json.dumps({"audio": digest, "chars": chars, "pauses": pauses}), encoding="utf-8")
    return chars, pauses


def srt_time(sec: float) -> str:
    ms = round(sec * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def cmd_build(args) -> None:
    project = args.project
    script = read_script(project)
    voice_json = project / "source/voice.json"
    if not voice_json.is_file():
        fail("음성이 없습니다. voice를 먼저 실행하세요.")
    data = json.loads(voice_json.read_text(encoding="utf-8"))
    lines, total = data["timeline"], round(data["duration"] + TAIL_SEC, 2)
    if [norm(spoken(p)) for p in script] != [norm(line["text"]) for line in lines]:
        fail("읽는 말이 음성과 다릅니다. voice를 다시 실행하세요.")
    chars, pauses = align(project, lines)

    def at(no: int, phrase: str | None = None, offset: int = 0) -> float:
        if not 1 <= no <= len(lines):
            fail(f"template.html이 없는 줄을 가리킵니다: {no}")
        line = lines[no - 1]
        pos = norm(line["text"]).find(norm(phrase)) if phrase else offset
        if pos < 0:
            fail(f"{no}번 줄에 '{phrase}'가 없습니다.")
        if pos == 0:
            return line["start"]
        guess = chars[no - 1][pos]
        # 쉼 직후에 시작하는 말은 실제 무음이 끝나는 시각에 맞춘다.
        text = line["text"]
        after_pause = any(len(norm(text[: m.end()])) == pos for m in re.finditer(r"[,.?!]", text))
        near = [p for p in pauses if abs(p - guess) <= SNAP_SEC and line["start"] < p < line["end"]]
        return min(near, key=lambda p: abs(p - guess)) if near and after_pause else guess

    captions, scenes = [], []
    for no, (line, parts) in enumerate(zip(lines, script, strict=True), 1):
        offset, starts = 0, []
        for read, _ in parts:
            starts.append(at(no, offset=offset))
            offset += len(norm(read))
        segments = [{"start": round(s, 3), "end": round(e, 3), "tts": p[0], "caption": p[1]}
                    for s, e, p in zip(starts, [*starts[1:], line["end"]], parts, strict=True)]
        short = next((s for s in segments if s["end"] - s["start"] < MIN_CAPTION_SEC), None)
        if short:
            fail(f"{no}번 줄 자막이 너무 짧습니다. 옆 자막과 합치세요: {short['caption']}")
        captions += segments
        scenes.append({"id": f"scene_{no:02}", "start": line["start"], "end": line["end"], "segments": segments})

    def scene_len(match: re.Match) -> str:
        first, last = int(match[1]), int(match[2] or match[1])
        end = at(last + 1) if last < len(lines) else total
        return f"{end - at(first):.3f}"

    page = (project / "template.html").read_text(encoding="utf-8")
    # 주석 속 예시의 시간 표시까지 해석하지 않도록 주석을 먼저 지운다.
    page = re.sub(r"<!--(?! @captions).*?-->", "", page, flags=re.DOTALL)
    page = re.sub(r"^[ \t]*//[^\n]*\n", "", page, flags=re.MULTILINE)
    page = re.sub(r"@dur\{(\d+)(?:-(\d+))?\}", scene_len, page)
    page = re.sub(r"@\{(\d+)(?::([^}]+))?\}", lambda m: f"{at(int(m[1]), m[2]):.3f}", page)
    # 화면 자막은 줄 사이 쉼 동안에도 남겨 읽을 시간을 준다.
    ends = [*(c["start"] for c in captions[1:]), total]
    page = page.replace("@total", str(total)).replace("@audio", str(data["duration"]))
    page = page.replace("<!-- @captions -->", "\n      ".join(
        f'<div id="cap-{i}" class="cap clip" data-start="{c["start"]}" data-duration="{end - c["start"]:.3f}" '
        f'data-track-index="9">{html.escape(c["caption"])}</div>'
        for i, (c, end) in enumerate(zip(captions, ends, strict=True), 1)))
    left = re.search(r"@(?:dur)?\{[^}]*\}?", page)
    if left:
        fail(f"template.html의 시간 표시를 해석할 수 없습니다: {left[0]}")

    (project / "timeline.json").write_text(
        json.dumps({"duration": total, "scenes": scenes}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (project / "captions.srt").write_text("\n".join(
        f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{c['caption']}\n"
        for i, c in enumerate(captions, 1)), encoding="utf-8")
    audio_dir = project / "hyperframes/assets/audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(project / "source/narration.wav", audio_dir / "narration.wav")
    (project / "hyperframes/index.html").write_text(page, encoding="utf-8")
    print(f"장면 {len(scenes)}개, 자막 {len(captions)}개, 전체 {total}초")


def cmd_verify(args) -> None:
    project, frames = args.project, args.project / "frames"
    path = project / "timeline.json"
    if not path.is_file():
        fail("build를 먼저 실행하세요.")
    scenes = json.loads(path.read_text(encoding="utf-8"))["scenes"]
    times = ",".join(f"{t:.2f}" for t in [0.3, *(s["end"] - 0.1 for s in scenes)])
    with ThreadPoolExecutor(2) as pool:
        check = pool.submit(hyperframes, project, "check", "--safe-zone", "shorts", capture=True)
        snap = pool.submit(hyperframes, project, "snapshot", "--no-end", "-o", frames, "--at", times, capture=True)
    # 장면을 한 파일에 두는 구성이라 항상 나오는 구조 권장은 숨긴다.
    known = ("nested_structure_needs_subcomposition", "timeline_track_too_dense")
    result, hidden = check.result(), False
    for line in (result.stdout or result.stderr).splitlines():
        if not line.startswith("    "):
            hidden = any(k in line for k in known)
        if line.strip() and not hidden:
            print(line)
    if snap.result().returncode:
        fail(f"화면 캡처 실패\n{(snap.result().stdout + snap.result().stderr)[-1500:]}")
    print("화면 모음:", *sorted(map(str, frames.glob("contact-sheet*.jpg"))), sep="\n  ")
    sys.exit(result.returncode)


def cmd_preview(args) -> None:
    if args.stop:
        sys.exit(hyperframes(args.project, "preview", "--stop").returncode)
    sys.exit(hyperframes(args.project, "preview", "--background", "--no-open" if args.no_open else "--open").returncode)


def cmd_render(args) -> None:
    out = args.project / f"{args.project.name}.mp4"
    result = hyperframes(args.project, "render", "--output", out, capture=True)
    if result.returncode:
        fail(f"렌더링 실패\n{(result.stdout + result.stderr)[-2000:]}")
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height:format=duration",
         "-of", "json", str(out)], check=True, capture_output=True, text=True)
    info = json.loads(probe.stdout)
    codecs = {s["codec_name"] for s in info["streams"]}
    video = next(s for s in info["streams"] if "width" in s)
    if (video["width"], video["height"]) != (1080, 1920) or len(codecs) < 2:
        fail(f"결과 규격이 다릅니다: {info}")
    print(f"{out}\n1080x1920, {float(info['format']['duration']):.1f}초, {'/'.join(sorted(codecs))}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func, text in [
        ("new", cmd_new, "새 영상 폴더 만들기"), ("voice", cmd_voice, "대본으로 음성 생성"),
        ("build", cmd_build, "타이밍, SRT, 화면 생성"), ("verify", cmd_verify, "검사와 장면별 캡처"),
        ("preview", cmd_preview, "프리뷰 서버"), ("render", cmd_render, "MP4 출력"),
    ]:
        p = sub.add_parser(name, help=text)
        p.add_argument("project", type=lambda v: Path(v).expanduser().resolve(), help="영상 폴더")
        p.set_defaults(func=func)
        if name == "new":
            p.add_argument("--title", required=True)
        elif name == "voice":
            p.add_argument("--voice", default="junsuk")
            p.add_argument("--speed", type=float, default=1.05)
        elif name == "preview":
            p.add_argument("--stop", action="store_true")
            p.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    if args.command != "new" and not args.project.is_dir():
        fail(f"영상 폴더가 없습니다: {args.project}")
    args.func(args)


if __name__ == "__main__":
    main()
