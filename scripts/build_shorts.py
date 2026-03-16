#!/usr/bin/env python3
"""
YouTube Shorts 9:16 Builder v4
- 워밍업 접두어 방식 TTS (onset artifact 제거)
- 동적 클립 길이 (TTS 기반)
- TTS-클립 타이밍 정확 동기화
- 다중 소스 영상 지원
- TTS 캐싱

Usage:
    python build_shorts.py config.json

config.json 예시:
{
    "base_dir": "/path/to/project",
    "output": "output/shorts_final.mp4",
    "bgm": "bgm/music.mp3",
    "font_title": "/path/to/bold_font.ttf",
    "font_sub": "/path/to/sub_font.ttf",
    "title_text": "타이틀 텍스트",
    "title_color": "#00CED1",
    "tts_engine": "qwen",
    "tts_speed": 1.25,
    "clip_buffer": 0.5,
    "bgm_volume": 0.15,
    "target_width": 1080,
    "target_height": 1920,
    "square_size": 1080,
    "narration_sentences": ["문장1", "문장2"],
    "clips": [
        {"source": "input/영상1.mp4", "start": 0, "end": 6},
        {"source": "input/영상2.mp4", "start": 3, "end": 13}
    ]
}
"""

import subprocess
import os
import sys
import json
import re


def run(cmd, desc=""):
    print(f"  -> {desc}")
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  ERROR: {result.stderr[:500]}")
        raise RuntimeError(result.stderr[:500])
    return result


def get_duration(filepath):
    probe = subprocess.run(
        f'ffprobe -v quiet -print_format json -show_format "{filepath}"',
        shell=True, capture_output=True, text=True
    )
    return float(json.loads(probe.stdout)["format"]["duration"])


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
        line1 = text[:mid]
        line2 = text[mid:]
    return [line1, line2]


def split_subtitle_natural(timings):
    """TTS 타이밍을 기반으로 자연스러운 한국어 구문 단위 자막 분할"""
    MAX_DISPLAY = 12

    def display_len(text):
        return len(re.sub(r'[?,!.~…·\'""]', '', text))

    def natural_split(text):
        if display_len(text) <= MAX_DISPLAY:
            return [text]
        comma_idx = text.find(',')
        if comma_idx > 0:
            p1 = text[:comma_idx + 1].strip()
            p2 = text[comma_idx + 1:].strip()
            if p2:
                return natural_split(p1) + natural_split(p2)
        words = text.split(' ')
        if len(words) <= 1:
            return [text]
        best = None
        best_score = float('inf')
        for i in range(1, len(words)):
            p1 = ' '.join(words[:i])
            p2 = ' '.join(words[i:])
            l1, l2 = display_len(p1), display_len(p2)
            if l1 <= MAX_DISPLAY and l2 <= MAX_DISPLAY:
                score = abs(l1 - l2)
                if score < best_score:
                    best_score = score
                    best = (p1, p2)
        if best:
            return [best[0], best[1]]
        chunks = []
        current = ""
        for word in words:
            test = (current + " " + word).strip() if current else word
            if display_len(test) <= MAX_DISPLAY:
                current = test
            else:
                if current:
                    chunks.append(current)
                current = word
        if current:
            chunks.append(current)
        return chunks

    subs = []
    for t in timings:
        text = t["text"].rstrip(".")
        start = t["offset"]
        end = t["end"]
        duration = end - start
        chunks = natural_split(text)
        chunk_dur = duration / len(chunks) if chunks else duration
        for i, chunk in enumerate(chunks):
            cs = round(start + i * chunk_dur, 2)
            ce = round(start + (i + 1) * chunk_dur, 2)
            subs.append((cs, ce, chunk))
    return subs


# ── Qwen3-TTS 오디오 전처리 ──

