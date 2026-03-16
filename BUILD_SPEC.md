# 빌드 스펙 상세 (ffmpeg 템플릿)

SKILL.md의 Quick Reference 값을 기반으로 한 상세 빌드 명령어.

## 레이아웃 상수

```python
CANVAS_W = 1080
CANVAS_H = 1920
SQUARE_SIZE = 1080
SQUARE_Y = 420          # 1:1 영상 시작 Y좌표
BLACK_TOP = 420         # 상단 블랙박스 높이
BLACK_BOTTOM = 420      # 하단 블랙박스 높이
```

## 자동 장면 전환 감지 (V3 추가)

클립 매핑 전에 반드시 실행하여 전환점을 자동으로 파악한다.

### 1단계: ffmpeg scene 필터로 전환점 자동 추출

```bash
ffmpeg -i "input/영상.mp4" -vf "select='gt(scene,0.3)',showinfo" -vsync vfr -f null - 2>&1 | grep showinfo
```

출력 예시:
```
[Parsed_showinfo_1 ...] n:   0 pts:    156 pts_time:5.2    ...
[Parsed_showinfo_1 ...] n:   1 pts:    384 pts_time:12.8   ...
```

→ `pts_time` 값이 장면 전환 타임스탬프.

**Python 파싱 코드 (빌드 스크립트에 포함):**

```python
import subprocess, re

def detect_scene_changes(video_path, threshold=0.3):
    """소스 영상의 장면 전환점을 자동 감지"""
    cmd = (
        f'ffmpeg -i "{video_path}" '
        f'-vf "select=\'gt(scene,{threshold})\',showinfo" '
        f'-vsync vfr -f null - 2>&1'
    )
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    output = result.stderr  # ffmpeg는 stderr로 출력

    timestamps = []
    for line in output.split('\n'):
        if 'showinfo' in line and 'pts_time' in line:
            match = re.search(r'pts_time:\s*([\d.]+)', line)
            if match:
                timestamps.append(float(match.group(1)))

    return sorted(timestamps)

def find_safe_end(start, clip_duration, scene_changes):
    """클립 끝점이 전환점으로부터 2초 이상 안전한지 확인"""
    clip_end = start + clip_duration
    for sc in scene_changes:
        if start < sc:  # 클립 시작 이후의 전환점
            margin = sc - clip_end
            if 0 < margin < 2.0:
                return False, sc, margin  # 위험: 마진 부족
            if margin <= 0:
                return False, sc, margin  # 위험: 전환점을 넘어감
    return True, None, None  # 안전

# 사용 예시
scene_changes = detect_scene_changes("input/영상.mp4")
print(f"장면 전환점 {len(scene_changes)}개 감지: {scene_changes}")

# 각 클립 안전성 검증
for i, (src, start, max_dur, min_dur) in enumerate(CLIPS):
    est_dur = max(tts_durations[i] + 0.15, min_dur) if min_dur else tts_durations[i] + 0.15
    safe, next_sc, margin = find_safe_end(start, est_dur, scene_changes)
    if not safe:
        print(f"  ⚠️ clip_{i:02d}: 끝점 {start+est_dur:.1f}s → 전환점 {next_sc:.1f}s (마진 {margin:.1f}s)")
    else:
        print(f"  ✅ clip_{i:02d}: 안전")
```

**임계값 조정:**
- `0.3` (기본): 대부분의 명확한 장면 전환 감지
- `0.4`: 너무 많은 전환점이 나올 때 (카메라 흔들림 등)
- `0.2`: 서서히 변하는 전환(디졸브)도 감지하고 싶을 때

### 2단계: 5초 간격 프레임 추출 (시각 확인용)

```bash
# 5초 간격 프레임 추출 (30초 간격은 장면을 놓침)
ffmpeg -i "input/영상.mp4" -vf "fps=1/5" -q:v 2 "temp_frames/scan_%04d.jpg"
```

추출된 프레임 + 전환점 목록을 교차 확인할 항목:
- 텍스트 오버레이/자막/워터마크 타임스탬프
- 토킹헤드(사람 얼굴) 구간
- 장면 전환점 (자동 감지 결과 vs 실제 프레임 비교)
- 사용 가능한 클린 제품 샷 구간

