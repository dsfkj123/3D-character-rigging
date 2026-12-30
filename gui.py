"""模型绑骨 / 动作 / 渲染工具链的 PySide6 界面。

覆盖现有的全部脚本：
    batch_rig.py            绑定骨骼（model/*.glb -> model/rigged/*.blend）
    batch_render.py         渲染预览图（骨架 / 权重 / 裙摆扇区 / 形变测试）
    batch_animate.py        套动作 + 裙摆跟随 + 导出 GLB
    make_test_actions.py    生成程序化测试动作

启动：
    .\\venv\\Scripts\\python.exe gui.py
自检（无窗口，仅确认界面能构建）：
    .\\venv\\Scripts\\python.exe gui.py --self-check
"""

import functools
import http.server
import json
import os
import struct
import sys
import threading
from urllib.parse import quote

# QtWebEngine 在部分 Windows 显卡上会刷 SharedImageManager 报错、预览黑屏，
# 关掉 GPU 合成并压低 Chromium 日志；必须在导入 QtWebEngine 之前设置。
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "--disable-gpu-compositing --disable-features=UseSkiaRenderer"
    " --enable-logging=stderr --log-level=3",
)

from PySide6.QtCore import QProcess, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

APP_QSS = """
QWidget { background: #14181c; color: #d6dde4; font-family: "Microsoft YaHei UI", "Segoe UI"; font-size: 13px; }
QLabel#title { font-size: 18px; font-weight: 600; color: #f0f4f8; }
QLabel#subtitle { color: #7b8694; }
QLabel#status { color: #8fb6d8; padding-right: 6px; }
QGroupBox { border: 1px solid #272e36; border-radius: 6px; margin-top: 12px; padding: 10px 10px 8px 10px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #98a5b3; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QListWidget {
    background: #1a1f24; border: 1px solid #2d353d; border-radius: 4px; padding: 5px 8px;
    selection-background-color: #3d6f9c; selection-color: #ffffff;
}
QLineEdit:focus, QListWidget:focus, QPlainTextEdit:focus, QSpinBox:focus,
QDoubleSpinBox:focus, QComboBox:focus { border: 1px solid #4a7fac; }
QListWidget::item { padding: 3px 2px; }
QListWidget::item:hover { background: #222a32; }
QPushButton { background: #232a31; border: 1px solid #333c45; border-radius: 4px; padding: 5px 14px; }
QPushButton:hover { background: #2b333b; }
QPushButton:pressed { background: #1d2329; }
QPushButton:disabled { color: #5b656f; border-color: #262d34; background: #191e23; }
QPushButton#primary { background: #3d6f9c; border-color: #3d6f9c; color: #f2f7fb; font-weight: 600; }
QPushButton#primary:hover { background: #4a83b5; }
QPushButton#primary:disabled { background: #2b4054; border-color: #2b4054; color: #8195a7; }
QTabWidget::pane { border: 1px solid #272e36; border-radius: 6px; top: -1px; }
QTabBar::tab {
    background: transparent; color: #7b8694; padding: 7px 14px; margin-right: 2px;
    border-bottom: 2px solid transparent;
}
QTabBar::tab:hover { color: #c3cfda; }
QTabBar::tab:selected { color: #eef4f9; border-bottom: 2px solid #3d6f9c; }
QCheckBox::indicator { width: 14px; height: 14px; border-radius: 3px; border: 1px solid #3a444f; background: #1a1f24; }
QCheckBox::indicator:hover { border-color: #4a7fac; }
QCheckBox::indicator:checked { background: #3d6f9c; border-color: #3d6f9c; }
QScrollBar:vertical { width: 9px; background: transparent; margin: 2px; }
QScrollBar::handle:vertical { background: #2e3740; border-radius: 4px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #3d4954; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QSplitter::handle { background: #272e36; height: 4px; }
"""

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL_DIR = os.path.join(ROOT, "model")
RIGGED_DIR = os.path.join(MODEL_DIR, "rigged")
ACTIONS_DIR = os.path.join(MODEL_DIR, "actions")
DEFAULT_BLENDER = r"G:\blender\blender.exe"

TEST_CLIPS = ["idle", "walk", "run", "jump", "wave"]


