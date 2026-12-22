#!/usr/bin/env python3
"""로컬 목소리 복제: 목소리 등록(register), 목록(list), 음성 생성(say)."""

import argparse
import contextlib
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

MODEL_ID = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit"
VOICES = Path(
    os.environ.get("VOICE_CLONE_HOME", Path.home() / ".local/share/voice-clone")
) / "voices"
WHISPER_MODELS = [
    Path.home() / "Library/Application Support/Keyless/models/ggml-large-v3-turbo-q5_0.bin",
    Path.home() / "Library/Application Support/Screen Studio/models/ggml-small.bin",
]
LINE_PAUSE_SEC = 0.35
RETRY_BELOW = 0.9  # 줄별 일치율이 이보다 낮으면 다시 합성한다.
FADE_SEC = 0.03


def fail(message: str) -> None:
    raise SystemExit(f"오류: {message}")


def ffmpeg(*args) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *map(str, args)]
    result = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if result.returncode:
        fail(f"ffmpeg 실패\n{result.stderr.strip()}")


def duration(path: Path) -> float:
    with wave.open(str(path), "rb") as wf:
        return wf.getnframes() / wf.getframerate()


def transcribe(path: Path) -> str | None:
    """whisper-cli로 받아쓴다. 도구나 모델이 없거나 실패하면 None."""
    override = os.environ.get("WHISPER_MODEL")
    candidates = [Path(override).expanduser()] if override else WHISPER_MODELS
    model = next((m for m in candidates if m.is_file()), None)
    if not model or not shutil.which("whisper-cli"):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        wav16 = Path(tmp) / "in.wav"
        ffmpeg("-i", path, "-ac", 1, "-ar", 16000, wav16)
        result = subprocess.run(
            ["whisper-cli", "-m", str(model), "-l", "ko", "-nt", "-np", "-f", str(wav16)],
            check=False, capture_output=True, text=True,
        )
    if result.returncode:
        print(f"받아쓰기 실패: {result.stderr.strip()[-300:]}", file=sys.stderr)
        return None
    return " ".join(result.stdout.split()) or None


def similarity(a: str, b: str) -> float:
    a, b = (re.sub(r"[\W_]+", "", s).lower() for s in (a, b))
    return round(difflib.SequenceMatcher(None, a, b, autojunk=False).ratio(), 3)


def voice_dir(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9가-힣][A-Za-z0-9가-힣_-]*", name):
        fail("목소리 이름에는 한글, 영문, 숫자, -, _ 만 쓸 수 있습니다.")
    return VOICES / name


