from __future__ import annotations

from pathlib import Path

from .. import llm, prompts
from .base import Context

STAGE_ID = "story"


def _render_report(title: str, data: dict) -> str:
    lines = [f"# {title} 分析报告", ""]
    if data.get("one_sentence"):
        lines += [f"> {data['one_sentence']}", ""]
    if data.get("story_summary"):
        lines += ["## 故事概要", data["story_summary"], ""]

    themes = data.get("themes") or []
    if themes:
        lines += ["## 主题"]
        for theme in themes:
            if isinstance(theme, dict):
                lines.append(f"- **{theme.get('name', '')}**：{theme.get('explanation', '')}")
                for evidence in theme.get("evidence") or []:
                    lines.append(f"  - 依据：{evidence}")
        lines.append("")

    arc = data.get("narrative_arc") or []
    if arc:
        lines += ["## 叙事结构"]
        for item in arc:
            if isinstance(item, dict):
                lines.append(
                    f"- **{item.get('section', '')}**（{item.get('time', '')}）：{item.get('content', '')}"
                )
        lines.append("")

    imagery = data.get("imagery") or []
    if imagery:
        lines += ["## 意象"]
        for item in imagery:
            if isinstance(item, dict):
                lines.append(
                    f"- **{item.get('image', '')}**：{item.get('possible_meaning', '')}"
                )
        lines.append("")

    perspective = data.get("perspective") or {}
    if perspective:
        lines += [
            "## 视角",
            f"- 人称：{perspective.get('voice', '不明')}",
            f"- 对象：{perspective.get('addressee', '不明')}",
            "",
        ]

    emotional_arc = data.get("emotional_arc") or []
    if emotional_arc:
        lines += ["## 情绪曲线"]
        for item in emotional_arc:
            if isinstance(item, dict):
                lines.append(
                    f"- {item.get('time', '')}：{item.get('emotion', '')}"
                    f"（valence={item.get('valence')}, arousal={item.get('arousal')}）"
                )
        lines.append("")

    if data.get("music_lyrics_relationship"):
        lines += ["## 音乐与歌词", data["music_lyrics_relationship"], ""]

    ambiguous = data.get("ambiguous_lines") or []
    if ambiguous:
        lines += ["## 存疑与多义"]
        for item in ambiguous:
            if isinstance(item, dict):
                lines.append(f"- 「{item.get('line', '')}」：{item.get('why', '')}")
        lines.append("")

    lines += [
        "## 置信度",
        str(data.get("confidence", "unknown")),
        "",
    ]
    limitations = data.get("limitations") or []
    if limitations:
        lines += ["## 局限"] + [f"- {item}" for item in limitations] + [""]
    lines += ["## 声明", data.get("disclaimer", ""), ""]
    return "\n".join(lines)


def run(ctx: Context) -> dict:
    emitter = ctx.emitter
    llm_cfg = ctx.cfg.get("llm", {})
    if not (llm_cfg.get("api_key") or "").strip():
        emitter.stage(STAGE_ID, "skipped", detail="未配置 LLM API Key")
        emitter.log("WARN", "未配置 LLM API Key，跳过故事分析", stage=STAGE_ID)
        return {"skipped": True, "reason": "missing_llm_key"}

    duration = ctx.data["prepare"]["duration"]
    title = ctx.input_path.stem
    features = prompts.build_features_block(
        ctx.data.get("rhythm"), ctx.data.get("harmony"), ctx.data.get("melody"),
        structure=ctx.data.get("structure"), instruments=ctx.data.get("instruments"),
    )
    emitter.stage(STAGE_ID, "running", 0.15, "构建叙事分析提示词")
    user_prompt = prompts.story_prompt(
        title,
        duration,
        features,
        ctx.data.get("emotion"),
        ctx.data.get("asr"),
    )
    emitter.stage(STAGE_ID, "running", 0.35, "调用大模型（思考模式）")
    content, reasoning = llm.chat(
        llm_cfg,
        prompts.STORY_SYSTEM,
        user_prompt,
        emitter=emitter,
        stage=STAGE_ID,
    )
    if reasoning:
        Path(ctx.dir(STAGE_ID) / "story_reasoning.txt").write_text(
            reasoning, encoding="utf-8"
        )
        emitter.log(
            "INFO", f"故事思考过程已保存（{len(reasoning)} 字）", stage=STAGE_ID
        )

    data = llm.extract_json(content)
    data["_model"] = llm_cfg.get("model")
    data["_thinking"] = bool(llm_cfg.get("thinking"))
    ctx.save_json(STAGE_ID, data)
    report = _render_report(title, data)
    Path(ctx.dir(STAGE_ID) / "report.md").write_text(report, encoding="utf-8")
    emitter.log("INFO", "已生成 report.md", stage=STAGE_ID)
    emitter.stage(STAGE_ID, "done", 1.0, str(data.get("confidence", "unknown")))
    return data
