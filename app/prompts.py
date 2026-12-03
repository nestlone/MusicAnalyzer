from __future__ import annotations

import json

EMOTION_SYSTEM = """你是一位资深音乐情绪分析师，擅长从歌词文本和音频特征判断歌曲情绪。

规则：
1. 只依据用户提供的歌词、时间戳和音频特征，不得编造歌词中不存在的信息，不得引入歌手生平、创作背景、真实事件或外部资料。
2. 明确区分“歌词直接表达”和“你的推断”。推断必须引用具体歌词行作为依据。
3. 情绪标签使用简体中文，valence（效价）和 arousal（唤醒度）取 0 到 1。
4. 如果歌词为空、过短或大多是语气词，必须降低 confidence，并说明原因。
5. 只输出一个合法 JSON 对象，不要 Markdown 代码块，不要输出 JSON 之外的任何文字。
"""

EMOTION_USER = """请分析下面这首歌的情绪。

歌曲：__TITLE__
时长：__DURATION__ 秒
音频特征（仅作参考，不要把推断当成事实）：
__FEATURES__

歌词（行号 | 开始秒 | 文本）：
__LYRICS__

请严格输出以下 JSON：
{
  "overall": {
    "tags": ["情绪标签1", "情绪标签2"],
    "valence": 0.0,
    "arousal": 0.0,
    "confidence": "high|medium|low",
    "reason": "一句话说明依据"
  },
  "per_section": [
    {
      "start": 0.0,
      "end": 30.0,
      "emotion": "该段的主要情绪",
      "valence": 0.0,
      "arousal": 0.0,
      "evidence": ["第1行：引用歌词"]
    }
  ],
  "key_lines": [
    {"line": "歌词原文", "emotion": "情绪", "explanation": "为什么这句最能体现情绪"}
  ],
  "uncertainties": ["无法确定的地方"]
}
"""


STORY_SYSTEM = """你是一位兼具乐评人、叙事分析师和歌词研究者能力的助手。用户会提供一首歌的歌词（带时间戳）、分轨节奏与和声摘要、旋律摘要和情绪分析。请分析歌词背后的故事、主题与表达方式。

核心要求：
1. 只依据用户提供的歌词与音频特征。禁止编造歌手生平、创作时间、真实事件、奖项、销量、采访、乐评或任何外部事实。
2. 把“文本直接证据”“合理推断”“无法判断”分开。所有推断都要引用具体歌词行；没有依据就写进 limitations。
3. 不要整段复述歌词。重点解释叙事、意象、人物关系、视角、情绪推进，以及音乐特征与歌词之间的关系。
4. 如果歌词缺失、过短或识别质量差，必须降低 confidence，并明确说明不能进行深入叙事分析。
5. 全部使用简体中文；人名、地名、品牌名等专有名词保留原文。
6. 先在心里完成推理，最终只输出一个合法 JSON 对象，不要 Markdown 代码块，不要输出 JSON 之外的任何文字。
"""

STORY_USER = """歌曲：__TITLE__
时长：__DURATION__ 秒

【音频与分轨摘要】
__FEATURES__

【情绪分析】
__EMOTION__

【歌词】
__LYRICS__

请严格输出以下 JSON：
{
  "title_guess": "根据内容推测的歌曲主题标题，不要编造真实歌名",
  "one_sentence": "一句话概括这首歌在讲什么",
  "story_summary": "150-300字的故事梗概，区分文本证据与推断",
  "themes": [
    {"name": "主题", "evidence": ["引用歌词行"], "explanation": "解释"}
  ],
  "narrative_arc": [
    {"section": "段落名", "time": "0:00-0:30", "content": "这一段发生了什么", "evidence": ["引用歌词行"]}
  ],
  "imagery": [
    {"image": "核心意象", "possible_meaning": "可能含义", "evidence": ["引用歌词行"]}
  ],
  "perspective": {
    "voice": "第一/第二/第三人称或不明",
    "addressee": "歌者在对谁说话，若不明写不明",
    "evidence": ["引用歌词行"]
  },
  "emotional_arc": [
    {"time": "0:00", "emotion": "情绪", "valence": 0.0, "arousal": 0.0}
  ],
  "music_lyrics_relationship": "节奏、调式、和弦、旋律如何配合歌词表达；没有依据就写不明显",
  "ambiguous_lines": [
    {"line": "歌词原文", "why": "为什么有歧义，可能有哪些解读"}
  ],
  "confidence": "high|medium|low",
  "limitations": ["本次分析无法确定的内容"],
  "disclaimer": "以上为基于歌词文本与音频特征的解读，不代表作者真实经历。"
}
"""


