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

    return "\n".join(lines)


def _request_story_json(ctx: Context, llm_cfg: dict, user_prompt: str) -> tuple[dict, str]:
    emitter = ctx.emitter
    content, reasoning, finish_reason = llm.chat_with_metadata(
        llm_cfg, prompts.STORY_SYSTEM, user_prompt, emitter=emitter, stage=STAGE_ID
    )
    response_path = Path(ctx.dir(STAGE_ID) / "llm_response.txt")
    response_path.write_text(content, encoding="utf-8")
    if finish_reason == "length":
        raise ValueError("故事分析输出达到 token 上限并被截断；原始响应已保存")
    try:
        return llm.extract_json(content), reasoning
    except ValueError as first_error:
        emitter.exception(first_error, "故事分析 JSON 解析失败，尝试修复", stage=STAGE_ID, level="WARN")
        emitter.log("WARN", "故事分析 JSON 格式无效，尝试一次仅修复格式", stage=STAGE_ID)
        repair_prompt = (
            "请只修复下面内容的 JSON 语法，使其成为一个合法 JSON 对象。"
            "不得新增、删除或改写任何分析内容；不能确认如何修复时原样输出。"
            "只输出 JSON 对象。\n\n待修复内容：\n" + content
        )
        repaired, repair_reasoning, repair_finish = llm.chat_with_metadata(
            llm_cfg,
            "你是 JSON 格式修复器，只修复语法，不增添事实或内容。",
            repair_prompt,
            emitter=emitter,
            stage=STAGE_ID,
        )
        with response_path.open("a", encoding="utf-8") as stream:
            stream.write("\n\n--- 格式修复响应 ---\n")
            stream.write(repaired)
        if repair_finish == "length":
            raise ValueError("故事分析格式修复输出被截断；原始响应已保存") from first_error
        try:
            parsed = llm.extract_json(repaired)
        except ValueError as repair_error:
            raise ValueError("故事分析 JSON 格式修复失败；原始响应已保存") from repair_error
        return parsed, "\n".join(item for item in (reasoning, repair_reasoning) if item)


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
        structure=ctx.data.get("structure"),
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
    data, reasoning = _request_story_json(ctx, llm_cfg, user_prompt)
    if reasoning:
        Path(ctx.dir(STAGE_ID) / "story_reasoning.txt").write_text(
            reasoning, encoding="utf-8"
        )
        emitter.log(
            "INFO", f"故事思考过程已保存（{len(reasoning)} 字）", stage=STAGE_ID
        )

    for field in ("confidence", "limitations", "disclaimer"):
        data.pop(field, None)
    data["_model"] = llm_cfg.get("model")
    data["_thinking"] = bool(llm_cfg.get("thinking"))
    ctx.save_json(STAGE_ID, data)
    report = _render_report(title, data)
    Path(ctx.dir(STAGE_ID) / "report.md").write_text(report, encoding="utf-8")
    emitter.log("INFO", "已生成 report.md", stage=STAGE_ID)
    emitter.stage(STAGE_ID, "done", 1.0, "故事分析完成")
    return data