## 클립 추출 (1:1 크롭 + 9:16 패딩)

모든 해상도(4K, FHD 등) 자동 대응. 원본에서 정사각형 중앙 크롭 → 1080x1080 → 1080x1920 패딩.

```bash
ffmpeg -y -ss {START} -i "{SOURCE}" -t {DURATION} \
  -vf "crop=min(iw,ih):min(iw,ih):(iw-min(iw,ih))/2:(ih-min(iw,ih))/2,\
       scale=1080:1080,setsar=1,pad=1080:1920:0:420:black" \
  -an -c:v libx264 -preset fast -crf 18 \
  "temp_frames/clip_{NN}.mp4"
```

## 마지막 프레임 자동 검증 (V3 추가)

클립 추출 직후, 각 클립의 끝 0.3초 전 프레임을 추출하여 장면 전환이나 텍스트 오버레이가 없는지 확인한다. **빌드 스크립트에 반드시 포함해야 하는 코드:**

```python
# 클립 추출 함수 내부, 모든 클립 추출 완료 후 실행
print("\n  [검증] 각 클립의 마지막 프레임 추출...")
verify_dir = os.path.join(TEMP, "verify_last_frames")
os.makedirs(verify_dir, exist_ok=True)
for i in range(len(CLIPS)):
    clip_path = os.path.join(TEMP, f"clip_{i:02d}.mp4")
    cdur = clip_durations[i]
    last_t = max(0, cdur - 0.3)
    out_img = os.path.join(verify_dir, f"clip_{i:02d}_last.jpg")
    subprocess.run(
        f'ffmpeg -y -ss {last_t} -i "{clip_path}" -frames:v 1 -q:v 2 "{out_img}"',
        shell=True, capture_output=True, text=True
    )
print(f"  → 마지막 프레임 {len(CLIPS)}개 저장: {verify_dir}/")
```

빌드 완료 후 `verify_last_frames/` 폴더의 이미지를 Read 도구로 확인한다.
문제 발견 시 해당 클립 타임스탬프를 수정하고 리빌드한다.

## 클립 연결 (concat)

**filter_complex concat 사용** (concat demuxer는 DTS 불일치로 영상 길이 오류 발생)

```bash
ffmpeg -y \
  -i temp_frames/clip_00.mp4 \
  -i temp_frames/clip_01.mp4 \
  ... \
  -i temp_frames/clip_09.mp4 \
  -filter_complex "[0:v][1:v]...[9:v]concat=n=10:v=1:a=0[outv]" \
  -map "[outv]" -c:v libx264 -preset fast -crf 18 -r 30 -pix_fmt yuv420p \
  temp_frames/concat_raw.mp4
```

## 나레이션 정렬 (문장별 adelay)

각 문장 WAV를 해당 클립 시작 시점에 배치. adelay 값 = 클립 누적 시작시간(ms).

```bash
ffmpeg -y \
  -i sent_00.wav -i sent_01.wav ... -i sent_09.wav \
  -filter_complex "\
[0]adelay=0|0[s0];\
[1]adelay={CLIP1_START_MS}|{CLIP1_START_MS}[s1];\
...
[s0][s1]...[sN]amix=inputs=N:duration=longest:normalize=0" \
  -t {TOTAL_DURATION} narration_aligned.wav
```

**주의**: `normalize=0` 필수. 없으면 볼륨이 1/N로 줄어듦.

## 오디오 믹싱 (나레이션 + BGM)

```bash
ffmpeg -y \
  -i "temp_frames/concat_raw.mp4" \
  -i "temp_frames/narration_aligned.wav" \
  -i "bgm/{BGM_FILE}" \
  -filter_complex "\
[1]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume=1.0[narr];\
[2]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume=0.10[bgm];\
[narr][bgm]amix=inputs=2:duration=first:normalize=0[aout]" \
  -map 0:v -map "[aout]" -c:v copy -c:a aac -b:a 128k \
  -t {TOTAL_DURATION} \
  temp_frames/mixed_audio.mp4
```

**주의**: amix에 `normalize=0` 필수.

## 타이틀 + 자막 오버레이

### 타이틀 drawtext (그대로 복사해서 사용)

