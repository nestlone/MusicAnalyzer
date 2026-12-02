# Music Analyzer

Windows 本地音乐分析流水线，PySide6 桌面界面：

- 拖拽上传音频
- 分轨（Demucs，可选 RoFormer 人声）
- Soniox 歌词转写（词级时间戳）
- 每轨节奏/节拍指标
- 调式、和弦、旋律
- 情感识别（音频启发式 + 歌词 LLM + 可选人声情感模型）
- DeepSeek `deepseek-flash` 故事分析（默认开启思考模式）

## 安装

需要 Python 3.10+（本机为 3.13），并安装 ffmpeg/ffprobe 到 PATH。

**一键安装（推荐）：**

```bat
cd /d C:\Users\bilib\Downloads\MusicAnalyzer
setup.bat
```

`setup.bat` 会：
- 创建 `.venv` 虚拟环境
- 安装界面与分析依赖
- 检测 NVIDIA 驱动；有 GPU 时安装 **PyTorch CUDA 12.8**（RTX 50 系列需要）
- 无 GPU 时安装 CPU 版 PyTorch
- 安装 Demucs
- 打印 `torch` 版本、CUDA 是否可用、GPU 名称和显存

**手动安装：**

```bat
cd /d C:\Users\bilib\Downloads\MusicAnalyzer
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
.venv\Scripts\pip install -r requirements-demucs.txt
```

> RTX 50 系列（Blackwell，含 5070）必须使用 CUDA 12.8 及以上的 PyTorch（2.7+）。
> 纯 CPU 版 PyTorch 无法调用 5070。

可选：

```bat
pip install -r requirements-optional.txt
```

- `audio-separator` 用于 RoFormer 人声分离（设置里选择“RoFormer + Demucs”）。
- `transformers` 用于人声情感模型（设置里勾选）。
- `BeatNet` 用于更准的鼓轨节拍（设置里勾选）。

首次运行 Demucs 会自动下载模型权重，需要能访问外网。

## 运行

- **双击 `MusicAnalyzer.vbs`**：完全无命令行黑框（推荐）。
- 双击 `run.bat`：使用 `pythonw` 启动，不会留下常驻命令行窗口，但批处理本身会闪一下。
- 调试时可在终端运行 `python main.py` 查看输出。

分析完成后点“查看分析结果”，或菜单“结果 → 打开分析结果…”：

- 分轨播放：所有轨道平铺显示，每条轨道独立波形、播放/暂停、进度和“系统打开”；点击波形直接跳转
- 歌词：逐句时间戳，双击从该句开始播放人声
- 节奏、调式/和弦、旋律、情感、故事报告和原始 JSON 分页查看

## 设置

菜单“设置”：

- **Soniox**：API Key、模型（默认 `stt-async-v6`）、语言提示（默认 `zh,en`）、可选翻译目标。
- **LLM**：Base URL（默认 `https://api.deepseek.com`）、API Key、模型（默认 `deepseek-flash`）、思考模式开关、思考参数名、温度、最大输出。
- **分轨**：Demucs 模型、设备（CPU/CUDA）、是否允许分轨失败后使用原曲。
- **输出目录**。

密钥保存在本机 `config.json`，不会写入日志。

## 流水线阶段

| 阶段 | 内容 |
|---|---|
| 预处理 | ffmpeg 统一为 44.1kHz 双声道 WAV |
| 分轨 | Demucs `htdemucs_ft` 四轨；可选 RoFormer 人声 |
| 歌词转写 | 人声上传 Soniox，词级时间戳，自动合并成句 |
| 节奏/节拍 | 全曲节拍网格 + drums/bass/other/vocals 每轨 onset、BPM、同步率、syncopation、响度 |
| 调式/和弦 | Krumhansl 调式 + chroma 模板和弦；若装了 Chordino 则优先 |
| 旋律 | vocals 轨 pyin 音高统计与轮廓 |
| 情感 | 音频启发式 + 歌词 LLM + 可选 wav2vec2 人声情感 |
| 故事分析 | DeepSeek 思考模式，输出结构化 JSON 和 `report.md` |

## 输出

`outputs/<文件名>_<哈希>/`

```
prepare/mix.wav
separate/demucs/htdemucs_ft/<track>/*.wav
asr/lyrics.json, lyrics.txt
rhythm.json
harmony.json
melody.json
emotion.json
story.json
story/report.md, story/story_reasoning.txt
emotion.json
result.json
run.log
```

## 下载源自动切换

`setup.bat` 会先探测并选择最快可达的下载源，结果写入 `.mirror_env.bat`：

- pip：官方 PyPI / 清华 / 阿里 / 腾讯
- HuggingFace：官方 / hf-mirror
- PyTorch CUDA 12.8：官方 / 阿里 pytorch-wheels

GUI 运行时同样会自动选择 HuggingFace 源（Demucs 权重、可选情感模型），
也可以在“设置 → 分析选项 → 下载源”中选择：

- 自动（探测最快）
- 官方源
- 国内镜像
- 自定义 HF Endpoint（优先级最高）

手动覆盖环境变量：`PIP_INDEX_URL`、`TORCH_INDEX`、`HF_ENDPOINT`。

注意：Soniox / DeepSeek 是 API 服务，不参与镜像切换；LLM 的 Base URL 可在设置中修改。

## 自动下载与设备识别

- **Python 依赖不会自动安装**，需要先运行 `setup.bat` 或手动 pip。
- **Demucs 模型权重会自动下载**（首次分轨时，走 HF 镜像）。
- **可选人声情感模型**在设置中启用后会自动从 HuggingFace 下载。
- **RoFormer** 需要先安装 `audio-separator`，模型文件由该工具下载。
- **Soniox / DeepSeek** 是云端接口，不下载本地模型。
- GUI 启动时会检测设备，状态栏显示 `设备：CPU` 或 `设备：CUDA · GPU 名称`；分轨阶段在 `自动` 模式下使用 CUDA（如果可用），否则 CPU。

## 性能说明

- 本机无 CUDA 时，Demucs `htdemucs_ft` 在 CPU 上会比较慢（一首 4 分钟歌可能需要数分钟到十几分钟）。
- RTX 5070（12GB 显存）可以跑 `htdemucs_ft`；如果是 8GB 笔记本版遇到显存不足，改用 `htdemucs`。
- 装好 CUDA 版 PyTorch 后，设置里的推理设备选“自动”或“CUDA”即可。
- Soniox 转写为云端服务，速度约为 5 倍实时，但音频会上传并按时长计费。

## 常见问题

- **找不到 ffmpeg**：安装 ffmpeg 并把 `bin` 加入 PATH。
- **缺少 demucs**：`pip install demucs`；或在设置中勾选“分轨失败时使用原曲继续”。
- **LLM 400/422 错误**：DeepSeek 官方接口的 `thinking` 必须是对象 `{"type":"enabled"}`，程序已按此发送；如果换用其他 OpenAI 兼容端点，可在设置里把“思考参数名”改为 `enable_thinking` 或 `reasoning_effort`。接口不接受 `response_format` 时程序会自动重试并改为从文本提取 JSON。
- **故事分析只显示 error**：先看 `run.log` 里的 `LLM HTTP ...`；API Key、模型名、余额或接口参数问题都会记录在这里。
- **歌词为空**：Soniox Key 未配置、音频无人声或纯器乐，都会导致空歌词；故事分析会自动降低置信度。