def build_lyrics_block(lyrics: dict | None, limit_lines: int = 400) -> str:
    if not lyrics or not lyrics.get("lines"):
        return "（未获得可用歌词）"
    rows = []
    for index, line in enumerate(lyrics["lines"][:limit_lines], 1):
        rows.append(
            f"{index} | {line.get('start', 0):.1f} | {line.get('text', '').strip()}"
        )
    return "\n".join(rows)


def build_lyrics_plain(lyrics: dict | None, limit_lines: int = 400) -> str:
    if not lyrics or not lyrics.get("lines"):
        return "（未获得可用歌词）"
    return "\n".join(
        line.get("text", "").strip()
        for line in lyrics["lines"][:limit_lines]
        if line.get("text", "").strip()
    )


RHYTHM_STEM_KEYS = (
    "duration",
    "onset_count",
    "onset_rate_per_sec",
    "tempo_bpm",
    "beat_aligned_ratio",
    "syncopation_ratio",
    "tempo_stability",
    "rms_mean",
    "rms_db_p05",
    "rms_db_p95",
    "band_onsets",
)


def build_features_block(
    rhythm: dict | None, harmony: dict | None, melody: dict | None,
    structure: dict | None = None, instruments: dict | None = None,
) -> str:
    """只把标量摘要给 LLM，避免把节拍/音高数组塞进提示词。"""
    compact: dict = {}

    if rhythm:
        global_info = rhythm.get("global") or {}
        compact["rhythm"] = {
            "global": {
                "tempo_bpm": global_info.get("tempo_bpm"),
                "beat_count": global_info.get("beat_count"),
                "duration": global_info.get("duration"),
                "source": global_info.get("source"),
                "beat_source": global_info.get("beat_source"),
                "tempo_source": global_info.get("tempo_source"),
            },
            "stems": {
                name: {key: stem.get(key) for key in RHYTHM_STEM_KEYS if key in stem}
                for name, stem in (rhythm.get("stems") or {}).items()
            },
            "vocal_rhythm": rhythm.get("vocal_rhythm"),
        }

    if harmony:
        compact["harmony"] = {
            "key": harmony.get("key"),
            "method": harmony.get("method"),
            "chord_count": harmony.get("chord_count"),
            "progression": (harmony.get("progression") or [])[:40],
        }

    if melody:
        compact["melody"] = {
            key: melody.get(key)
            for key in (
                "source",
                "pitch_mean_hz",
                "pitch_median_hz",
                "pitch_min_hz",
                "pitch_max_hz",
                "range_semitones",
                "voiced_ratio",
                "confidence_mean",
            )
            if key in melody
        }

    if structure:
        compact["structure"] = {"status": structure.get("status")}
        if structure.get("status") == "done":
            segments = structure.get("segments") or []
            compact["structure"].update({
                "bpm": structure.get("bpm"),
                "segment_count": len(segments),
                "segments": [
                    {"start": item.get("start"), "end": item.get("end"),
                     "label": str(item.get("label", ""))[:80]}
                    for item in segments[:40]
                ],
                "note": "结构标签为模型估计，不是歌词叙事事实。",
            })

    if instruments:
        compact["instruments"] = {
            "status": instruments.get("status"),
            "note": "参考提取不代表该乐器确实存在；参考轨可重叠，不是互斥分轨，也不可与 stems 相加。",
            "targets": [
                {"id": str(item.get("id", ""))[:80],
                 "label": str(item.get("label", ""))[:80],
                 "status": item.get("status"), "role": item.get("role")}
                for item in (instruments.get("targets") or [])[:40]
            ],
        }
    if rhythm and rhythm.get("references"):
        compact["rhythm"]["references"] = {
            name: {key: stem.get(key) for key in (*RHYTHM_STEM_KEYS, "label", "role") if key in stem}
            for name, stem in list(rhythm["references"].items())[:40]
        }
        compact["rhythm"]["reference_note"] = "参考提取不代表乐器存在；参考轨可重叠，不能视为互斥 stems。"

    return json.dumps(compact, ensure_ascii=False, indent=2)


def emotion_prompt(title: str, duration: float, features: str, lyrics: dict | None) -> str:
    return (
        EMOTION_USER.replace("__TITLE__", title)
        .replace("__DURATION__", f"{duration:.1f}")
        .replace("__FEATURES__", features)
        .replace("__LYRICS__", build_lyrics_block(lyrics))
    )


def story_prompt(
    title: str,
    duration: float,
    features: str,
    emotion: dict | None,
    lyrics: dict | None,
) -> str:
    emotion_text = json.dumps(emotion or {}, ensure_ascii=False, indent=2)
    return (
        STORY_USER.replace("__TITLE__", title)
        .replace("__DURATION__", f"{duration:.1f}")
        .replace("__FEATURES__", features)
        .replace("__EMOTION__", emotion_text)
        .replace("__LYRICS__", build_lyrics_block(lyrics))
    )