def extract_sentence_from_warmup(wav, sr):
    """
    '음. [문장]' 형태의 TTS 출력에서 실제 문장 부분만 추출.
    '음.' 이후 무음 구간을 찾고, 그 다음 음성 시작점부터 추출.
    """
    import numpy as np
    abs_wav = np.abs(wav)
    window = int(sr * 0.02)  # 20ms 윈도우
    step = window // 2

    energies = []
    for i in range(0, len(abs_wav) - window, step):
        energies.append((i, np.mean(abs_wav[i:i + window])))

    # '음' 이후 무음 구간 찾기
    first_speech = False
    pause_found = False
    pause_pos = 0

    for pos, eng in energies:
        t_ms = pos / sr * 1000
        if eng > 0.03 and not first_speech:
            first_speech = True
        elif eng < 0.01 and first_speech and t_ms > 200:
            pause_pos = pos
            pause_found = True
            break

    if not pause_found:
        pause_pos = int(sr * 0.5)

    # 무음 이후 실제 문장 시작점
    sentence_start = pause_pos
    for pos, eng in energies:
        if pos > pause_pos and eng > 0.02:
            sentence_start = max(0, pos - int(sr * 0.005))
            break

    return wav[sentence_start:]


def trim_trailing_silence(wav, sr, threshold=0.005):
    """
    끝부분 무음만 제거 (시작은 건드리지 않음).
    threshold를 매우 낮게 설정하여 부드러운 음성 끝부분은 보존.
    """
    import numpy as np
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


def apply_fade(wav, sr, fade_in_ms=15, fade_out_ms=10):
    """부드러운 페이드 인/아웃"""
    import numpy as np
    fade_in_samples = int(sr * fade_in_ms / 1000)
    fade_out_samples = int(sr * fade_out_ms / 1000)
    wav = wav.copy()
    if len(wav) > fade_in_samples:
        wav[:fade_in_samples] *= np.linspace(0, 1, fade_in_samples)
    if len(wav) > fade_out_samples:
        wav[-fade_out_samples:] *= np.linspace(1, 0, fade_out_samples)
    return wav


# ── TTS 엔진: edge-tts ──

def generate_tts_edge(config):
    """edge-tts로 나레이션 생성 (빠르고 가벼움)"""
    print("\n[TTS] edge-tts 나레이션 생성...")
    import asyncio
    try:
        import edge_tts
    except ImportError:
        run("pip3 install edge-tts", "edge-tts 설치")
        import edge_tts

    sentences = config["narration_sentences"]
    text = " ".join(sentences)
    temp = config["temp_dir"]

    async def _generate():
        voice = "ko-KR-InJoonNeural"
        communicate = edge_tts.Communicate(text, voice, rate="+20%")
        sent_timings = []
        with open(f"{temp}/narration.mp3", "wb") as f:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    f.write(chunk["data"])
                elif chunk["type"] == "SentenceBoundary":
                    sent_timings.append({
                        "text": chunk["text"],
                        "offset": chunk["offset"] / 10_000_000,
                        "duration": chunk["duration"] / 10_000_000,
                        "end": (chunk["offset"] + chunk["duration"]) / 10_000_000,
                    })
        return sent_timings

    timings = asyncio.run(_generate())
    narration_path = f"{temp}/narration.mp3"

    for t in timings:
        print(f"  {t['offset']:.2f}s - {t['end']:.2f}s: {t['text']}")

    return narration_path, timings


# ── TTS 엔진: Qwen3-TTS (워밍업 접두어 방식) ──