def show(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_register(args) -> None:
    dest = voice_dir(args.name)
    if dest.exists() and not args.force:
        fail(f"'{args.name}' 목소리가 이미 있습니다. 교체하려면 --force를 붙이세요.")
    source = args.audio.expanduser()
    if not source.is_file():
        fail(f"녹음 파일이 없습니다: {source}")
    with tempfile.TemporaryDirectory() as tmp:
        ref = Path(tmp) / "ref.wav"
        cut = ["-t", args.duration] if args.duration else []
        ffmpeg("-ss", args.start, "-i", source, *cut, "-vn", "-ac", 1, "-ar", 24000,
               "-c:a", "pcm_s16le", ref)
        sec = duration(ref)
        if not 5 <= sec <= 20:
            fail(f"참조 구간이 {sec:.1f}초입니다. --start/--duration으로 5~20초를 고르세요.")
        text = (args.text or transcribe(ref) or "").strip()
        if not text:
            fail("자동 받아쓰기를 할 수 없습니다. --text로 녹음 대본을 넣어 주세요.")
        VOICES.mkdir(parents=True, exist_ok=True, mode=0o700)
        dest.mkdir(exist_ok=True, mode=0o700)
        shutil.copyfile(ref, dest / "ref.wav")
        (dest / "ref.txt").write_text(text + "\n", encoding="utf-8")
    show({"voice": args.name, "path": str(dest), "duration": round(sec, 2),
          "ref_text": text, "auto_transcribed": not args.text})


def cmd_list(_args) -> None:
    show([
        {"voice": d.name, "duration": round(duration(d / "ref.wav"), 2),
         "ref_text": (d / "ref.txt").read_text(encoding="utf-8").strip()}
        for d in sorted(VOICES.glob("*"))
        if (d / "ref.wav").is_file() and (d / "ref.txt").is_file()
    ])


def cmd_say(args) -> None:
    voice = voice_dir(args.voice)
    if not (voice / "ref.wav").is_file() or not (voice / "ref.txt").is_file():
        fail(f"'{args.voice}' 목소리가 없습니다. list로 확인하거나 register로 등록하세요.")
    if args.file and not args.file.expanduser().is_file():
        fail(f"대사 파일이 없습니다: {args.file}")
    raw = args.text if args.text is not None else args.file.expanduser().read_text(encoding="utf-8")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        fail("읽을 대사가 비어 있습니다.")
    if not 0.5 <= args.speed <= 2:
        fail("--speed는 0.5~2.0 사이여야 합니다.")
    out = args.out.expanduser().resolve()
    if out.suffix.lower() != ".wav":
        fail("--out은 .wav 파일이어야 합니다.")
    if out.exists() and not args.force:
        fail(f"결과 파일이 이미 있습니다: {out} (교체하려면 --force)")

    # 라이브러리 로그가 결과 JSON과 섞이지 않게 stderr로 보낸다.
    with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(sys.stderr):
        from mlx_audio.tts.generate import generate_audio
        from mlx_audio.tts.utils import load_model

        model = load_model(MODEL_ID)
        ref_text = (voice / "ref.txt").read_text(encoding="utf-8").strip()
        clips, timeline, cursor = [], [], 0.0
        for i, line in enumerate(lines):
            takes = []
            for take in range(1 if args.no_check else args.takes):
                print(f"[{i + 1}/{len(lines)}] take {take + 1}: {line}")
                prefix = f"line_{i}_{take}"
                generate_audio(
                    text=line, model=model, ref_audio=str(voice / "ref.wav"), ref_text=ref_text,
                    lang_code="Korean", max_tokens=4096, output_path=tmp, file_prefix=prefix,
                    audio_format="wav", join_audio=True, verbose=False,
                )
                raw_clip = Path(tmp) / f"{prefix}.wav"
                if not raw_clip.is_file() or duration(raw_clip) < 0.1:
                    fail(f"{i + 1}번째 줄의 음성이 생성되지 않았습니다.")
                heard = None if args.no_check else transcribe(raw_clip)
                match = similarity(line, heard) if heard else None
                takes.append((match, heard, raw_clip))
                if match is None or match >= RETRY_BELOW:
                    break
            match, heard, raw_clip = max(takes, key=lambda t: -1 if t[0] is None else t[0])
            # 속도는 모델 옵션 대신 atempo로 조절해 음높이를 유지한다.
            clip = Path(tmp) / f"paced_{i}.wav"
            ffmpeg("-i", raw_clip, "-af", f"atempo={args.speed}", "-c:a", "pcm_s16le", clip)
            clips.append(clip)
            end = cursor + duration(clip)
            timeline.append({"text": line, "start": round(cursor, 3), "end": round(end, 3),
                             "match": match, "transcript": heard, "takes": len(takes)})
            cursor = end + LINE_PAUSE_SEC

        inputs = [arg for clip in clips for arg in ("-i", clip)]
        chains = [
            f"[{i}:a]" + (f"apad=pad_dur={LINE_PAUSE_SEC}" if i < len(clips) - 1 else "anull")
            + f"[a{i}]"
            for i in range(len(clips))
        ]
        joined = "".join(f"[a{i}]" for i in range(len(clips)))
        chains.append(f"{joined}concat=n={len(clips)}:v=0:a=1,loudnorm=I=-16:TP=-1.5:LRA=7[out]")
        final = Path(tmp) / "final.wav"
        ffmpeg(*inputs, "-filter_complex", ";".join(chains), "-map", "[out]",
               "-ac", 1, "-ar", 48000, "-c:a", "pcm_s16le", final)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(final, out)

    scores = [t["match"] for t in timeline]
    show({"file": str(out), "voice": args.voice, "duration": round(duration(out), 2),
          "match": None if None in scores else min(scores), "timeline": timeline})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("register", help="녹음에서 새 목소리 등록")
    p.add_argument("--name", required=True)
    p.add_argument("--audio", type=Path, required=True)
    p.add_argument("--start", type=float, default=0, help="시작 위치(초)")
    p.add_argument("--duration", type=float, help="사용할 길이(초)")
    p.add_argument("--text", help="녹음 구간의 정확한 대본(생략하면 자동 받아쓰기)")
    p.add_argument("--force", action="store_true", help="같은 이름의 목소리 교체")
    p.set_defaults(func=cmd_register)

    p = sub.add_parser("list", help="등록된 목소리 목록")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("say", help="대사를 음성으로 생성")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--text")
    group.add_argument("--file", type=Path, help="한 줄에 한두 문장씩 적은 UTF-8 텍스트")
    p.add_argument("--voice", default="junsuk")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--speed", type=float, default=1.0)
    p.add_argument("--takes", type=int, choices=range(1, 6), default=3, help="줄별 최대 합성 횟수")
    p.add_argument("--no-check", action="store_true", help="받아쓰기 검사 생략")
    p.add_argument("--force", action="store_true", help="기존 결과 파일 교체")
    p.set_defaults(func=cmd_say)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