```
drawtext=fontfile={FONT}:text='{TITLE_LINE1}':\
  fontcolor=#00CED1:fontsize=73:borderw=3:bordercolor=black:\
  x=(w-text_w)/2:y={TITLE_Y1}:\
  alpha='if(lt(t\,0.3)\,t/0.3\,1)':\
  enable='between(t,0,{TOTAL+1})'
```

**타이틀 Y좌표 계산:**

```python
# 1줄일 때
title_y = SQUARE_Y - 73 - 30  # = 317

# 2줄일 때 (줄 간격 85px)
title_y2 = SQUARE_Y - 73 - 30  # = 317 (아래줄)
title_y1 = title_y2 - 85        # = 232 (윗줄)
```

**타이틀 2줄 분할 (띄어쓰기 포함 8자 초과 시):**

```python
def split_title(text, max_chars=8):
    if len(text) <= max_chars:
        return [text]
    words = text.split(" ")
    line1, line2 = "", ""
    for word in words:
        if not line1 or len(line1 + " " + word) <= max_chars:
            line1 = (line1 + " " + word).strip()
        else:
            line2 = (line2 + " " + word).strip()
    if not line2:
        mid = len(text) // 2
        line1, line2 = text[:mid], text[mid:]
    return [line1, line2]
```

### 자막 drawtext (그대로 복사해서 사용)

```
drawtext=fontfile={FONT}:text='{SUBTITLE_TEXT}':\
  fontcolor=white:fontsize=48:borderw=3:bordercolor=black:\
  x=(w-text_w)/2:y=1370:\
  enable='between(t,{START},{END})'
```

### 자막 자연 분할

```python
import re
MAX_DISPLAY = 12  # 구두점(?,!,.,~) 제외 최대 글자수

def display_len(text):
    return len(re.sub(r'[?,!.~…]', '', text))

def natural_split(text):
    if display_len(text) <= MAX_DISPLAY:
        return [text]
    # 1순위: 쉼표에서 분할
    comma_idx = text.find(',')
    if comma_idx > 0:
        p1 = text[:comma_idx + 1].strip()
        p2 = text[comma_idx + 1:].strip()
        if p2:  # 쉼표 뒤에 내용이 있을 때만
            return natural_split(p1) + natural_split(p2)
    # 2순위: 단어 경계에서 균형 분할
    words = text.split(' ')
    best, best_score = None, float('inf')
    for i in range(1, len(words)):
        p1, p2 = ' '.join(words[:i]), ' '.join(words[i:])
        l1, l2 = display_len(p1), display_len(p2)
        if l1 <= MAX_DISPLAY and l2 <= MAX_DISPLAY:
            if abs(l1 - l2) < best_score:
                best_score = abs(l1 - l2)
                best = (p1, p2)
    if best:
        return [best[0], best[1]]
    # 3순위: 앞에서부터 한도 내로 자르기
    chunks, current = [], ""
    for word in words:
        test = (current + " " + word).strip() if current else word
        if display_len(test) <= MAX_DISPLAY:
            current = test
        else:
            if current: chunks.append(current)
            current = word
    if current: chunks.append(current)
    return chunks
```

## 폰트 선택

```bash
# 우선순위대로 탐색
ls ~/Library/Fonts/ | grep -iE "nanum|gmarket|pretendard|spoqa"
ls /System/Library/Fonts/ | grep -i gothic
```

우선순위: GmarketSansTTFBold > NanumSquareEB > AppleSDGothicNeo

## 출력 파일명

```python
import os, glob

base_name = os.path.basename(BASE)  # 프로젝트 폴더명
existing = glob.glob(f"output/{base_name}*.mp4")

if not existing:
    output_name = f"{base_name}.mp4"
elif 주제_동일:
    output_name = f"{base_name}.mp4"  # 덮어쓰기
else:
    # 다른 주제 → 다음 버전 번호 자동 부여
    versions = [f for f in existing if "_v" in f]
    next_v = len(versions) + 2  # v2부터 시작
    output_name = f"{base_name}_v{next_v}.mp4"
```

## 결과 검증

```bash
ffprobe -v quiet -show_entries format=duration,size \
  -show_entries stream=width,height,codec_name \
  -of json "output/{OUTPUT_NAME}"
```

검증 항목:
- 해상도: 1080x1920
- 오디오 포함
- 길이: 목표 +-2초
