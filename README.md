# Music Analyzer

Windows 本地音乐分析流水线，PySide6 桌面界面：

- 拖拽上传音频
- 分轨（Demucs，可选 RoFormer 人声）
- Soniox 歌词转写（词级时间戳）
- 每轨节奏/节拍指标
- allin1 曲式结构分析与段落定位播放
- SQLite 历史结果摘要索引与后台刷新
- 调式、和弦、旋律
- 情感识别（音频启发式 + 歌词 LLM + 可选人声情感模型）
- DeepSeek `deepseek-flash` 故事分析（默认开启思考模式）


## 安装（GitHub Release）

1. 打开 https://github.com/nestlone/MusicAnalyzer/releases
2. 下载 `MusicAnalyzerSetup.exe`
3. 双击运行

启动器会：

- 首次运行选择安装目录（默认 `%LOCALAPPDATA%\MusicAnalyzer`），路径会记住
- 首次安装下载最新源码包并运行 `setup.bat`
- 创建桌面和开始菜单快捷方式
- 启动 GUI
- 以后每次启动自动检查 GitHub Release 更新；有新版本时下载并校验 SHA-256，保留 `.venv`、`config.json` 和 `outputs`

前置条件：64 位 Python 3.10+、Git for Windows 和可用于 Python 扩展的 Microsoft C++ Build Tools（缺失时 `setup.bat` 会自动下载安装 Visual Studio Build Tools 的 C++ 桌面开发工作负载，需要管理员授权且耗时较长）。ffmpeg/ffprobe 缺失时会自动下载到安装目录的 `tools/ffmpeg/bin`（约 120MB）。allin1/NATTEN 首次安装需要联网编译；首次曲式分析时再下载模型权重。

便携模式：把启动器放在一个目录，并在旁边创建空文件 `portable.flag`，安装目录就变成启动器所在目录。

开发者发布：

```bat
build_launcher.bat
git add <发布文件>
git commit -m "Release v0.3.10"
git tag v0.3.10
git push origin main --tags
```

安装路径保存在 `%LOCALAPPDATA%\MusicAnalyzerLauncher\install.txt`；要更换目录，删除该文件后重新启动，或在首次安装时直接浏览选择。

推送 tag 后 GitHub Actions 会生成 `MusicAnalyzer.zip`、`MusicAnalyzerSetup.exe`、`SHA256SUMS.txt`、`VERSION` 并创建 Release。启动器优先使用 `releases/latest/download` 直链检查更新，不依赖 GitHub API，避免 API 限流/403。

## 安装

需要 64 位 Python 3.10-3.14（推荐 3.13）。`setup.bat` 会自动选择已安装的 3.13/3.12/3.11/3.10/3.14；不会使用不受支持的版本。ffmpeg/ffprobe 会自动安装。

**一键安装（推荐）：**

```bat
cd /d C:\Users\bilib\Downloads\MusicAnalyzer
setup.bat
```

`setup.bat` 会：
- 创建 `.venv` 虚拟环境，或复用已有环境；不兼容的旧环境会保留并提示，不会删除
- 安装界面与分析依赖
- 新环境检测 NVIDIA 驱动并安装对应 PyTorch；已有可导入的 Torch 会保留，不会因升级重装
- 安装 Demucs
- 自动检查并补齐固定版本的 allin1、madmom、NATTEN 曲式分析依赖
- 打印 Python 版本、`torch` 版本、CUDA 是否可用、GPU 名称和显存
- torch 安装失败时会依次尝试官方、南大、交大镜像；仍失败会提示安装 64 位 Python 3.13

已有版本用户通过启动器升级时，会检测到安装清单变化并自动运行新的补装流程；补装失败不会记录依赖指纹，下次启动可重试。自定义“已有模型 Python”仍由用户管理，安装器不会修改该外部环境。

**手动安装：**

