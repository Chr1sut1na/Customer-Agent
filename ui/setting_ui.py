# 设置界面

import json
import os
from PyQt6.QtCore import Qt, pyqtSignal, QThread
from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QVBoxLayout, QWidget, QLabel,
                            QFormLayout, QGroupBox, QMessageBox)
from PyQt6.QtGui import QFont
from qfluentwidgets import (CardWidget, SubtitleLabel, CaptionLabel, BodyLabel,
                           PrimaryPushButton, PushButton, StrongBodyLabel,
                           LineEdit, ComboBox, ScrollArea, FluentIcon as FIF,
                           InfoBar, InfoBarPosition, TextEdit, PasswordLineEdit,
                           TimePicker, SwitchButton, EditableComboBox, SpinBox,
                           DoubleSpinBox)
from PyQt6.QtCore import QTime
from utils.logger_loguru import get_logger
from config import config, config_base
from service.embedding_settings import (
    BACKEND_LABELS,
    SUGGESTED_MODELS,
    EmbeddingSettingsError,
    env_overrides,
    inspect_embedding_draft,
    normalize_settings,
    resolve_credentials,
)
from utils.llm_provider import (
    CapabilityState,
    ProfileValidationError,
    build_llm_profile,
    capability_confirmation_for,
    provider_choices,
    provider_spec,
    resolve_tool_capability,
    requires_tool_trust_confirmation,
)




class LLMConfigCard(CardWidget):
    """Provider-aware LLM profile editor."""

    DEFAULT_MODELS = {
        "deepseek": "deepseek-chat",
        "volcengine": "doubao-seed-1-6-flash-250828",
        "openai_compatible": "",
        "kimi": "moonshot-v1-8k",
        "zhipu": "glm-4-flash",
        "qwen": "qwen-plus",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUI()

    def setupUI(self):
        """设置UI"""
        self._profile_meta = {
            "endpoint_trust_mode": "default",
            "tool_policy": "enabled",
            "capability_confirmation": "",
            "tool_trust_confirmation": "",
        }
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(16)

        # 卡片标题
        title_label = StrongBodyLabel("LLM模型配置")
        title_label.setFont(QFont("Microsoft YaHei", 12, QFont.Weight.Bold))
        layout.addWidget(title_label)

        # 表单布局
        form_layout = QFormLayout()
        form_layout.setSpacing(12)
        form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form_layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft)

        # Provider
        self.provider_combo = ComboBox()
        self.provider_combo.setAccessibleName("LLM provider")
        self._provider_values = []
        for provider_value, label in provider_choices():
            self.provider_combo.addItem(label)
            self._provider_values.append(provider_value)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        form_layout.addRow("模型供应商:", self.provider_combo)

        # API Base URL
        self.api_base_edit = LineEdit()
        self.api_base_edit.setAccessibleName("LLM Base URL")
        form_layout.addRow("API Base URL:", self.api_base_edit)

        self.endpoint_trust_combo = ComboBox()
        self.endpoint_trust_combo.setAccessibleName("LLM endpoint trust mode")
        self._endpoint_trust_values = ["default", "explicit", "local"]
        self.endpoint_trust_combo.addItems(
            ["供应商默认/远程 HTTPS", "自定义远程 HTTPS", "明确允许本地或私有端点"]
        )
        form_layout.addRow("端点信任:", self.endpoint_trust_combo)

        # API Key
        self.api_key_edit = PasswordLineEdit()
        self.api_key_edit.setAccessibleName("LLM API Key")
        self.api_key_edit.setPlaceholderText("输入您的 API Key")
        form_layout.addRow("API Key:", self.api_key_edit)

        # Model Name
        self.model_name_edit = LineEdit()
        self.model_name_edit.setAccessibleName("LLM model name")
        form_layout.addRow("模型名称:", self.model_name_edit)

        layout.addLayout(form_layout)

        action_row = QHBoxLayout()
        self.reset_provider_default_btn = PushButton("恢复供应商默认")
        self.reset_provider_default_btn.clicked.connect(self.reset_to_provider_default)
        action_row.addWidget(self.reset_provider_default_btn)
        action_row.addStretch()
        layout.addLayout(action_row)

        self.status_label = CaptionLabel("")
        self.status_label.setAccessibleName("LLM validation status")
        self.status_label.setStyleSheet("color: #666; padding: 4px 0;")
        layout.addWidget(self.status_label)

        # 说明文本
        description_label = CaptionLabel(
            "配置LLM模型的连接参数。\n"
            "供应商通过 LiteLLM 直接路由；OpenAI-compatible 可填写任意兼容模型和 Base URL。"
        )
        description_label.setStyleSheet("color: #666; padding: 8px 0;")
        layout.addWidget(description_label)

    def getConfig(self) -> dict:
        """获取配置"""
        provider = self._provider_values[self.provider_combo.currentIndex()]
        return {
            "provider": provider,
            "api_base": self.api_base_edit.text().strip(),
            "endpoint_trust_mode": self._endpoint_trust_values[
                self.endpoint_trust_combo.currentIndex()
            ],
            "api_key": self.api_key_edit.text().strip(),
            "model_name": self.model_name_edit.text().strip(),
            **self._profile_meta,
        }

    def setConfig(self, config: dict):
        """设置配置"""
        provider = str(config.get("provider", "openai_compatible"))
        if provider in self._provider_values:
            self.provider_combo.setCurrentIndex(self._provider_values.index(provider))
        self.api_base_edit.setText(config.get("api_base", ""))
        trust_mode = str(config.get("endpoint_trust_mode", "default"))
        if trust_mode in self._endpoint_trust_values:
            self.endpoint_trust_combo.setCurrentIndex(
                self._endpoint_trust_values.index(trust_mode)
            )
        self.api_key_edit.setText(config.get("api_key", ""))
        self.model_name_edit.setText(config.get("model_name", ""))
        for key in self._profile_meta:
            if key in config:
                self._profile_meta[key] = config[key]
        self._on_provider_changed(self.provider_combo.currentIndex())

    def _on_provider_changed(self, index: int) -> None:
        if index < 0 or index >= len(self._provider_values):
            return
        spec = provider_spec(self._provider_values[index])
        self.api_base_edit.setPlaceholderText(
            spec.default_api_base or "https://your-openai-compatible-host/v1"
        )
        self.model_name_edit.setPlaceholderText(
            self.DEFAULT_MODELS.get(spec.provider.value) or "输入任意兼容模型名称"
        )
        if spec.requires_api_base:
            self.status_label.setText("OpenAI-compatible 必须填写 Base URL")
        elif spec.default_api_base:
            self.status_label.setText(f"默认端点：{spec.default_api_base}（可填写自定义覆盖）")
        else:
            self.status_label.setText("")

    def reset_to_provider_default(self) -> None:
        """Explicitly reset endpoint/model guidance without changing the key."""
        provider = self._provider_values[self.provider_combo.currentIndex()]
        spec = provider_spec(provider)
        self.api_base_edit.setText(spec.default_api_base)
        self.model_name_edit.setText(self.DEFAULT_MODELS.get(provider, ""))