def generate_tts_qwen(config):
    """
    Qwen3-TTS 워밍업 접두어 방식 - onset artifact 완전 제거

    원리: '음. [문장]'으로 생성하면 vocoder가 '음.'에서 안정화된 후
    실제 문장을 생성하므로, onset artifact가 더미 부분에만 발생.
    """
    print("\n[TTS] Qwen3-TTS 나레이션 생성 (워밍업 방식)...")
    import torch
    import soundfile as sf
    import numpy as np
    from qwen_tts import Qwen3TTSModel

    torch.manual_seed(42)
    if hasattr(torch.backends, 'mps') and torch.backends.mps.is_available():
        torch.mps.manual_seed(42)

    print("  모델 로딩 중...")
    model = Qwen3TTSModel.from_pretrained(
        "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
        device_map="mps",
        dtype=torch.float32,
    )

    sentences = config["narration_sentences"]
    temp = config["temp_dir"]
    raw_timings = []
    # 경고: 이 instruct를 변경하면 중국어 억양이 발생함
    instruct = "반드시 한국어 발음으로만 읽어주세요. 외래어도 한국식으로 발음하세요"
    warmup_prefix = "음. "

    for i, sent in enumerate(sentences):
        print(f"  [{i+1}/{len(sentences)}] \"{sent}\"")

        # 워밍업 접두어 붙여서 생성
        warmup_text = warmup_prefix + sent
        wavs, sr = model.generate_custom_voice(
            text=warmup_text,
            language="Korean",
            speaker="Sohee",
            instruct=instruct,
        )

        # 워밍업 부분 제거 → 실제 문장만 추출
        raw_wav = wavs[0]
        wav = extract_sentence_from_warmup(raw_wav, sr)

        # 끝부분만 부드럽게 트림 (시작은 워밍업이 처리했으므로 건드리지 않음)
        wav = trim_trailing_silence(wav, sr)
        # 부드러운 페이드
        wav = apply_fade(wav, sr)

        duration = len(wav) / sr
        sent_path = f"{temp}/sent_{i:02d}.wav"
        sf.write(sent_path, wav, sr)

        raw_timings.append({
            "text": sent,
            "duration": round(duration, 2),
        })
        print(f"    → {duration:.2f}s (워밍업 제거 완료)")

    with open(f"{temp}/timings_raw.json", "w", encoding="utf-8") as f:
        json.dump(raw_timings, f, ensure_ascii=False, indent=2)

    return raw_timings


# ── 문장별 속도 조절 ──

def speed_up_sentences(config):
    """각 문장 WAV에 atempo 적용, 최종 듀레이션 반환"""
    import soundfile as sf
    temp = config["temp_dir"]
    tts_speed = config.get("tts_speed", 1.0)
    sentences = config["narration_sentences"]

    with open(f"{temp}/timings_raw.json", "r", encoding="utf-8") as f:
        raw_timings = json.load(f)

    print(f"\n[속도 조절] {tts_speed}x 적용...")
    final_durations = []

    for i in range(len(sentences)):
        sent_path = f"{temp}/sent_{i:02d}.wav"
        sent_fast_path = f"{temp}/sent_{i:02d}_fast.wav"

        if tts_speed > 1.0:
            run(
                f'ffmpeg -y -i "{sent_path}" -filter:a "atempo={tts_speed}" "{sent_fast_path}"',
                f"문장 {i+1} → {tts_speed}x"
            )
            wav, sr = sf.read(sent_fast_path)
        else:
            wav, sr = sf.read(sent_path)
            sf.write(sent_fast_path, wav, sr)

        dur = len(wav) / sr
        final_durations.append(round(dur, 2))
        print(f"    문장 {i+1}: {raw_timings[i]['duration']:.2f}s → {dur:.2f}s")

    return final_durations


# ── 동적 클립 길이 계산 ──

def calculate_dynamic_clips(config, sentence_durations):
    """TTS 듀레이션 기반으로 클립 길이 결정, 클립 시작 시점 계산"""
    buffer = config.get("clip_buffer", 0.5)
    clips = config["clips"]

    clip_durations = []
    clip_starts = []
    t = 0.0

    print(f"\n[클립 타이밍] buffer={buffer}s")
    for i, dur in enumerate(sentence_durations):
        if i >= len(clips):
            break
        source_max = clips[i]["end"] - clips[i]["start"]
        actual_dur = min(dur + buffer, source_max)
        clip_durations.append(round(actual_dur, 2))
        clip_starts.append(round(t, 2))
        print(f"  클립 {i+1}: TTS {dur:.2f}s + buf → 클립 {actual_dur:.2f}s (시작 {t:.2f}s)")
        t += actual_dur

    total_dur = round(t, 2)
    print(f"  총 영상 길이: {total_dur:.1f}s")
    return clip_durations, clip_starts, total_dur


