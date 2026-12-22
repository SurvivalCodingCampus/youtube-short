# youtube-short

주제나 대본 하나로 IT 설명 쇼츠(9:16, 60초 안팎)를 만드는 Claude Code 스킬 모음입니다.
음성 합성, 자막, 화면 렌더링을 모두 맥에서 처리하므로 유료 API 비용이 들지 않습니다.

| 스킬 | 하는 일 |
|---|---|
| [`voice-clone`](.agents/skills/voice-clone/SKILL.md) | 10초 안팎의 녹음으로 목소리를 등록하고, 문장을 그 목소리의 WAV로 생성 |
| [`shorts-creator`](.agents/skills/shorts-creator/SKILL.md) | 대본부터 음성, SRT, 화면, MP4까지 쇼츠 전체 제작 |

## 제작 순서

```text
대본 → 음성 → 타이밍·SRT → 화면 → 검사 → 프리뷰·MP4
```

1. **목소리 등록** (처음 한 번): 잡음 없는 녹음에서 5~20초를 골라 `voice-clone`에 등록합니다.
2. **대본 작성**: `script.txt`에 한 줄을 한 장면으로 적고 `|`로 자막을 나눕니다. 읽는 말과 자막이 다르면 `도커 런=>docker run`처럼 적습니다. 제작 전 사람이 확인하는 단계입니다.
3. **음성 생성**: Qwen3-TTS로 줄마다 합성합니다. Whisper로 다시 받아써 대사와 비교하고, 많이 어긋난 줄은 자동으로 다시 만듭니다.
4. **타이밍과 SRT**: 실제 음성 길이와 단어 시각으로 `timeline.json`을 만들고, 여기서 `captions.srt`를 뽑습니다.
5. **화면 제작**: `template.html`에 HTML, SVG, GSAP으로 장면을 그립니다. 시간은 숫자 대신 `@{3:상자}`(3번 줄에서 "상자"를 말할 때)처럼 말에 연결해, 음성이 바뀌어도 다시 맞춰집니다.
6. **검사**: HyperFrames로 오류, 글자 대비, 쇼츠 안전 영역을 확인하고 장면별 캡처를 눈으로 봅니다.
7. **프리뷰와 출력**: 브라우저에서 확인한 뒤 1080×1920, 30fps MP4로 렌더링합니다.

### 이렇게 정한 이유

- **AI 이미지 대신 HTML과 SVG**: 코드와 한글이 깨지지 않고 비용이 들지 않습니다.
- **SRT 대신 JSON이 기준**: SRT에는 장면과 화면 정보를 담기 어려워, JSON에서 SRT를 만듭니다.
- **노코드 툴 대신 로컬 스크립트**: 필요한 단계만 다시 실행할 수 있습니다.

## 준비

Apple Silicon 맥, Node.js 22.19 이상, Google Chrome이 필요합니다.

```bash
brew install ffmpeg whisper-cpp uv

# 음성 합성 (첫 실행 때 수 GB의 모델을 내려받습니다)
uv venv ~/.venvs/mlx-audio --python 3.12
uv pip install -p ~/.venvs/mlx-audio "mlx-audio==0.6.6"

# 음성 인식 모델
mkdir -p ~/.cache/whisper
curl -L -o ~/.cache/whisper/ggml-large-v3-turbo-q5_0.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin
export WHISPER_MODEL=~/.cache/whisper/ggml-large-v3-turbo-q5_0.bin
```

목소리를 등록합니다. 기본 목소리 이름은 `junsuk`이고, 다른 이름을 쓰면 `voice` 단계에 `--voice <이름>`을 붙입니다.

```bash
~/.venvs/mlx-audio/bin/python .agents/skills/voice-clone/scripts/voice.py \
  register --name junsuk --audio my_voice.m4a --start 0 --duration 10
```

## 사용법

이 폴더에서 Claude Code를 열고 말하면 됩니다.

```text
/shorts-creator Git rebase와 merge 차이
```

단계별로 직접 실행할 수도 있습니다.

```bash
SC=.agents/skills/shorts-creator/scripts/shorts.py
python3 $SC new videos/git --title "rebase와 merge"
# videos/git/script.txt 작성
python3 $SC voice videos/git
# videos/git/template.html 작성
python3 $SC build videos/git
python3 $SC verify videos/git
python3 $SC preview videos/git
python3 $SC render videos/git
```

완성 예제는 [`examples/docker`](.agents/skills/shorts-creator/examples/docker)에 있습니다.

## 주의

- 본인 목소리이거나 당사자의 동의를 받은 녹음만 등록하세요.
- 목소리 데이터는 `~/.local/share/voice-clone/`에, 결과물은 `videos/`에 저장되며 저장소에는 포함하지 않습니다.
- 포함된 폰트(Noto Sans KR, JetBrains Mono Nerd Font)는 SIL Open Font License 1.1을 따릅니다. GSAP은 저장소에 넣지 않고 첫 실행 때 내려받으며 [GSAP 라이선스](https://gsap.com/standard-license)를 따릅니다.
