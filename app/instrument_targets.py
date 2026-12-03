from __future__ import annotations

PROMPT_VERSION = 1
SAM_SOURCE_REVISION = "bb4c6999d2677c7402360e426afc01ddfad6dce0"
SAM_MODEL = "facebook/sam-audio-base"
SAM_MODEL_REVISION = "81f64008f9f957c2b57a45923fb5299c66e9d186"
ALLIN1_SOURCE_REVISION = "18e78903c0365147a2c5d4e5e57ebf88cb7d800e"

TARGETS = tuple(
    {"id": identifier, "label": label, "prompt": prompt, "prompt_version": PROMPT_VERSION}
    for identifier, label, prompt in (
        ("piano", "钢琴", "piano playing"),
        ("electric_piano", "电钢琴", "electric piano playing"),
        ("organ", "管风琴", "organ playing"),
        ("acoustic_guitar", "原声吉他", "acoustic guitar playing"),
        ("electric_guitar", "电吉他", "electric guitar playing"),
        ("harp", "竖琴", "harp playing"),
        ("violin", "小提琴", "violin playing"),
        ("cello", "大提琴", "cello playing"),
        ("strings", "弦乐组", "string ensemble playing"),
        ("flute", "长笛", "flute playing"),
        ("clarinet", "单簧管", "clarinet playing"),
        ("saxophone", "萨克斯", "saxophone playing"),
        ("trumpet", "小号", "trumpet playing"),
        ("trombone", "长号", "trombone playing"),
        ("french_horn", "圆号", "french horn playing"),
        ("hand_percussion", "手打击乐", "hand percussion playing"),
        ("mallet_percussion", "键盘打击乐", "mallet percussion playing"),
        ("synthesizer", "合成器", "synthesizer playing"),
    )
)