class _EmbeddingProbeWorker(QThread):
    """在后台线程探测 embedding 端点，避免阻塞界面。"""

    finished_signal = pyqtSignal(object)

    def __init__(self, model_name: str, api_key: str, api_base: str, dim: int, parent=None):
        super().__init__(parent)
        self._model_name = model_name
        self._api_key = api_key
        self._api_base = api_base
        self._dim = dim

    def run(self):
        from service.embedding_client import EmbeddingClient

        try:
            result = EmbeddingClient.probe(
                self._model_name, self._api_key, self._api_base, self._dim
            )
        except Exception as exc:  # 兜底：线程里绝不抛给 Qt
            from service.embedding_client import EmbeddingProbeResult

            result = EmbeddingProbeResult(
                False, error_kind="unknown", message=f"探测失败：{type(exc).__name__}"
            )
        self.finished_signal.emit(result)


class _EmbeddingRebuildWorker(QThread):
    """后台重建全部店铺索引。"""

    progress_signal = pyqtSignal(int, int, int)
    finished_signal = pyqtSignal(object)

    def __init__(self, service, parent=None):
        super().__init__(parent)
        self._service = service

    def run(self):
        try:
            summary = self._service.rebuild_all(
                progress=lambda done, total, shop_id: self.progress_signal.emit(
                    done, total, shop_id
                )
            )
        except Exception as exc:
            summary = {
                "shops": 0,
                "ok": 0,
                "failed": 0,
                "chunks": 0,
                "error": f"{type(exc).__name__}: {exc}",
            }
        self.finished_signal.emit(summary)