```bat
cd /d C:\Users\bilib\Downloads\MusicAnalyzer
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128
.venv\Scripts\pip install -r requirements-demucs.txt
.venv\Scripts\python -m app.structure_dependencies --ensure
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

## v0.3.0 新模型阶段与验证范围

- **曲式结构**：使用官方 allin1 `harmonix-all` 与其自有 `htdemucs` 预处理，输出 BPM、节拍、强拍、小节内拍号和原始段落标签；节奏阶段优先采用可用的 allin1 拍点。结果页提供段落时间条、表格及原曲定位播放。
- **设备**：产品目标是 CPU 与 CUDA 均可使用，GPU 不是必需条件。目前已实测 CPU；GPU 上会先探测 NATTEN CUDA 算子，自动模式在算子不可用时将曲式阶段回退到 CPU；CUDA 构建与推理仍未完成 GPU 验收。
- **安装边界**：`setup.bat` 会在项目 `.venv` 自动补齐 allin1 结构依赖；外部“已有模型 Python”不由安装器修改。安装依赖不下载曲式模型权重，首次分析时才下载；缺少构建工具或编译失败会明确报错，整首显示“部分完成”，不会冒充分析成功。
- **allin1 依赖**：已验证 `allin1==1.1.0`、madmom 官方源码 `27f032e8947204902c675e5e341a3faf5dc86dae`（包含其固定模型子模块）与 NATTEN `0.14.6` 的 Windows CPU 构建。madmom 需 Cython 3；NATTEN 需应用 `model_compat/natten-0.14.6-msvc.patch`，通过 Ninja 强制重编译，并保证当前 Torch 要求的 C++ 标准。不能用最新版 NATTEN 直接替代 allin1 所需的旧接口；补丁的 GPU 构建未验收。

已验证环境为 Windows 11、项目已有 Python 3.13.2、Torch 2.15.0 CPU、NumPy 2.5.5，未为验证新建环境或降级 Torch/NumPy：

- 《难解》232.5 秒整曲通过项目实际 allin1 工作进程完成 CPU 分析，耗时约 279 秒，返回 BPM 88、333 个拍点、11 个结构片段。它们是模型预测，不是人工标注的准确率评估。
- Demucs `htdemucs_ft` 完成该曲 10 秒片段 CPU 分轨，输出四条 44.1kHz 双声道轨；这是片段推理验证，不是该模型的整曲性能验收。
- 全量回归 61 项通过、27 个子用例通过；NATTEN 四个原生 CPU 算子经过参考值对照及梯度检查。未安装原生 NATTEN 的环境会跳过对应的原生算子测试。
- 本机 GUI 测试期间出现的 Windows 原生异常 `0x8001010d` 也能在不加载项目代码的空白 Qt 窗口中复现，测试进程正常结束；该本机 Qt/系统兼容问题仍待进一步定位，未通过屏蔽异常日志处理。

## 运行

- **双击 `MusicAnalyzer.vbs`**：完全无命令行黑框（推荐）。
- 双击 `run.bat`：使用 `pythonw` 启动，不会留下常驻命令行窗口，但批处理本身会闪一下。
- 调试时可在终端运行 `python main.py` 查看输出。

分析完成后点“查看分析结果”；也可以点“结果列表”，或菜单“结果 → 结果列表…”（Ctrl+L）查看所有历史结果：

- 首次打开在后台为输出目录下一层的 `*/result.json` 建立 SQLite 摘要索引，先显示已有索引，再更新新增或变化的结果
- 刷新只解析新增或文件元数据变化的 JSON；扫描取消或目录访问失败时不会清理尚未检查的旧记录
- 显示歌曲、完成时间、时长、调式、BPM、歌词行数、故事/结构状态、历史参考轨数量及诊断；旧结果没有结构数据时显示“未分析”
- 按歌曲名搜索直接查询索引，支持中文、不区分大小写的子串匹配；`%`、`_` 按字面字符处理
- 损坏或无法读取的结果会显示“读取失败”，悬停查看诊断，不影响其他结果
- “重建索引”需确认，只重建摘要数据库，不修改 JSON 或音频；损坏的数据库会保留 `.corrupt-*` 备份
- 双击或点“打开选中结果”进入结果查看器
- 可打开结果所在文件夹
- 当前歌曲没有结果时，“查看分析结果”会直接打开结果列表，不再弹出文件选择框

索引位于每个输出根目录的 `.result_index.sqlite3`，只保存列表需要的摘要，不保存配置密钥、完整歌词或故事正文。JSON 和音频仍是源数据；分析结果原子写入成功后才更新索引，索引失败只记警告，不影响已保存结果。整体移动输出目录后，索引通过相对路径继续定位结果。

单条结果查看：

- 分轨播放：所有轨道平铺显示，每条轨道独立波形、播放/暂停、进度和“系统打开”；点击波形直接跳转
- 歌词：逐句时间戳，双击从该句开始播放人声
- 节奏、调式/和弦、旋律、情感、故事报告和原始 JSON 分页查看

## 批量分析

- 一次拖入多个音频或整个文件夹，也可以点“选择文件（可多选）”“选择文件夹”。
- 也可以在拖拽区下方粘贴抖音作品链接、主页链接、抖音号或分享文本，点“提取音频”自动解析并下载音频加入队列（抖音走解析接口：作品链接批量解析，主页链接/抖音号会展开其作品列表；其他站点走 yt-dlp；提取的音频保存在安装目录 `downloads/`）。
- 也可以把 `.txt` 拖进拖拽区（一行一个链接、主页链接或抖音号，支持 UTF-8/GBK），批量提取；提取进度显示在右侧歌曲列表，失败的项以文字提示并跳过，不影响其余项。
- 批量队列按顺序逐首执行，当前歌曲的阶段进度仍显示在下方阶段表。
- 每首显示等待中 / 分析中 / 完成 / 失败 / 已取消；双击队列行可打开该歌曲的结果查看器。
- 某首失败会记录并继续下一首；点“取消”会停止当前批次。
- 每首歌独立缓存，重复运行已完成歌曲会直接复用缓存（勾选“强制重新分析”可全部重跑）。
- 批量是顺序执行，避免 Demucs 同时抢占 CPU/GPU 显存；每首会重新加载一次模型，因此首尾开销略高。

## 设置

菜单“设置”：

- **Soniox**：API Key、模型（默认 `stt-async-v6`）、语言提示（默认 `zh,en`）、可选翻译目标。
- **LLM**：Base URL（默认 `https://api.deepseek.com`）、API Key、模型（默认 `deepseek-flash`）、思考模式开关、思考参数名、温度、最大输出。
- **抖音链接解析**：解析接口地址（默认 `https://videoanalysis.api.nestlone.com`）与 API Key（默认使用内置 Key，可自行覆盖）。
- **分轨**：Demucs 模型、设备（CPU/CUDA）、是否允许分轨失败后使用原曲。
- **追加钢琴/吉他分轨**：勾选后保留 4 轨高质量结果，再跑一次 `htdemucs_6s` 补出 piano/guitar 轨。`htdemucs_6s` 的钢琴轨可能有串音和伪影，只作为参考；其他弦乐/合成器仍会留在 other。
- **输出目录**。