# ── 정렬된 나레이션 빌드 ──

def build_aligned_narration(config, clip_starts, total_dur):
    """문장별 WAV를 클립 시작에 맞춰 배치"""
    import soundfile as sf
    import numpy as np

    temp = config["temp_dir"]
    sentences = config["narration_sentences"]

    print(f"\n[나레이션 정렬]")

    wav0, sr = sf.read(f"{temp}/sent_00_fast.wav")
    total_samples = int(total_dur * sr) + sr
    aligned = np.zeros(total_samples)
    aligned_timings = []

    for i in range(len(sentences)):
        if i >= len(clip_starts):
            break
        fast_path = f"{temp}/sent_{i:02d}_fast.wav"
        wav, _ = sf.read(fast_path)
        sent_dur = len(wav) / sr

        offset = clip_starts[i] + 0.15
        start_sample = int(offset * sr)
        end_sample = start_sample + len(wav)

        if end_sample <= len(aligned):
            aligned[start_sample:end_sample] += wav
        else:
            avail = len(aligned) - start_sample
            if avail > 0:
                aligned[start_sample:start_sample + avail] += wav[:avail]
            sent_dur = avail / sr

        aligned_timings.append({
            "text": sentences[i],
            "offset": round(offset, 2),
            "duration": round(sent_dur, 2),
            "end": round(offset + sent_dur, 2),
        })
        print(f"  문장 {i+1}: {offset:.2f}s-{offset+sent_dur:.2f}s \"{sentences[i]}\"")

    aligned = aligned[:int(total_dur * sr)]

    aligned_wav_path = f"{temp}/narration_aligned.wav"
    mp3_path = f"{temp}/narration.mp3"
    sf.write(aligned_wav_path, aligned, sr)

    run(
        f'ffmpeg -y -i "{aligned_wav_path}" -codec:a libmp3lame -b:a 192k "{mp3_path}"',
        "나레이션 → MP3"
    )

    return mp3_path, aligned_timings


# ── 영상 빌드 스텝 ──

def step1_cut_clips(config, clip_durations):
    """동적 길이로 다중 소스 클립 추출"""
    print("\n[1/5] 하이라이트 클립 추출...")
    base = config["base_dir"]
    temp = config["temp_dir"]
    w = config.get("target_width", 1080)
    h = config.get("target_height", 1920)
    sq = config.get("square_size", 1080)
    sq_y = (h - sq) // 2

    clip_files = []
    for i, clip in enumerate(config["clips"]):
        if i >= len(clip_durations):
            break
        source = os.path.join(base, clip["source"])
        start = clip["start"]
        duration = clip_durations[i]
        out = f"{temp}/clip_{i:02d}.mp4"
        clip_files.append(out)

        vf = (
            f"crop=min(iw\\,ih):min(iw\\,ih):(iw-min(iw\\,ih))/2:(ih-min(iw\\,ih))/2,"
            f"scale={sq}:{sq},"
            f"pad={w}:{h}:0:{sq_y}:black"
        )
        run(
            f'ffmpeg -y -ss {start} -i "{source}" -t {duration} '
            f'-map 0:v:0 '
            f'-vf "{vf}" '
            f'-c:v libx264 -preset fast -crf 18 '
            f'-r 30 -an "{out}"',
            f"Clip {i+1}: {os.path.basename(clip['source'])} [{start}s+{duration:.1f}s]"
        )
    return clip_files


def step2_concat_clips(config, clip_files):
    print("\n[2/5] 클립 연결...")
    temp = config["temp_dir"]
    concat_list = f"{temp}/concat_list.txt"
    with open(concat_list, "w") as f:
        for clip in clip_files:
            f.write(f"file '{clip}'\n")

    concat_out = f"{temp}/concat_raw.mp4"
    run(
        f'ffmpeg -y -f concat -safe 0 -i "{concat_list}" '
        f'-c:v libx264 -preset fast -crf 18 "{concat_out}"',
        "클립 연결 중..."
    )
    return concat_out


