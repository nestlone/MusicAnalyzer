from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import save_config


class SettingsDialog(QDialog):
    def __init__(self, cfg: dict, parent=None) -> None:
        super().__init__(parent)
        self.cfg = copy.deepcopy(cfg)
        self.setWindowTitle("设置")
        self.setMinimumWidth(620)

        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.addTab(self._api_tab(), "API 与模型")
        tabs.addTab(self._pipeline_tab(), "分析选项")
        layout.addWidget(tabs)

        note = QLabel(
            "Soniox 会把用于转写的人声上传到云端；LLM 会接收歌词与特征摘要。"
            "密钥仅保存在本机 config.json。"
        )
        note.setWordWrap(True)
        note.setObjectName("Hint")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _api_tab(self) -> QWidget:
        tab = QWidget()
        form = QFormLayout(tab)
        soniox = self.cfg["soniox"]
        llm = self.cfg["llm"]

        self.soniox_key = QLineEdit(soniox.get("api_key", ""))
        self.soniox_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.soniox_model = QLineEdit(soniox.get("model", "stt-async-v6"))
        self.soniox_langs = QLineEdit(
            ",".join(soniox.get("language_hints") or ["zh", "en"])
        )
        self.soniox_translate = QLineEdit(soniox.get("translate_to", ""))
        self.soniox_translate.setPlaceholderText("留空表示不翻译，例如 zh")

        self.llm_base = QLineEdit(llm.get("base_url", "https://api.deepseek.com"))
        self.llm_key = QLineEdit(llm.get("api_key", ""))
        self.llm_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.llm_model = QLineEdit(llm.get("model", "deepseek-flash"))
        self.llm_thinking = QCheckBox("开启思考模式")
        self.llm_thinking.setChecked(bool(llm.get("thinking", True)))
        self.llm_thinking_param = QComboBox()
        self.llm_thinking_param.addItems(
            ["thinking", "enable_thinking", "reasoning_effort"]
        )
        param = llm.get("thinking_param", "thinking")
        index = self.llm_thinking_param.findText(param)
        if index >= 0:
            self.llm_thinking_param.setCurrentIndex(index)
        self.llm_temp = QDoubleSpinBox()
        self.llm_temp.setRange(0.0, 2.0)
        self.llm_temp.setSingleStep(0.1)
        self.llm_temp.setValue(float(llm.get("temperature", 0.4)))
        self.llm_max_tokens = QSpinBox()
        self.llm_max_tokens.setRange(512, 65536)
        self.llm_max_tokens.setSingleStep(512)
        self.llm_max_tokens.setValue(int(llm.get("max_tokens", 50000)))
        self.llm_timeout = QSpinBox()
        self.llm_timeout.setRange(30, 1200)
        self.llm_timeout.setValue(int(llm.get("timeout", 300)))

        link_parse = self.cfg.setdefault("link_parse", {})
        self.link_api_base = QLineEdit(
            link_parse.get("api_base", "https://videoanalysis.api.nestlone.com")
        )
        self.link_api_key = QLineEdit(link_parse.get("api_key", ""))
        self.link_api_key.setEchoMode(QLineEdit.EchoMode.Password)

        self.show_keys = QCheckBox("显示密钥")
        self.show_keys.toggled.connect(self._toggle_keys)

        form.addRow(QLabel("<b>Soniox 歌词转写</b>"))
        form.addRow("API Key", self.soniox_key)
        form.addRow("模型", self.soniox_model)
        form.addRow("语言提示", self.soniox_langs)
        form.addRow("翻译目标", self.soniox_translate)
        form.addRow(QLabel("<b>LLM 故事与情感分析</b>"))
        form.addRow("Base URL", self.llm_base)
        form.addRow("API Key", self.llm_key)
        form.addRow("模型", self.llm_model)
        form.addRow("思考模式", self.llm_thinking)
        form.addRow("思考参数名", self.llm_thinking_param)
        form.addRow("温度", self.llm_temp)
        form.addRow("最大输出 tokens", self.llm_max_tokens)
        form.addRow("超时（秒）", self.llm_timeout)
        hint = QLabel(
            "DeepSeek 官方接口使用 thinking: {type: enabled}；"
            "Qwen 风格端点可选 enable_thinking，其他端点可选 reasoning_effort。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("Hint")
        form.addRow("", hint)
        form.addRow(QLabel("<b>抖音链接解析</b>"))
        form.addRow("接口地址", self.link_api_base)
        form.addRow("API Key", self.link_api_key)
        form.addRow("", self.show_keys)
        return tab

    def _pipeline_tab(self) -> QWidget:
        tab = QWidget()
        form = QFormLayout(tab)
        pipeline = self.cfg["pipeline"]

        self.separator = QComboBox()
        self.separator.addItem("Demucs（质量优先）", "demucs")
        self.separator.addItem("RoFormer + Demucs（最高质量，需 audio-separator）", "hybrid")
        self.separator.addItem("仅 RoFormer 人声（四轨可能不完整）", "roformer")
        self.separator.addItem("不分轨（降级）", "none")
        index = self.separator.findData(pipeline.get("separator", "demucs"))
        self.separator.setCurrentIndex(max(0, index))

        self.demucs_model = QComboBox()
        self.demucs_model.addItem("htdemucs_ft（质量优先，CPU 较慢）", "htdemucs_ft")
        self.demucs_model.addItem("htdemucs（速度优先）", "htdemucs")
        self.demucs_model.addItem("htdemucs_6s（含钢琴/吉他）", "htdemucs_6s")
        index = self.demucs_model.findData(
            pipeline.get("demucs_model", "htdemucs_ft")
        )
        self.demucs_model.setCurrentIndex(max(0, index))

        self.device = QComboBox()
        self.device.addItem("自动", "auto")
        self.device.addItem("CPU", "cpu")
        self.device.addItem("CUDA", "cuda")
        index = self.device.findData(pipeline.get("device", "auto"))
        self.device.setCurrentIndex(max(0, index))

        self.allow_no_sep = QCheckBox("分轨失败时使用原曲继续")
        self.allow_no_sep.setChecked(bool(pipeline.get("allow_no_separation")))
        self.audio_emotion = QCheckBox("启用人声情感模型（需 transformers，较慢）")
        self.audio_emotion.setChecked(bool(pipeline.get("enable_audio_emotion")))
        self.use_beatnet = QCheckBox("使用 BeatNet 检测鼓轨节拍（需安装 BeatNet）")
        self.use_beatnet.setChecked(bool(pipeline.get("use_beatnet")))
        self.refine_stems = QCheckBox("追加钢琴/吉他分轨（htdemucs_6s，较慢，质量有限）")
        self.refine_stems.setChecked(bool(pipeline.get("refine_stems")))

        self.output_dir = QLineEdit(str(pipeline.get("output_dir", "")))
        browse = QPushButton("浏览")
        browse.clicked.connect(self._browse_output)
        output_row = QHBoxLayout()
        output_row.addWidget(self.output_dir)
        output_row.addWidget(browse)
        output_widget = QWidget()
        output_widget.setLayout(output_row)

        downloads = self.cfg.setdefault("downloads", {})
        self.mirror_mode = QComboBox()
        self.mirror_mode.addItem("自动（探测最快）", "auto")
        self.mirror_mode.addItem("官方源", "official")
        self.mirror_mode.addItem("国内镜像", "china")
        index = self.mirror_mode.findData(downloads.get("mirror_mode", "auto"))
        self.mirror_mode.setCurrentIndex(max(0, index))
        self.hf_endpoint = QLineEdit(downloads.get("hf_endpoint", ""))
        self.hf_endpoint.setPlaceholderText("留空自动选择，例如 https://hf-mirror.com")

        self.enable_structure = QCheckBox("启用曲式结构分析（整阶段）")
        self.enable_structure.setChecked(bool(pipeline.get("enable_structure", True)))
        self.model_python = QLineEdit(str(pipeline.get("model_python") or ""))
        self.model_python.setPlaceholderText("可选：已有模型环境的 python.exe，不创建环境")
        model_row = QHBoxLayout()
        model_row.addWidget(self.model_python)
        model_browse = QPushButton("选择已有 Python")
        model_browse.clicked.connect(self._browse_model_python)
        model_row.addWidget(model_browse)
        form.addRow("", self.enable_structure)
        form.addRow("模型 Python", model_row)
        form.addRow("分轨方式", self.separator)
        form.addRow("Demucs 模型", self.demucs_model)
        form.addRow("推理设备", self.device)
        form.addRow("", self.allow_no_sep)
        form.addRow("", self.audio_emotion)
        form.addRow("", self.use_beatnet)
        form.addRow("", self.refine_stems)
        form.addRow("下载源", self.mirror_mode)
        form.addRow("HF Endpoint", self.hf_endpoint)
        form.addRow("输出目录", output_widget)
        return tab

    def _toggle_keys(self, visible: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
        self.soniox_key.setEchoMode(mode)
        self.llm_key.setEchoMode(mode)
        self.link_api_key.setEchoMode(mode)

    def _browse_output(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "选择输出目录", self.output_dir.text() or str(Path.home())
        )
        if path:
            self.output_dir.setText(path)

    def _browse_model_python(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择已有模型 Python", self.model_python.text(), "Python (python.exe python python3);;所有文件 (*)")
        if path:
            self.model_python.setText(path)

    def _save(self) -> None:
        model_python = self.model_python.text().strip()
        if model_python and not Path(model_python).expanduser().is_file():
            QMessageBox.warning(self, "模型 Python 不可用", "请选择已经存在的 Python 可执行文件，或留空。")
            return
        self.cfg["pipeline"]["enable_structure"] = self.enable_structure.isChecked()
        self.cfg["pipeline"]["model_python"] = str(Path(model_python).expanduser()) if model_python else ""
        soniox = self.cfg["soniox"]
        soniox["api_key"] = self.soniox_key.text().strip()
        soniox["model"] = self.soniox_model.text().strip() or "stt-async-v6"
        soniox["language_hints"] = [
            item.strip()
            for item in self.soniox_langs.text().split(",")
            if item.strip()
        ]
        soniox["translate_to"] = self.soniox_translate.text().strip()

        llm = self.cfg["llm"]
        llm["base_url"] = self.llm_base.text().strip() or "https://api.deepseek.com"
        llm["api_key"] = self.llm_key.text().strip()
        llm["model"] = self.llm_model.text().strip() or "deepseek-flash"
        llm["thinking"] = self.llm_thinking.isChecked()
        llm["thinking_param"] = self.llm_thinking_param.currentText()
        llm["temperature"] = float(self.llm_temp.value())
        llm["max_tokens"] = int(self.llm_max_tokens.value())
        llm["timeout"] = int(self.llm_timeout.value())

        pipeline = self.cfg["pipeline"]
        pipeline["separator"] = self.separator.currentData()
        pipeline["demucs_model"] = self.demucs_model.currentData()
        pipeline["device"] = self.device.currentData()
        pipeline["allow_no_separation"] = self.allow_no_sep.isChecked()
        pipeline["enable_audio_emotion"] = self.audio_emotion.isChecked()
        pipeline["use_beatnet"] = self.use_beatnet.isChecked()
        pipeline["refine_stems"] = self.refine_stems.isChecked()
        pipeline["output_dir"] = self.output_dir.text().strip()

        downloads = self.cfg.setdefault("downloads", {})
        downloads["mirror_mode"] = self.mirror_mode.currentData()
        downloads["hf_endpoint"] = self.hf_endpoint.text().strip()

        link_parse = self.cfg.setdefault("link_parse", {})
        link_parse["api_base"] = (
            self.link_api_base.text().strip() or "https://videoanalysis.api.nestlone.com"
        )
        link_parse["api_key"] = self.link_api_key.text().strip()

        save_config(self.cfg)
        self.accept()