class EmbeddingConfigCard(CardWidget):
    """向量检索配置卡片：参数编辑 + 连通性自检 + 索引健康度。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.logger = get_logger("EmbeddingConfigCard")
        self._probe_worker = None
        self._rebuild_worker = None
        self._loaded_model = ""
        self._loaded_dim = 0
        self.setupUI()

    # ---------------- 界面 ----------------

    def setupUI(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(16)

        title_label = StrongBodyLabel("向量检索配置")
        title_label.setFont(QFont("Microsoft YaHei", 12, QFont.Weight.Bold))
        layout.addWidget(title_label)

        form_layout = QFormLayout()
        form_layout.setSpacing(12)
        form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form_layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft)

        self.enabled_switch = SwitchButton()
        self.enabled_switch.setAccessibleName("embedding enabled")
        self.enabled_switch.setOnText("启用")
        self.enabled_switch.setOffText("关闭")
        self.enabled_switch.checkedChanged.connect(self._refresh_draft_state)
        form_layout.addRow("启用向量检索:", self.enabled_switch)

        self.backend_combo = ComboBox()
        self.backend_combo.setAccessibleName("embedding vector backend")
        self._backend_values = list(BACKEND_LABELS.keys())
        for value in self._backend_values:
            self.backend_combo.addItem(BACKEND_LABELS[value])
        form_layout.addRow("向量库后端:", self.backend_combo)

        self.model_combo = EditableComboBox()
        self.model_combo.setAccessibleName("embedding model name")
        self.model_combo.addItems(list(SUGGESTED_MODELS))
        self.model_combo.setPlaceholderText("例如 BAAI/bge-m3")
        self.model_combo.currentTextChanged.connect(self._refresh_draft_state)
        form_layout.addRow("模型名称:", self.model_combo)

        self.api_base_edit = LineEdit()
        self.api_base_edit.setAccessibleName("embedding base url")
        self.api_base_edit.setPlaceholderText("留空则复用 LLM 的 Base URL")
        self.api_base_edit.textChanged.connect(self._refresh_draft_state)
        form_layout.addRow("API Base URL:", self.api_base_edit)

        self.api_key_edit = PasswordLineEdit()
        self.api_key_edit.setAccessibleName("embedding api key")
        self.api_key_edit.setPlaceholderText("留空则复用 LLM 的 API Key")
        self.api_key_edit.textChanged.connect(self._refresh_draft_state)
        form_layout.addRow("API Key:", self.api_key_edit)

        self.allow_local_switch = SwitchButton()
        self.allow_local_switch.setAccessibleName("embedding allow local endpoint")
        self.allow_local_switch.setOnText("允许")
        self.allow_local_switch.setOffText("禁止")
        self.allow_local_switch.checkedChanged.connect(self._refresh_draft_state)
        form_layout.addRow("允许本地端点:", self.allow_local_switch)

        self.dim_spin = SpinBox()
        self.dim_spin.setAccessibleName("embedding dimension")
        self.dim_spin.setRange(0, 8192)
        self.dim_spin.setValue(0)
        self.dim_spin.setSingleStep(64)
        self.dim_spin.valueChanged.connect(self._refresh_draft_state)
        form_layout.addRow("向量维度:", self.dim_spin)

        self.batch_spin = SpinBox()
        self.batch_spin.setAccessibleName("embedding batch size")
        self.batch_spin.setRange(1, 512)
        self.batch_spin.setValue(32)
        form_layout.addRow("批大小:", self.batch_spin)

        self.query_timeout_spin = DoubleSpinBox()
        self.query_timeout_spin.setAccessibleName("embedding query timeout")
        self.query_timeout_spin.setRange(0.1, 60.0)
        self.query_timeout_spin.setDecimals(1)
        self.query_timeout_spin.setSingleStep(0.5)
        self.query_timeout_spin.setValue(1.5)
        form_layout.addRow("查询超时(秒):", self.query_timeout_spin)

        self.build_timeout_spin = DoubleSpinBox()
        self.build_timeout_spin.setAccessibleName("embedding build timeout")
        self.build_timeout_spin.setRange(1.0, 600.0)
        self.build_timeout_spin.setDecimals(1)
        self.build_timeout_spin.setSingleStep(5.0)
        self.build_timeout_spin.setValue(60.0)
        form_layout.addRow("建库超时(秒):", self.build_timeout_spin)

        self.top_k_spin = SpinBox()
        self.top_k_spin.setAccessibleName("embedding top k")
        self.top_k_spin.setRange(1, 50)
        self.top_k_spin.setValue(5)
        form_layout.addRow("召回数量:", self.top_k_spin)

        self.min_score_spin = DoubleSpinBox()
        self.min_score_spin.setAccessibleName("embedding min score")
        self.min_score_spin.setRange(0.0, 1.0)
        self.min_score_spin.setDecimals(2)
        self.min_score_spin.setSingleStep(0.05)
        self.min_score_spin.setValue(0.35)
        form_layout.addRow("最低相似度:", self.min_score_spin)

        layout.addLayout(form_layout)

        action_row = QHBoxLayout()
        self.test_btn = PushButton("测试连接")
        self.test_btn.setIcon(FIF.CONNECT)
        self.test_btn.clicked.connect(self.onTestConnection)
        self.rebuild_btn = PushButton("重建全部索引")
        self.rebuild_btn.setIcon(FIF.SYNC)
        self.rebuild_btn.clicked.connect(self.onRebuildAll)
        self.refresh_status_btn = PushButton("刷新状态")
        self.refresh_status_btn.setIcon(FIF.UPDATE)
        self.refresh_status_btn.clicked.connect(self.refresh_status)
        action_row.addWidget(self.test_btn)
        action_row.addWidget(self.rebuild_btn)
        action_row.addWidget(self.refresh_status_btn)
        action_row.addStretch()
        layout.addLayout(action_row)

        self.status_label = CaptionLabel("")
        self.status_label.setAccessibleName("embedding status")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: #666; padding: 4px 0;")
        layout.addWidget(self.status_label)

        self.index_label = CaptionLabel("")
        self.index_label.setAccessibleName("embedding index status")
        self.index_label.setWordWrap(True)
        self.index_label.setStyleSheet("color: #666; padding: 4px 0;")
        layout.addWidget(self.index_label)

        self.env_label = CaptionLabel("")
        self.env_label.setAccessibleName("embedding env override warning")
        self.env_label.setWordWrap(True)
        self.env_label.setStyleSheet("color: #b26a00; padding: 4px 0;")
        self.env_label.setVisible(False)
        layout.addWidget(self.env_label)

        description_label = CaptionLabel(
            "向量检索用于知识库的语义召回，与聊天模型互不影响。\n"
            "API Key 与 Base URL 留空时会自动复用 LLM 的配置；"
            "更换模型或维度后需要重建索引，否则旧向量无法参与检索。"
        )
        description_label.setStyleSheet("color: #666; padding: 8px 0;")
        layout.addWidget(description_label)

    # ---------------- 读写配置 ----------------

    def getConfig(self) -> dict:
        """返回原始草稿，校验交给 normalize_settings，便于展示精确错误。"""
        return {
            "enabled": self.enabled_switch.isChecked(),
            "vector_backend": self._backend_values[self.backend_combo.currentIndex()],
            "model_name": self.model_combo.currentText().strip(),
            "api_key": self.api_key_edit.text().strip(),
            "api_base": self.api_base_edit.text().strip(),
            "allow_local_endpoint": self.allow_local_switch.isChecked(),
            "dim": self.dim_spin.value(),
            "batch_size": self.batch_spin.value(),
            "query_timeout": self.query_timeout_spin.value(),
            "build_timeout": self.build_timeout_spin.value(),
            "top_k": self.top_k_spin.value(),
            "min_score": self.min_score_spin.value(),
        }

    def setConfig(self, config_data: dict):
        """从配置回填界面，缺失字段回落到默认值。"""
        data = config_data or {}
        self.enabled_switch.setChecked(bool(data.get("enabled", False)))
        backend = str(data.get("vector_backend", "auto"))
        if backend in self._backend_values:
            self.backend_combo.setCurrentIndex(self._backend_values.index(backend))
        self.model_combo.setCurrentText(str(data.get("model_name", "") or ""))
        self.api_base_edit.setText(str(data.get("api_base", "") or ""))
        self.api_key_edit.setText(str(data.get("api_key", "") or ""))
        self.allow_local_switch.setChecked(bool(data.get("allow_local_endpoint", False)))
        self.dim_spin.setValue(int(data.get("dim", 0) or 0))
        self.batch_spin.setValue(int(data.get("batch_size", 32) or 32))
        self.query_timeout_spin.setValue(float(data.get("query_timeout", 1.5) or 1.5))
        self.build_timeout_spin.setValue(float(data.get("build_timeout", 60.0) or 60.0))
        self.top_k_spin.setValue(int(data.get("top_k", 5) or 5))
        self.min_score_spin.setValue(float(data.get("min_score", 0.35)))

        self._loaded_model = str(data.get("model_name", "") or "").strip()
        self._loaded_dim = int(data.get("dim", 0) or 0)
        self._refresh_draft_state()
        self.refresh_status()

    def model_changed(self) -> bool:
        """当前编辑的模型身份是否已偏离已保存的配置。"""
        draft = self.getConfig()
        return (
            draft["model_name"] != self._loaded_model
            or int(draft["dim"] or 0) != self._loaded_dim
        )

    # ---------------- 状态展示 ----------------

    def _refresh_draft_state(self, *args):
        draft = self.getConfig()
        state = inspect_embedding_draft(draft)
        if state["state"] == "invalid":
            self.status_label.setStyleSheet("color: #c42b1c; padding: 4px 0;")
            self.status_label.setText(f"✗ {state['message']}")
            self.test_btn.setEnabled(False)
        elif state["state"] == "disabled":
            self.status_label.setStyleSheet("color: #666; padding: 4px 0;")
            self.status_label.setText("向量检索已关闭，检索将只走关键词通道")
            self.test_btn.setEnabled(False)
        elif state["state"] == "incomplete":
            self.status_label.setStyleSheet("color: #b26a00; padding: 4px 0;")
            self.status_label.setText(f"! {state['message']}")
            self.test_btn.setEnabled(True)
        else:
            self.status_label.setStyleSheet("color: #666; padding: 4px 0;")
            self.status_label.setText("参数齐全，可点击「测试连接」验证端点")
            self.test_btn.setEnabled(True)

        overrides = env_overrides()
        if overrides:
            names = "、".join(item["env"] for item in overrides)
            self.env_label.setText(
                f"⚠ 检测到环境变量 {names}，对应字段将以环境变量为准，界面上的值不会生效"
            )
            self.env_label.setVisible(True)
        else:
            self.env_label.setVisible(False)

    def refresh_status(self):
        """读取索引健康度，不创建索引服务实例。"""
        try:
            from service.index_service import peek_index_service

            service = peek_index_service()
            if service is None:
                self.index_label.setText("索引状态：本次运行尚未启用向量检索")
                return
            status = service.status()
        except Exception as exc:
            self.index_label.setText(f"索引状态读取失败：{type(exc).__name__}")
            return

        if status.get("error") and not status.get("enabled"):
            self.index_label.setText(f"索引状态：{status['error']}")
            return

        total = status.get("chunk_total", 0)
        stale = status.get("chunk_stale", 0)
        parts = [
            f"索引：{total} 条向量 / {status.get('shop_count', 0)} 个店铺",
            f"后端 {status.get('backend') or '-'}",
        ]
        if status.get("dim"):
            parts.append(f"{status['dim']} 维")
        line = " · ".join(parts)
        if stale:
            line += f"\n⚠ 其中 {stale} 条由旧模型生成，已不参与检索，请点击「重建全部索引」"
            self.index_label.setStyleSheet("color: #b26a00; padding: 4px 0;")
        else:
            self.index_label.setStyleSheet("color: #666; padding: 4px 0;")
        self.index_label.setText(line)

    # ---------------- 动作 ----------------

    def onTestConnection(self):
        draft = self.getConfig()
        state = inspect_embedding_draft(draft)
        if state["state"] == "invalid":
            QMessageBox.warning(self, "配置错误", state["message"])
            return
        settings = state["settings"]
        if not settings.model_name:
            QMessageBox.warning(self, "配置错误", "请先填写 embedding 模型名称")
            return
        api_key, api_base = resolve_credentials(settings)
        if not api_key:
            QMessageBox.warning(self, "配置错误", "未填写 API Key，且 LLM 配置中也没有可复用的 Key")
            return

        self.test_btn.setEnabled(False)
        self.test_btn.setText("测试中...")
        self._probe_worker = _EmbeddingProbeWorker(
            settings.model_name, api_key, api_base, settings.dim, self
        )
        self._probe_worker.finished_signal.connect(self._on_probe_finished)
        self._probe_worker.start()

    def _on_probe_finished(self, result):
        self.test_btn.setEnabled(True)
        self.test_btn.setText("测试连接")
        if result.ok:
            self.status_label.setStyleSheet("color: #0f7b0f; padding: 4px 0;")
            self.status_label.setText(f"✓ {result.safe_message}")
            if not self.dim_spin.value() and result.dim:
                # 维度留空时把实测值填进去，省掉用户猜维度的一步。
                self.dim_spin.setValue(int(result.dim))
        else:
            self.status_label.setStyleSheet("color: #c42b1c; padding: 4px 0;")
            self.status_label.setText(f"✗ {result.safe_message}")

    def onRebuildAll(self):
        state = inspect_embedding_draft(self.getConfig())
        if state["state"] != "ready":
            QMessageBox.warning(self, "配置错误", "请先填写完整且有效的向量检索配置")
            return
        reply = QMessageBox.question(
            self,
            "确认重建",
            "将为所有店铺重新向量化知识库内容。\n"
            "店铺较多时会持续数分钟并产生 API 调用费用，期间检索可能变慢。\n\n是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        from service.index_service import get_index_service

        service = get_index_service()
        if not service.enabled:
            QMessageBox.warning(
                self,
                "无法重建",
                "向量检索当前未启用，请先保存配置并确认连接正常。",
            )
            return

        self.rebuild_btn.setEnabled(False)
        self.rebuild_btn.setText("重建中...")
        self._rebuild_worker = _EmbeddingRebuildWorker(service, self)
        self._rebuild_worker.progress_signal.connect(self._on_rebuild_progress)
        self._rebuild_worker.finished_signal.connect(self._on_rebuild_finished)
        self._rebuild_worker.start()

    def _on_rebuild_progress(self, done: int, total: int, shop_id: int):
        self.rebuild_btn.setText(f"重建中 {done}/{total}")

    def _on_rebuild_finished(self, summary: dict):
        self.rebuild_btn.setEnabled(True)
        self.rebuild_btn.setText("重建全部索引")
        self.refresh_status()
        if summary.get("error"):
            QMessageBox.warning(self, "重建失败", summary["error"])
            return
        message = (
            f"已重建 {summary.get('ok', 0)}/{summary.get('shops', 0)} 个店铺，"
            f"写入 {summary.get('chunks', 0)} 个分块"
        )
        if summary.get("failed"):
            message += f"；{summary['failed']} 个店铺失败，请查看日志"
            QMessageBox.warning(self, "部分店铺失败", message)
        else:
            InfoBar.success(
                title="重建完成",
                content=message,
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=3000,
                parent=self,
            )


def inspect_llm_draft(config_data: dict) -> dict:
    """Headless validation state used by the UI and its policy tests."""
    try:
        profile = build_llm_profile(
            config_data,
            require_confirmation=False,
        )
    except ProfileValidationError as exc:
        state = "unsupported" if exc.code == "unsupported_tool_capability" else "invalid"
        return {
            "state": state,
            "error": exc,
            "profile": None,
            "fingerprint": "",
            "requires_confirmation": False,
            "requires_tool_trust": False,
        }

    decision = resolve_tool_capability(profile)
    fingerprint = capability_confirmation_for(profile)
    capability_confirmed = config_data.get("capability_confirmation") == fingerprint
    tool_trust_required = requires_tool_trust_confirmation(profile)
    tool_trust_confirmed = config_data.get("tool_trust_confirmation") == fingerprint
    requires_confirmation = (
        decision.state is CapabilityState.UNKNOWN and not capability_confirmed
    ) or (tool_trust_required and not tool_trust_confirmed)
    return {
        "state": decision.state.value,
        "error": None,
        "profile": profile,
        "decision": decision,
        "fingerprint": fingerprint,
        "requires_confirmation": requires_confirmation,
        "requires_tool_trust": tool_trust_required and not tool_trust_confirmed,
    }


class PromptConfigCard(CardWidget):
    """提示词配置卡片"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUI()

    def setupUI(self):
        """设置UI"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(16)

        # 卡片标题
        title_label = StrongBodyLabel("AI提示词配置")
        title_label.setFont(QFont("Microsoft YaHei", 12, QFont.Weight.Bold))
        layout.addWidget(title_label)

        # 表单布局
        form_layout = QFormLayout()
        form_layout.setSpacing(12)
        form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form_layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft)

        # 行为指令（用户唯一可配置的字段）
        self.instructions_edit = TextEdit()
        self.instructions_edit.setPlaceholderText("输入行为指令，每行一条")
        self.instructions_edit.setMaximumHeight(200)
        form_layout.addRow("行为指令:", self.instructions_edit)

        layout.addLayout(form_layout)

        # 说明文本
        description_label = CaptionLabel(
            "配置AI助手的行为指令。\n"
            "角色描述和工具说明由系统自动管理，无需手动配置。"
        )
        description_label.setStyleSheet("color: #666; padding: 8px 0;")
        layout.addWidget(description_label)

    def getConfig(self) -> dict:
        """获取配置"""
        return {
            "instructions": [
                line.strip() for line in self.instructions_edit.toPlainText().splitlines() if line.strip()
            ]
        }

    def setConfig(self, config: dict):
        """设置配置"""
        instructions = config.get("instructions", [])
        if isinstance(instructions, list):
            self.instructions_edit.setPlainText("\n".join(instructions))
        elif isinstance(instructions, str):
            self.instructions_edit.setPlainText(instructions)


class BusinessHoursCard(CardWidget):
    """业务时间配置卡片"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setupUI()

    def setupUI(self):
        """设置UI"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(16)

        # 卡片标题
        title_label = StrongBodyLabel("业务时间设置")
        title_label.setFont(QFont("Microsoft YaHei", 12, QFont.Weight.Bold))
        layout.addWidget(title_label)

        # 表单布局
        form_layout = QFormLayout()
        form_layout.setSpacing(12)
        form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form_layout.setFormAlignment(Qt.AlignmentFlag.AlignLeft)

        # 开始时间
        self.start_time_picker = TimePicker()
        self.start_time_picker.setTime(QTime(8, 0))  # 默认8:00
        form_layout.addRow("开始时间:", self.start_time_picker)

        # 结束时间
        self.end_time_picker = TimePicker()
        self.end_time_picker.setTime(QTime(23, 0))  # 默认23:00
        form_layout.addRow("结束时间:", self.end_time_picker)

        layout.addLayout(form_layout)

        # 说明文本
        description_label = CaptionLabel(
            "设置AI客服的工作时间。在工作时间内，系统将自动响应客户消息。\n"
            "在非工作时间，系统将不会自动回复。"
        )
        description_label.setStyleSheet("color: #666; padding: 8px 0;")
        layout.addWidget(description_label)

    def getConfig(self) -> dict:
        """获取配置"""
        return {
            "businessHours": {
                "start": self.start_time_picker.getTime().toString("HH:mm"),
                "end": self.end_time_picker.getTime().toString("HH:mm")
            },
            "business_hours": {
                "start": self.start_time_picker.getTime().toString("HH:mm"),
                "end": self.end_time_picker.getTime().toString("HH:mm")
            }
        }

    def setConfig(self, config: dict):
        """设置配置"""
        # 支持新旧配置格式
        business_hours = config.get("businessHours", config.get("business_hours", {}))

        # 解析开始时间
        start_time_str = business_hours.get("start", "08:00")
        start_time = QTime.fromString(start_time_str, "HH:mm")
        if start_time.isValid():
            self.start_time_picker.setTime(start_time)

        # 解析结束时间
        end_time_str = business_hours.get("end", "23:00")
        end_time = QTime.fromString(end_time_str, "HH:mm")
        if end_time.isValid():
            self.end_time_picker.setTime(end_time)


class SettingUI(QFrame):
    """设置界面"""

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.logger = get_logger("SettingUI")
        self._embedding_needs_rebuild = False
        self.setupUI()
        self.loadConfig()

        # 设置对象名
        self.setObjectName("设置")

    def setupUI(self):
        """设置主界面UI"""
        # 主布局
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(30, 30, 30, 30)
        main_layout.setSpacing(25)

        # 创建头部区域
        header_widget = self.createHeaderWidget()

        # 创建内容区域
        content_widget = self.createContentWidget()

        # 连接按钮信号
        self.save_btn.clicked.connect(self.onSaveConfig)
        self.reset_btn.clicked.connect(self.onResetConfig)

        # 添加到主布局
        main_layout.addWidget(header_widget)
        main_layout.addWidget(content_widget, 1)

    def createHeaderWidget(self):
        """创建头部区域"""
        header_widget = QWidget()
        header_layout = QHBoxLayout(header_widget)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(20)

        # 标题
        title_label = SubtitleLabel("系统设置")
        title_label.setFont(QFont("Microsoft YaHei", 18, QFont.Weight.Bold))

        # 描述
        description_label = CaptionLabel("配置AI客服的基本参数和工作时间")
        description_label.setStyleSheet("color: #666;")

        # 左侧标题区域
        title_area = QWidget()
        title_layout = QVBoxLayout(title_area)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(5)
        title_layout.addWidget(title_label)
        title_layout.addWidget(description_label)

        # 按钮区域
        buttons_widget = QWidget()
        buttons_layout = QHBoxLayout(buttons_widget)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        buttons_layout.setSpacing(10)

        # 重置按钮
        self.reset_btn = PushButton("重置")
        self.reset_btn.setIcon(FIF.UPDATE)
        self.reset_btn.setFixedSize(80, 40)

        # 保存按钮
        self.save_btn = PrimaryPushButton("保存")
        self.save_btn.setIcon(FIF.SAVE)
        self.save_btn.setFixedSize(100, 40)

        buttons_layout.addWidget(self.reset_btn)
        buttons_layout.addWidget(self.save_btn)

        # 添加到头部布局
        header_layout.addWidget(title_area)
        header_layout.addStretch()
        header_layout.addWidget(buttons_widget)

        return header_widget

    def createContentWidget(self):
        """创建内容区域"""
        # 滚动区域
        scroll_area = ScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        # 去除边框
        scroll_area.setStyleSheet("""
            ScrollArea {
                border: none;
                background-color: transparent;
            }
        """)

        # 内容容器
        content_container = QWidget()
        content_layout = QVBoxLayout(content_container)
        content_layout.setSpacing(20)
        content_layout.setContentsMargins(20, 20, 20, 20)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # 创建配置卡片
        self.llm_config_card = LLMConfigCard()
        self.embedding_config_card = EmbeddingConfigCard()
        self.prompt_config_card = PromptConfigCard()
        self.business_hours_card = BusinessHoursCard()

        # 添加到布局
        content_layout.addWidget(self.llm_config_card)
        content_layout.addWidget(self.embedding_config_card)
        content_layout.addWidget(self.prompt_config_card)
        content_layout.addWidget(self.business_hours_card)
        content_layout.addStretch()

        # 设置容器样式
        content_container.setStyleSheet("""
            QWidget {
                background-color: transparent;
                border: none;
            }
        """)

        scroll_area.setWidget(content_container)

        return scroll_area

    def loadConfig(self):
        """从config模块加载配置"""
        try:
            # 从配置模块获取各个配置项
            loaded_config = {
                "llm": {
                    "provider": config.get("llm.provider", "openai_compatible"),
                    "api_base": config.get("llm.api_base", ""),
                    "api_key": config.get("llm.api_key", ""),
                    "model_name": config.get("llm.model_name", ""),
                    "endpoint_trust_mode": config.get("llm.endpoint_trust_mode", "default"),
                    "tool_policy": config.get("llm.tool_policy", "enabled"),
                    "capability_confirmation": config.get("llm.capability_confirmation", ""),
                    "tool_trust_confirmation": config.get("llm.tool_trust_confirmation", ""),
                },
                "prompt": {
                    "instructions": config.get("prompt.instructions", [])
                },
                "embedding": config.get("embedding", {}) or {},
                "business_hours": {
                    "start": config.get("business_hours.start", "08:00"),
                    "end": config.get("business_hours.end", "23:00")
                }
            }

            # 验证并设置配置
            self._validateAndSetConfig(loaded_config)
            self.logger.info("配置加载成功")

        except Exception as e:
            self.logger.error(f"加载配置失败: error_type={type(e).__name__}")
            QMessageBox.warning(self, "加载失败", "加载配置失败，请检查配置文件后重试")
            self._loadDefaultConfig()

    def _loadDefaultConfig(self):
        """加载默认配置"""
        # 使用 config_base 作为基础配置
        default_config = config_base.copy()

        self._validateAndSetConfig(default_config)
        self.logger.info("已加载默认配置")

    def _validateAndSetConfig(self, config_data):
        """验证并设置配置"""
        # 确保必要的字段存在
        validated_config = {
            "llm": config_data.get("llm", {
                "provider": "openai_compatible",
                "api_base": "",
                "api_key": "",
                "model_name": "",
                "endpoint_trust_mode": "default",
                "tool_policy": "enabled",
                "capability_confirmation": "",
                "tool_trust_confirmation": "",
            }),
            "prompt": config_data.get("prompt", {
                "instructions": []
            }),
            "embedding": config_data.get("embedding", {}) or {},
            "business_hours": config_data.get("business_hours", {"start": "08:00", "end": "23:00"})
        }

        # 验证business_hours格式
        business_hours = validated_config["business_hours"]
        if not isinstance(business_hours, dict):
            business_hours = {"start": "08:00", "end": "23:00"}
            validated_config["business_hours"] = business_hours

        if "start" not in business_hours:
            business_hours["start"] = "08:00"
        if "end" not in business_hours:
            business_hours["end"] = "23:00"

        # 设置到界面
        self.llm_config_card.setConfig(validated_config["llm"])
        self.embedding_config_card.setConfig(validated_config["embedding"])
        self.prompt_config_card.setConfig(validated_config["prompt"])

        # 处理业务时间配置
        business_hours_config = validated_config["business_hours"]
        self.business_hours_card.setConfig({"business_hours": business_hours_config})

    def _confirm_llm_profile(self, llm_config: dict, validation: dict) -> bool:
        if not validation["requires_confirmation"]:
            return True
        decision = validation.get("decision")
        provider_name = decision.provider.value if decision else llm_config.get("provider", "")
        model_name = llm_config.get("model_name", "")
        message = (
            f"{provider_name} / {model_name} 的工具调用能力或端点信任尚未验证。\n"
            "只有确认当前供应商、模型、Base URL 和工具策略后，才会启用并保存。\n"
            "取消将保留当前有效配置，编辑内容只作为未确认草稿。"
        )
        reply = QMessageBox.question(
            self,
            "确认模型能力与端点信任",
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self.llm_config_card.status_label.setText("未确认：当前草稿不会启用")
            return False
        fingerprint = validation["fingerprint"]
        llm_config["capability_confirmation"] = fingerprint
        if validation["requires_tool_trust"]:
            llm_config["tool_trust_confirmation"] = fingerprint
        return True

    def _validate_llm_for_save(self, llm_config: dict) -> dict | None:
        validation = inspect_llm_draft(llm_config)
        if validation["state"] in {"invalid", "unsupported"}:
            error = validation["error"]
            self.llm_config_card.status_label.setText(error.safe_message)
            QMessageBox.warning(self, "LLM 配置错误", error.safe_message)
            return None
        if not self._confirm_llm_profile(llm_config, validation):
            return None
        try:
            profile = build_llm_profile(llm_config)
        except ProfileValidationError as exc:
            self.llm_config_card.status_label.setText(exc.safe_message)
            QMessageBox.warning(self, "LLM 配置错误", exc.safe_message)
            return None
        llm_config.update(
            {
                "provider": profile.provider.value,
                "endpoint_trust_mode": profile.endpoint_trust_mode.value,
                "tool_policy": profile.tool_policy.value,
                "capability_confirmation": profile.capability_confirmation,
                "tool_trust_confirmation": profile.tool_trust_confirmation,
            }
        )
        self.llm_config_card.status_label.setText(
            f"已验证：{profile.provider.value} / {profile.model_name}"
        )
        return llm_config

    def _validate_embedding_for_save(self) -> dict | None:
        """校验向量配置；换模型/维度时二次确认并提示重建索引。"""
        draft = self.embedding_config_card.getConfig()
        try:
            settings = normalize_settings(draft)
        except EmbeddingSettingsError as exc:
            self.embedding_config_card.status_label.setStyleSheet(
                "color: #c42b1c; padding: 4px 0;"
            )
            self.embedding_config_card.status_label.setText(f"✗ {exc.safe_message}")
            QMessageBox.warning(self, "向量检索配置错误", exc.safe_message)
            return None

        if self.embedding_config_card.model_changed():
            previous = self.embedding_config_card._loaded_model or "（未配置）"
            message = (
                f"embedding 模型身份已变更：\n"
                f"  原：{previous} / {self.embedding_config_card._loaded_dim or '自动'} 维\n"
                f"  新：{settings.model_name or '（空）'} / {settings.dim or '自动'} 维\n\n"
                "已建立的向量由旧模型生成，与新模型不可比，保存后将停止参与检索。\n"
                "保存后请到知识库或本卡片点击「重建全部索引」，否则语义检索会失效。\n\n"
                "确认保存？"
            )
            reply = QMessageBox.question(
                self,
                "确认更换向量模型",
                message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.embedding_config_card.status_label.setText(
                    "未保存：向量模型变更未确认"
                )
                return None
            self._embedding_needs_rebuild = True

        return settings.to_config_dict()

    def _apply_embedding_runtime(self) -> None:
        """保存后让运行中的索引服务立刻读取新配置。"""
        try:
            from service.index_service import peek_index_service

            service = peek_index_service()
            if service is not None:
                service.refresh()
                self.logger.info("索引服务已按新配置刷新")
        except Exception as exc:
            self.logger.warning(
                f"刷新索引服务失败: error_type={type(exc).__name__}, error={exc}"
            )
        self.embedding_config_card.setConfig(
            config.get("embedding", {}) or {}
        )

    def onSaveConfig(self):
        """保存配置到config模块"""
        try:
            # 获取各配置卡片的配置
            llm_config = self.llm_config_card.getConfig()
            llm_config = self._validate_llm_for_save(llm_config)
            if llm_config is None:
                return
            embedding_config = self._validate_embedding_for_save()
            if embedding_config is None:
                return
            prompt_config = self.prompt_config_card.getConfig()
            business_config = self.business_hours_card.getConfig()

            # 合并配置为新的结构
            new_config = {
                "llm": llm_config,
                "embedding": embedding_config,
                "prompt": prompt_config,
                "business_hours": business_config.get("businessHours", {"start": "08:00", "end": "23:00"}),
                # 保持与旧配置的兼容性
                "db_path": config.get("db_path") or "./temp/channel_shop.db"
            }

            # 验证时间设置
            start_time = self.business_hours_card.start_time_picker.getTime()
            end_time = self.business_hours_card.end_time_picker.getTime()

            if start_time == end_time:
                QMessageBox.warning(self, "时间设置错误", "开始时间和结束时间不能相同！")
                return

            # 使用config模块保存配置
            config.update(new_config, save=True)

            self._apply_embedding_runtime()
            self.logger.info("配置保存成功")

            if self._embedding_needs_rebuild:
                self._embedding_needs_rebuild = False
                InfoBar.warning(
                    title="需要重建索引",
                    content="向量模型已变更，请点击「重建全部索引」恢复语义检索。",
                    orient=Qt.Orientation.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP,
                    duration=5000,
                    parent=self
                )
                return

            # 显示成功消息
            InfoBar.success(
                title="保存成功",
                content="配置已保存；正在运行的账号将在下次停止并重新启动后使用新模型。",
                orient=Qt.Orientation.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2000,
                parent=self
            )

        except Exception as e:
            self.logger.error(f"保存配置失败: error_type={type(e).__name__}")
            safe_message = getattr(e, "safe_message", "配置保存失败，请检查配置后重试")
            QMessageBox.critical(self, "保存失败", safe_message)

    def onResetConfig(self):
        """重置配置"""
        reply = QMessageBox.question(
            self,
            "确认重置",
            "确定要重置所有配置吗？\n这将重新加载配置文件中的原始设置。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )

        if reply == QMessageBox.StandardButton.Yes:
            try:
                # 使用config模块重新加载配置文件
                config.reload()
                self.loadConfig()
                self.logger.info("配置已重置")

                InfoBar.success(
                    title="重置成功",
                    content="配置已重置为配置文件中的设置！",
                    orient=Qt.Orientation.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP,
                    duration=2000,
                    parent=self
                )
            except Exception as e:
                self.logger.error(f"重置配置失败: error_type={type(e).__name__}")
                QMessageBox.critical(self, "重置失败", "重置配置失败，请检查配置文件后重试")