def scan(directory, suffixes):
    if not os.path.isdir(directory):
        return []
    return sorted(
        filename for filename in os.listdir(directory) if filename.lower().endswith(suffixes)
    )


def default_paths():
    return {"model": MODEL_DIR, "rigged": RIGGED_DIR, "actions": ACTIONS_DIR}


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


class LocalServer:
    """起一个只读的本地 http 服务，浏览器组件才能用 fetch 加载 GLB（file:// 会被拦）。"""

    def __init__(self, root):
        handler = functools.partial(_QuietHandler, directory=root)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}/{path}"


def glb_animation_names(path):
    """直接读 GLB 的 JSON 块拿动画名，不启动 Blender。"""
    try:
        with open(path, "rb") as handle:
            magic, _version, length = struct.unpack("<4sII", handle.read(12))
            if magic != b"glTF":
                return []
            while handle.tell() < length:
                chunk_length, chunk_type = struct.unpack("<I4s", handle.read(8))
                data = handle.read(chunk_length)
                if chunk_type == b"JSON":
                    payload = json.loads(data.decode("utf-8"))
                    return [
                        animation.get("name") or f"clip{index}"
                        for index, animation in enumerate(payload.get("animations", []))
                    ]
    except (OSError, struct.error, ValueError):
        return []
    return []


