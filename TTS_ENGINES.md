# TTS 엔진 상세 코드

## Typecast TTS (고품질, 추천)

타입캐스트 API를 사용한 고품질 한국어 TTS. 문장 단위로 개별 생성한다.

```python
import requests, time, os, json

API_KEY = "__plt8innDX3PQkg6nnoiaKcJoRFr7svYsfzKA2VKfUQ6"
VOICE_ID = "tc_62e8f21e979b3860fe2f6a24"  # Hyelee
MODEL = "ssfm-v30"
BASE_URL = "https://api.typecast.ai"
HEADERS = {"X-API-KEY": API_KEY, "Content-Type": "application/json"}

def generate_typecast_tts(text, index, output_dir):
    """문장 1개의 TTS를 생성하여 wav로 저장"""
    payload = {
        "text": text,
        "voice_id": VOICE_ID,
        "model": MODEL,
        "lang": "ko-kr",
        "emotion_tone_preset": "normal",
        "speed_x": 1.1,
    }
    resp = requests.post(f"{BASE_URL}/v1/text-to-speech", headers=HEADERS, json=payload)
    out_path = os.path.join(output_dir, f"sent_{index:02d}.wav")

    content_type = resp.headers.get('Content-Type', '')
    if 'audio' in content_type or 'octet-stream' in content_type:
        with open(out_path, 'wb') as f:
            f.write(resp.content)
    else:
        result = resp.json()
        speak_url = result.get('result', {}).get('speak_v2_url')
        if speak_url:
            for _ in range(30):
                time.sleep(2)
                poll = requests.get(speak_url, headers=HEADERS)
                if poll.status_code == 200:
                    data = poll.json()
                    if data.get('result', {}).get('status') == 'done':
                        audio_url = data['result'].get('audio_download_url') or data['result'].get('audio_url')
                        with open(out_path, 'wb') as f:
                            f.write(requests.get(audio_url).content)
                        break
    return out_path

# 전체 문장 생성
for i, sentence in enumerate(sentences):
    path = generate_typecast_tts(sentence, i, "temp_frames")
    time.sleep(0.3)  # API rate limit
```

### Typecast 주의사항

- 문장 단위로 개별 호출 (전체 텍스트 한번에 X)
- `speed_x`: 1.0~1.2 조절 가능
- API 호출 간 0.3초 간격 유지
- 응답이 audio/wav 직접 또는 폴링 방식 모두 처리

## Edge TTS (빠름)

설치: `pip3 install edge-tts`

```python
import asyncio
import edge_tts

async def generate_tts():
    voice = 'ko-KR-InJoonNeural'  # 한국어 남성
    # 'ko-KR-SunHiNeural' (여성), 'en-US-GuyNeural' (영어 남성)
    text = "나레이션 대본 내용"
    rate = '+20%'

    communicate = edge_tts.Communicate(text, voice, rate=rate)
    sentences = []
    with open('temp_frames/narration.mp3', 'wb') as f:
        async for chunk in communicate.stream():
            if chunk['type'] == 'audio':
                f.write(chunk['data'])
            elif chunk['type'] == 'SentenceBoundary':
                sentences.append({
                    'text': chunk['text'],
                    'offset': chunk['offset'] / 10_000_000,
                    'duration': chunk['duration'] / 10_000_000,
                })
    return sentences

asyncio.run(generate_tts())
```

## Qwen3-TTS (Apple Silicon MPS)

설치: `pip3 install qwen-tts`

### 핵심: 워밍업 접두어 방식 (onset artifact 제거)

Qwen3-TTS vocoder는 문장 시작 시 5~50ms의 잡음(onset artifact)을 생성한다.
**"음. " 워밍업 접두어**로 반드시 생성해야 한다.

```python
import torch
import numpy as np
import soundfile as sf
from qwen_tts import Qwen3TTSModel

torch.manual_seed(42)
if torch.backends.mps.is_available():
    torch.mps.manual_seed(42)

model = Qwen3TTSModel.from_pretrained(
    "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
    device_map="mps", dtype=torch.float32,
)

# 워밍업 접두어 붙여서 생성
warmup_text = "음. " + "실제 나레이션 문장"
wavs, sr = model.generate_custom_voice(
    text=warmup_text,
    language="Korean",
    speaker="Sohee",
    instruct="반드시 한국어 발음으로만 읽어주세요. 외래어도 한국식으로 발음하세요",
)
wav = extract_sentence_from_warmup(wavs[0], sr)
```