密钥保存在本机 `config.json`，不会写入日志。

## 流水线阶段

| 阶段 | 内容 |
|---|---|
| 预处理 | ffmpeg 统一为 44.1kHz 双声道 WAV |
| 分轨 | Demucs `htdemucs_ft` 四轨；可选 RoFormer 人声；可追加 `htdemucs_6s` 钢琴/吉他轨 |
| 节奏/节拍 | 优先使用可用的 allin1 拍点；分析分轨结果的 onset、BPM、同步率、离拍比例和响度 |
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
```

详细运行日志和错误诊断统一保存在安装目录下的 `diagnostics/`，不占用歌曲结果目录；新日志超过 30 天或目录总量超过 200 MiB 时会在启动分析时自动清理。GUI 中“复制日志路径”可获取当前运行日志。升级不会删除旧结果目录中已有的 `run.log`。

## 下载源自动切换

`setup.bat` 会先探测并选择最快可达的下载源，结果写入 `.mirror_env.bat`：

- pip：官方 PyPI / 清华 / 阿里 / 腾讯
- HuggingFace：官方 / hf-mirror
- PyTorch CUDA 12.8：官方 / 南京大学 / 上海交大 / 阿里 pytorch-wheels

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
- **ffmpeg/ffprobe 会自动安装**：检测不到时下载到 `tools/ffmpeg/bin`，并自动加入当前进程 PATH；不再要求系统 PATH。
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
- **故事分析只显示 error**：从 GUI 点击“复制日志路径”取得 `diagnostics/` 下的当前运行日志；完整异常堆栈和子进程输出保存在本地，界面及结果 JSON 仅显示简短错误摘要。
- **歌词为空**：Soniox Key 未配置、音频无人声或纯器乐，都会导致空歌词；故事分析只会呈现现有歌词与音频特征支持的内容。