class CheckList(QListWidget):
    """带勾选框的列表，方便多选。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionMode(QListWidget.NoSelection)

    def fill(self, items, checked=True):
        self.clear()
        for item in items:
            entry = QListWidgetItem(item)
            entry.setFlags(entry.flags() | Qt.ItemIsUserCheckable)
            entry.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            self.addItem(entry)

    def checked(self):
        return [
            self.item(index).text()
            for index in range(self.count())
            if self.item(index).checkState() == Qt.Checked
        ]

    def set_all(self, checked):
        for index in range(self.count()):
            self.item(index).setCheckState(Qt.Checked if checked else Qt.Unchecked)


class TaskTab(QWidget):
    SCRIPT = ""
    TITLE = ""

    def __init__(self, parent=None, paths=default_paths):
        super().__init__(parent)
        self.p = paths
        self.box = QVBoxLayout(self)

    def script(self):
        return self.SCRIPT

    def args(self):
        return []


class RigTab(TaskTab):
    SCRIPT = "batch_rig.py"
    TITLE = "绑定骨骼"

    def __init__(self, parent=None, paths=default_paths):
        super().__init__(parent, paths)
        self.box.addWidget(QLabel("选择要绑骨的 glb（来自 model 目录）："))
        self.list = CheckList()
        self.box.addWidget(self.list, 1)

        row = QHBoxLayout()
        for text, slot in (("刷新", self.refresh), ("全选", lambda: self.list.set_all(True)),
                           ("全不选", lambda: self.list.set_all(False))):
            button = QPushButton(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        self.box.addLayout(row)
        self.box.addWidget(QLabel("输出：model/rigged/<名字>_rigged.blend"))
        self.refresh()

    def refresh(self):
        self.list.fill(scan(self.p()["model"], (".glb", ".gltf")), checked=False)

    def args(self):
        return [os.path.join(self.p()["model"], name) for name in self.list.checked()]


class PreviewTab(TaskTab):
    SCRIPT = "batch_render.py"
    TITLE = "预览图"

    def __init__(self, parent=None, paths=default_paths):
        super().__init__(parent, paths)
        self.box.addWidget(QLabel("选择已绑骨的 blend（model/rigged）："))
        self.list = CheckList()
        self.box.addWidget(self.list, 1)
        row = QHBoxLayout()
        for text, slot in (("刷新", self.refresh), ("全选", lambda: self.list.set_all(True)),
                           ("全不选", lambda: self.list.set_all(False))):
            button = QPushButton(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        self.box.addLayout(row)
        self.box.addWidget(QLabel("输出：model/preview/<模型>/（无裙摆的模型只出整体图）"))
        self.refresh()

    def refresh(self):
        self.list.fill(scan(self.p()["rigged"], (".blend",)), checked=False)

    def args(self):
        return [os.path.join(self.p()["rigged"], name) for name in self.list.checked()]


class AnimateTab(TaskTab):
    SCRIPT = "batch_animate.py"
    TITLE = "套动作导出 GLB"

    def __init__(self, parent=None, paths=default_paths):
        super().__init__(parent, paths)
        self.sources = []

        box = QGroupBox("动作源（.fbx / .bvh / .glb / .blend，可多选）")
        layout = QVBoxLayout(box)
        self.source_label = QLabel("未选择")
        self.source_label.setWordWrap(True)
        layout.addWidget(self.source_label)
        row = QHBoxLayout()
        add = QPushButton("添加文件…")
        add.clicked.connect(self.pick_sources)
        clear = QPushButton("清空")
        clear.clicked.connect(self.clear_sources)
        row.addWidget(add)
        row.addWidget(clear)
        row.addStretch(1)
        layout.addLayout(row)
        self.box.addWidget(box)

        group = QGroupBox("目标模型（model/rigged）")
        layout = QVBoxLayout(group)
        self.list = CheckList()
        layout.addWidget(self.list)
        row = QHBoxLayout()
        for text, slot in (("刷新", self.refresh), ("全选", lambda: self.list.set_all(True)),
                           ("全不选", lambda: self.list.set_all(False))):
            button = QPushButton(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        self.box.addWidget(group, 1)

        form = QFormLayout()
        self.amplitude = QDoubleSpinBox()
        self.amplitude.setRange(0.0, 30.0)
        self.amplitude.setValue(7.0)
        self.amplitude.setSuffix(" °")
        form.addRow("裙摆最大摆角", self.amplitude)

        self.lag = QSpinBox()
        self.lag.setRange(0, 10)
        self.lag.setValue(2)
        form.addRow("裙摆滞后帧数", self.lag)

        self.no_sway = QCheckBox("不加裙摆摆动")
        self.in_place = QCheckBox("去掉水平位移（原地动作）")
        self.in_place.setChecked(True)
        self.all_clips = QCheckBox("导入源里的全部片段（合成一个多动画 GLB）")
        self.keep_blend = QCheckBox("同时保存 blend")
        self.verify = QCheckBox("导出后回读自检")
        for widget in (self.no_sway, self.in_place, self.all_clips, self.keep_blend, self.verify):
            form.addRow("", widget)
        self.box.addLayout(form)
        hint = QLabel("输出：output/<模型>_<动作>.glb（全库模式文件名追加 _all，内含多条动画）")
        hint.setObjectName("subtitle")
        self.box.addWidget(hint)
        self.refresh()

    def refresh(self):
        self.list.fill(
            [name[: -len("_rigged.blend")] for name in scan(RIGGED_DIR, ("_rigged.blend",))],
            checked=False,
        )

    def pick_sources(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择动作文件", self.p()["model"], "动作 (*.fbx *.bvh *.glb *.gltf *.blend)"
        )
        if files:
            self.sources = files
            self.source_label.setText("\n".join(os.path.basename(path) for path in files))

    def clear_sources(self):
        self.sources = []
        self.source_label.setText("未选择")

    def args(self):
        if not self.sources:
            return []
        argv = ["--source", *self.sources, "--models", *self.list.checked()]
        argv += ["--amplitude", f"{self.amplitude.value():.1f}", "--lag", str(self.lag.value())]
        if self.no_sway.isChecked():
            argv.append("--no-sway")
        if self.in_place.isChecked():
            argv.append("--in-place")
        if self.all_clips.isChecked():
            argv.append("--all-clips")
        if self.keep_blend.isChecked():
            argv.append("--keep-blend")
        if self.verify.isChecked():
            argv.append("--verify")
        return argv


class PlayerTab(TaskTab):
    """内置动画预览：QWebEngineView 套本地 three.js 播放器，可切片段。"""

    TITLE = "动画预览"

    def __init__(self, parent=None, paths=default_paths, server=None):
        super().__init__(parent, paths)
        self.server = server
        self.view = None
        self.on_update = None

        form = QFormLayout()
        self.model = QComboBox()
        self.model.currentIndexChanged.connect(self.on_model_changed)
        form.addRow("模型 GLB", self.model)
        self.clip = QComboBox()
        self.clip.currentIndexChanged.connect(self.apply_clip)
        form.addRow("动作片段", self.clip)
        self.box.addLayout(form)

        row = QHBoxLayout()
        load = QPushButton("加载播放")
        load.clicked.connect(self.load_scene)
        self.bones = QCheckBox("显示骨骼")
        self.bones.toggled.connect(self.load_scene)
        row.addWidget(load)
        row.addWidget(self.bones)
        row.addStretch(1)
        self.box.addLayout(row)

        self.note = QLabel("")
        self.note.setObjectName("subtitle")
        self.box.addWidget(self.note)

        try:
            from PySide6.QtWebEngineWidgets import QWebEngineView

            self.view = QWebEngineView()
            self.box.addWidget(self.view, 1)
        except ImportError:
            self.box.addWidget(QLabel("当前 Python 环境缺少 QtWebEngine，无法内置播放"))

        self.refresh()

    def refresh(self):
        self.model.blockSignals(True)
        self.model.clear()
        folder = os.path.join(ROOT, "output")
        self.model.addItems(scan(folder, (".glb", ".gltf")))
        self.model.blockSignals(False)
        self.on_model_changed()

    def current_model_path(self):
        name = self.model.currentText()
        return os.path.join(ROOT, "output", name) if name else ""

    def on_model_changed(self):
        self.clip.blockSignals(True)
        self.clip.clear()
        path = self.current_model_path()
        names = glb_animation_names(path) if path else []
        self.clip.addItems(names)
        # 默认选第一段真实动作，别停在 T-pose
        default = next((i for i, name in enumerate(names) if "tpose" not in name.lower()), 0)
        if names:
            self.clip.setCurrentIndex(default)
        self.clip.blockSignals(False)
        self.note.setText(f"{len(names)} 段片段" if names else "没读到动画")
        if self.on_update:
            self.on_update()

    def scene_url(self):
        path = self.current_model_path()
        if not path or not self.server:
            return ""
        relative = os.path.relpath(path, ROOT).replace(os.sep, "/")
        # 页面在 /three_viewer/ 下，必须用服务器根路径，否则会拼成 three_viewer/output/...
        query = "model=/" + quote(relative, safe="/")
        if self.clip.currentText():
            query += f"&clip={quote(self.clip.currentText())}"
        if self.bones.isChecked():
            query += "&skeleton=1"
        return self.server.url(f"three_viewer/index.html?{query}")

    def apply_clip(self):
        """换片段时直接调页面里的 playClip，不用重新加载模型。"""
        if self.view is None:
            return
        name = self.clip.currentText()
        if not name:
            return
        self.view.page().runJavaScript(
            f"window.__playClip && window.__playClip({json.dumps(name)})"
        )
        self.note.setText(f"正在播放：{name}")
        if self.on_update:
            self.on_update()

    def load_scene(self):
        if self.view is None:
            return
        url = self.scene_url()
        if not url:
            self.note.setText("没有可播放的 GLB（先把导出的文件放进 output）")
            return
        self.view.setUrl(QUrl(url))
        self.view.loadFinished.connect(self.on_loaded)
        self.note.setText("正在加载…")

    def on_loaded(self, ok):
        if not ok:
            self.note.setText("页面加载失败")
            return
        self.apply_clip()
        # 页面里实际在播的片段可能和下拉框不同（无 clip 参数时会自动挑一段），同步回来
        self.view.page().runJavaScript("window.__currentClip || ''", self.sync_clip)

    def sync_clip(self, name):
        if not name:
            return
        index = self.clip.findText(name)
        if index >= 0 and index != self.clip.currentIndex():
            self.clip.blockSignals(True)
            self.clip.setCurrentIndex(index)
            self.clip.blockSignals(False)
        self.note.setText(f"正在播放：{name}")
        if self.on_update:
            self.on_update()


class TestActionTab(TaskTab):
    SCRIPT = "make_test_actions.py"
    TITLE = "生成测试动作"

    def __init__(self, parent=None, paths=default_paths):
        super().__init__(parent, paths)
        form = QFormLayout()
        self.model = QComboBox()
        form.addRow("源模型", self.model)
        self.box.addLayout(form)
        self.clips = CheckList()
        self.clips.fill(TEST_CLIPS)
        self.box.addWidget(self.clips, 1)
        row = QHBoxLayout()
        refresh = QPushButton("刷新模型")
        refresh.clicked.connect(self.refresh)
        row.addWidget(refresh)
        row.addStretch(1)
        self.box.addLayout(row)
        self.box.addWidget(QLabel("输出：model/actions/<动作名>.blend"))
        self.refresh()

    def refresh(self):
        self.model.clear()
        self.model.addItems(
            [name[: -len("_rigged.blend")] for name in scan(self.p()["rigged"], ("_rigged.blend",))]
        )

    def args(self):
        clips = self.clips.checked()
        if not clips or not self.model.currentText():
            return []
        return ["--model", self.model.currentText(), "--only", *clips]


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("模型工具链 · 绑骨 / 动作 / 预览")
        self.resize(1180, 820)
        self.setStyleSheet(APP_QSS)
        self.process = None

        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)
        self.setCentralWidget(central)

        header = QWidget()
        head_layout = QVBoxLayout(header)
        head_layout.setContentsMargins(2, 0, 2, 0)
        head_layout.setSpacing(2)
        title = QLabel("模型工具链")
        title.setObjectName("title")
        subtitle = QLabel("绑定骨骼 → 预览校验 → 套动作（单段 / 全库）→ 动画预览，全部调用本地 Blender")
        subtitle.setObjectName("subtitle")
        head_layout.addWidget(title)
        head_layout.addWidget(subtitle)
        outer.addWidget(header)

        paths = QGroupBox("路径")
        form = QFormLayout(paths)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.blender = QLineEdit(DEFAULT_BLENDER)
        self.model_root = QLineEdit(MODEL_DIR)
        browse_root = QPushButton("浏览…")
        browse_root.clicked.connect(self.pick_model_root)
        root_row = QHBoxLayout()
        root_row.setContentsMargins(0, 0, 0, 0)
        root_row.addWidget(self.model_root, 1)
        root_row.addWidget(browse_root)
        root_holder = QWidget()
        root_holder.setLayout(root_row)
        form.addRow("模型目录", root_holder)
        form.addRow("Blender", self.blender)
        outer.addWidget(paths)

        self.server = LocalServer(ROOT)

        self.tabs = QTabWidget()
        self.rig_tab = RigTab(paths=self.get_paths)
        self.preview_tab = PreviewTab(paths=self.get_paths)
        self.animate_tab = AnimateTab(paths=self.get_paths)
        self.actions_tab = TestActionTab(paths=self.get_paths)
        self.player_tab = PlayerTab(paths=self.get_paths, server=self.server)
        self.player_tab.on_update = self.update_command
        for tab in (self.rig_tab, self.preview_tab, self.animate_tab,
                    self.actions_tab, self.player_tab):
            self.tabs.addTab(tab, tab.TITLE)

        command_box = QGroupBox("将要执行的命令")
        layout = QVBoxLayout(command_box)
        layout.setSpacing(8)
        self.command = QLineEdit()
        self.command.setReadOnly(True)
        layout.addWidget(self.command)

        row = QHBoxLayout()
        update = QPushButton("刷新命令")
        update.clicked.connect(self.update_command)
        copy = QPushButton("复制")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.command.text()))
        open_output = QPushButton("打开输出目录")
        open_output.clicked.connect(self.open_output_dir)
        self.run_button = QPushButton("开始执行")
        self.run_button.setObjectName("primary")
        self.run_button.clicked.connect(self.run)
        self.stop_button = QPushButton("停止")
        self.stop_button.clicked.connect(self.stop)
        self.stop_button.setEnabled(False)
        self.status = QLabel("空闲")
        self.status.setObjectName("status")
        for widget in (update, copy, open_output, self.run_button, self.stop_button):
            row.addWidget(widget)
        row.addStretch(1)
        row.addWidget(self.status)
        layout.addLayout(row)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(4000)
        self.log.setPlaceholderText("Blender 输出会实时显示在这里")
        self.log.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")

        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(8)
        bottom_layout.addWidget(command_box)
        bottom_layout.addWidget(self.log, 1)

        splitter = QSplitter(Qt.Vertical)
        splitter.addWidget(self.tabs)
        splitter.addWidget(bottom)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([460, 320])
        outer.addWidget(splitter, 1)

        self.tabs.currentChanged.connect(self.update_command)
        self.update_command()

    def current_tab(self):
        return self.tabs.currentWidget()

    def output_dir(self):
        path = os.path.join(ROOT, "output")
        os.makedirs(path, exist_ok=True)
        return path

    def open_output_dir(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.output_dir()))

    def get_paths(self):
        root = self.model_root.text().strip() or MODEL_DIR
        return {
            "model": root,
            "rigged": os.path.join(root, "rigged"),
            "actions": os.path.join(root, "actions"),
        }

    def pick_model_root(self):
        folder = QFileDialog.getExistingDirectory(self, "选择模型目录", self.get_paths()["model"])
        if folder:
            self.model_root.setText(folder)
            for tab in (self.rig_tab, self.preview_tab, self.animate_tab,
                        self.actions_tab, self.player_tab):
                tab.refresh()
            self.update_command()

    def update_command(self):
        tab = self.current_tab()
        if isinstance(tab, PlayerTab):
            self.command.setText(tab.scene_url() or "（output 里还没有 GLB）")
            return
        args = tab.args() if tab else []
        if not args:
            self.command.setText("（请先在当前页选择输入）")
            return
        self.command.setText(
            " ".join([f'"{self.blender.text()}"', "-b", "--python", tab.script(), "--"] + args)
        )

    def append_log(self, text):
        self.log.appendPlainText(text.rstrip())

    def run(self):
        if self.process is not None:
            return
        tab = self.current_tab()
        if isinstance(tab, PlayerTab):
            tab.load_scene()
            self.update_command()
            return
        args = tab.args() if tab else []
        if not args:
            self.append_log("[GUI] 当前页还没有选择输入，已取消")
            return
        script = os.path.join(ROOT, tab.script())
        if not os.path.exists(script):
            self.append_log(f"[GUI] 找不到脚本 {script}")
            return
        if not os.path.exists(self.blender.text()):
            self.append_log(f"[GUI] 找不到 Blender：{self.blender.text()}")
            return

        self.process = QProcess(self)
        self.process.setWorkingDirectory(ROOT)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.on_finished)
        self.process.errorOccurred.connect(
            lambda error: self.append_log(f"[GUI] 进程错误：{error}")
        )
        self.process.setProgram(self.blender.text())
        self.process.setArguments(["-b", "--python", script, "--"] + args)

        self.append_log(f"[GUI] {' '.join(self.process.arguments())}")
        self.process.start()
        self.run_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.status.setText("运行中…")

    def read_output(self):
        if self.process is None:
            return
        text = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
        for line in text.splitlines():
            if line.strip():
                self.append_log(line)

    def stop(self):
        if self.process is not None:
            self.append_log("[GUI] 已请求停止")
            self.process.kill()

    def on_finished(self, code, _status):
        self.append_log(f"[GUI] 进程结束，退出码 {code}")
        self.status.setText("空闲" if code == 0 else f"失败（退出码 {code}）")
        self.process = None
        self.run_button.setEnabled(True)
        self.stop_button.setEnabled(False)


def main():
    self_check = "--self-check" in sys.argv
    if self_check:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    window = MainWindow()
    if self_check:
        print("SELF-CHECK tabs:", [window.tabs.tabText(i) for i in range(window.tabs.count())])
        for index in range(window.tabs.count()):
            window.tabs.setCurrentIndex(index)
            tab = window.current_tab()
            for attribute in ("list", "action_list", "clips"):
                widget = getattr(tab, attribute, None)
                if isinstance(widget, CheckList):
                    widget.set_all(True)
            if isinstance(tab, AnimateTab):
                tab.sources = [os.path.join(ACTIONS_DIR, "walk.blend")]
                tab.source_label.setText("walk.blend")
            window.update_command()
            print("SELF-CHECK", window.tabs.tabText(index), "->", window.command.text())
        return 0
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