### 워밍업 추출 함수

```python
def extract_sentence_from_warmup(wav, sr):
    """'음. [문장]'에서 실제 문장만 추출"""
    abs_wav = np.abs(wav)
    window = int(sr * 0.02)
    step = window // 2
    energies = []
    for i in range(0, len(abs_wav) - window, step):
        energies.append((i, np.mean(abs_wav[i:i + window])))

    first_speech = False
    pause_pos = 0
    for pos, eng in energies:
        t_ms = pos / sr * 1000
        if eng > 0.03 and not first_speech:
            first_speech = True
        elif eng < 0.01 and first_speech and t_ms > 200:
            pause_pos = pos
            break
    else:
        pause_pos = int(sr * 0.5)

    sentence_start = pause_pos
    for pos, eng in energies:
        if pos > pause_pos and eng > 0.02:
            sentence_start = max(0, pos - int(sr * 0.005))
            break
    return wav[sentence_start:]
```

### 끝부분 트리밍 (부드럽게만)

```python
def trim_trailing_silence(wav, sr, threshold=0.005):
    abs_wav = np.abs(wav)
    window = int(sr * 0.02)
    end = len(abs_wav)
    for i in range(len(abs_wav) - window, 0, -window // 2):
        if np.mean(abs_wav[i:i + window]) > threshold:
            end = min(len(abs_wav), i + window + int(sr * 0.1))
            break
    if end < len(abs_wav) * 0.7:
        return wav
    return wav[:end]
```

### 페이드 인/아웃

```python
def apply_fade(wav, sr, fade_in_ms=15, fade_out_ms=10):
    wav = wav.copy()
    fi = int(sr * fade_in_ms / 1000)
    fo = int(sr * fade_out_ms / 1000)
    if len(wav) > fi: wav[:fi] *= np.linspace(0, 1, fi)
    if len(wav) > fo: wav[-fo:] *= np.linspace(1, 0, fo)
    return wav
```

### 속도 조절

```bash
ffmpeg -y -i "sent_00.wav" -filter:a "atempo={SPEED}" "sent_00_fast.wav"
```

### Qwen TTS 주의사항

- **onset artifact**: 직접 생성하면 반드시 잡음 발생 → 워밍업 접두어 필수
- **끝부분**: threshold=0.005로 부드럽게만 트림. 공격적 트림 금지
- **한국어 발음**: `instruct="반드시 한국어 발음으로만 읽어주세요. 외래어도 한국식으로 발음하세요"` 절대 변경 금지
- **효과 없는 방법들** (사용하지 말 것):
  - trim_silence threshold 조절 → 잡음이 음성과 겹치면 분리 불가
  - noisereduce 스펙트럼 노이즈 제거 → 전체 음량 크게 감소
  - sustained speech detection → adjacent artifact에서 무력

## TTS-클립 타이밍 동기화

### 동적 클립 길이 계산

```python
def calculate_dynamic_clips(config, sentence_durations):
    buffer = config.get("clip_buffer", 0.15)
    clips = config["clips"]
    clip_durations, clip_starts = [], []
    t = 0.0
    for i, dur in enumerate(sentence_durations):
        source_max = clips[i]["end"] - clips[i]["start"]
        actual_dur = min(dur + buffer, source_max)
        clip_durations.append(round(actual_dur, 2))
        clip_starts.append(round(t, 2))
        t += actual_dur
    return clip_durations, clip_starts, round(t, 2)
```

### Qwen TTS 파이프라인 순서

```
1. TTS 생성 (워밍업 → 추출 → 트림 → 페이드 → sent_XX.wav)
2. 속도 조절 (atempo → sent_XX_fast.wav)
3. 동적 클립 길이 계산 (TTS 듀레이션 + 0.15s buffer)
4. 나레이션 정렬 (클립 시작에 맞춰 배치 → narration_aligned.wav)
5. 클립 추출 → 연결 → 오디오 믹싱 → 자막/타이틀 → 최종 출력
```

이 순서를 바꾸면 TTS-영상 타이밍이 어긋난다. TTS 먼저 생성 후 클립 길이를 결정한다.