def step3_add_audio(config, video_file, narration_path):
    print("\n[3/5] 나레이션 + BGM 믹싱...")
    temp = config["temp_dir"]
    audio_out = f"{temp}/mixed_audio.mp4"
    vid_duration = get_duration(video_file)

    has_narration = narration_path and os.path.exists(narration_path)
    has_bgm = config.get("bgm") and os.path.exists(config["bgm"])
    bgm_vol = config.get("bgm_volume", 0.15)

    if has_narration and has_bgm:
        run(
            f'ffmpeg -y -i "{video_file}" -i "{narration_path}" -i "{config["bgm"]}" '
            f'-filter_complex "'
            f'[1:a]volume=1.0[narr];'
            f'[2:a]atrim=0:{vid_duration},volume={bgm_vol}[bgm];'
            f'[narr][bgm]amix=inputs=2:duration=first:dropout_transition=2[aout]'
            f'" '
            f'-map 0:v -map "[aout]" -c:v copy -c:a aac -b:a 192k '
            f'-shortest "{audio_out}"',
            "나레이션 + BGM 합성 중..."
        )
    elif has_narration:
        run(
            f'ffmpeg -y -i "{video_file}" -i "{narration_path}" '
            f'-map 0:v -map 1:a -c:v copy -c:a aac -b:a 192k '
            f'-shortest "{audio_out}"',
            "나레이션 합성 중..."
        )
    elif has_bgm:
        run(
            f'ffmpeg -y -i "{video_file}" -i "{config["bgm"]}" '
            f'-filter_complex "[1:a]atrim=0:{vid_duration},volume={bgm_vol}[bgm]" '
            f'-map 0:v -map "[bgm]" -c:v copy -c:a aac -b:a 192k '
            f'-shortest "{audio_out}"',
            "BGM 합성 중..."
        )
    else:
        return video_file

    return audio_out


def step4_add_subtitles_and_title(config, video_file, subtitles):
    print("\n[4/5] 자막 + 타이틀 합성...")
    sq = config.get("square_size", 1080)
    h = config.get("target_height", 1920)
    sq_y = (h - sq) // 2
    font_title = config.get("font_title", "")
    font_sub = config.get("font_sub", "")
    title_text = config.get("title_text", "")
    title_color = config.get("title_color", "#00CED1")

    sub_y = sq_y + sq - 130
    sub_filters = []
    for start, end, text in subtitles:
        escaped = text.replace("'", "'\\''").replace(",", "\\,").replace(":", "\\:")
        sub_filters.append(
            f"drawtext=fontfile='{font_sub}':text='{escaped}':"
            f"fontsize=48:fontcolor=white:borderw=3:bordercolor=black:"
            f"x=(w-text_w)/2:y={sub_y}:"
            f"enable='between(t,{start},{end})'"
        )

    title_filters = []
    if title_text and font_title:
        title_lines = split_title(title_text, max_chars=8)
        title_fontsize = 73
        title_line_gap = 85
        for j, line in enumerate(title_lines):
            escaped = line.replace("'", "'\\''").replace(",", "\\,").replace(":", "\\:")
            if len(title_lines) == 1:
                ty = sq_y - title_fontsize - 30
            else:
                base_y = sq_y - (len(title_lines) * title_line_gap) - 10
                ty = base_y + (j * title_line_gap)
            title_filters.append(
                f"drawtext=fontfile='{font_title}':text='{escaped}':"
                f"fontsize={title_fontsize}:fontcolor={title_color}:borderw=3:bordercolor=black:"
                f"x=(w-text_w)/2:y={ty}:"
                f"enable='between(t,0,15)':"
                f"alpha='if(lt(t,0.3),t/0.3,1)'"
            )

    all_filters = title_filters + sub_filters
    if not all_filters:
        return video_file

    filter_str = ",".join(all_filters)
    output = config["output"]
    run(
        f'ffmpeg -y -i "{video_file}" '
        f'-vf "{filter_str}" '
        f'-c:v libx264 -preset fast -crf 18 -c:a copy "{output}"',
        "타이틀 + 자막 렌더링 중..."
    )
    return output


def step5_verify(output_file, config):
    print("\n[5/5] 결과물 검증...")
    probe = subprocess.run(
        f'ffprobe -v quiet -print_format json -show_format -show_streams "{output_file}"',
        shell=True, capture_output=True, text=True
    )
    info = json.loads(probe.stdout)
    duration = float(info["format"]["duration"])
    video_stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    w, h = video_stream["width"], video_stream["height"]
    size_mb = os.path.getsize(output_file) / (1024 * 1024)

    temp = config["temp_dir"]
    subprocess.run(
        f'ffmpeg -y -i "{output_file}" -vf "fps=0.33" -q:v 2 "{temp}/preview_%02d.jpg"',
        shell=True, capture_output=True, text=True
    )

    print(f"\n{'='*50}")
    print(f"  완성!")
    print(f"  파일: {output_file}")
    print(f"  해상도: {w}x{h} (9:16)")
    print(f"  길이: {duration:.1f}초")
    print(f"  크기: {size_mb:.1f}MB")
    print(f"{'='*50}")
    return {"width": w, "height": h, "duration": duration, "size_mb": size_mb}


def main():
    config_path = sys.argv[1] if len(sys.argv) > 1 else "config.json"
    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    base = config["base_dir"]
    config["output"] = os.path.join(base, config["output"])
    config["temp_dir"] = os.path.join(base, "temp_frames")

    if config.get("bgm"):
        config["bgm"] = os.path.join(base, config["bgm"])

    os.makedirs(config["temp_dir"], exist_ok=True)
    os.makedirs(os.path.dirname(config["output"]), exist_ok=True)

    tts_engine = config.get("tts_engine", "edge")
    tts_speed = config.get("tts_speed", 1.0)
    temp = config["temp_dir"]
    print("=" * 50)
    print(f"  YouTube Shorts v4 (TTS: {tts_engine}, 속도: {tts_speed}x)")
    print("=" * 50)

    if tts_engine == "qwen":
        # Qwen TTS 파이프라인: TTS → 속도조절 → 동적클립 → 정렬
        raw_timings_path = f"{temp}/timings_raw.json"
        if os.path.exists(f"{temp}/sent_00.wav") and os.path.exists(raw_timings_path):
            print("\n  기존 TTS 오디오 재사용...")
        else:
            generate_tts_qwen(config)

        sentence_durations = speed_up_sentences(config)
        clip_durations, clip_starts, total_dur = calculate_dynamic_clips(config, sentence_durations)
        narration_path, timings = build_aligned_narration(config, clip_starts, total_dur)

        subtitles = split_subtitle_natural(timings)
        print(f"\n  자막 {len(subtitles)}개:")
        for s, e, t in subtitles:
            print(f"    {s:.2f}-{e:.2f}s: \"{t}\"")

        clips = step1_cut_clips(config, clip_durations)
        concat = step2_concat_clips(config, clips)
        with_audio = step3_add_audio(config, concat, narration_path)
        final = step4_add_subtitles_and_title(config, with_audio, subtitles)
        result = step5_verify(final, config)

    else:
        # edge-tts 파이프라인
        narration_path, timings = generate_tts_edge(config)
        subtitles = split_subtitle_natural(timings)
        print(f"\n  자막 {len(subtitles)}개:")
        for s, e, t in subtitles:
            print(f"    {s:.2f}-{e:.2f}s: \"{t}\"")

        # edge-tts는 고정 클립 길이 사용
        clips_cfg = config["clips"]
        clip_durations = [c["end"] - c["start"] for c in clips_cfg]
        clips = step1_cut_clips(config, clip_durations)
        concat = step2_concat_clips(config, clips)
        with_audio = step3_add_audio(config, concat, narration_path)
        final = step4_add_subtitles_and_title(config, with_audio, subtitles)
        result = step5_verify(final, config)

    return result


if __name__ == "__main__":
    main()
