# 人形模型自动绑骨与动作重定向工具链

把从外部下载的人形 GLB 角色（低模 / 二次元比例 / 碎壳网格）自动绑上人形骨架，
再把动捕动作库整库重定向上去，导出成可直接在浏览器或游戏引擎里播放的**多动画 GLB**，
并提供一个 PySide6 桌面界面把整条流水线串起来。

一句话：**模型进去，能动的角色出来。**

---

## 解决什么问题

手工做这件事有四个坎，本项目逐个处理掉了：

| 坎 | 现象 | 本项目的做法 |
| --- | --- | --- |
| 网格是碎壳 | 顶点几万个不连通的面片，Blender 骨热权重直接求解失败 | 绑骨前按 3e-4（约 0.3mm）焊接，把碎壳熔成连通面 |
| 骨架要适配动作库 | 拿到的动作是 UE / Mixamo 骨架，骨名、段数都对不上 | 按骨名角色匹配映射，脊柱按段数对齐 |
| 裙摆没有骨骼 | 抬腿、转身时裙子被腿骨拉着撕开 | 自动判裙面 + 加 8 根放射状裙摆骨 + 程序化跟随摆动 |
| 绑定结果看不到 | 只有 blend，没法快速判断好坏 | 批量出验证图 + 内置 three.js 播放器切片段预览 |

---

## 流水线

```
model/*.glb                 model/rigged/*_rigged.blend        output/*_all.glb
   源模型        →  绑骨+减面  →  绑定结果(可预览自检)  →  动作重定向  →  多动画成品
                                        ↓                                  ↓
                              model/preview/<模型>/             gui.py「动画预览」页
                              骨架/权重/裙摆扇区验证图           three.js 播放 43 段动作
```

---

## 目录结构

```
pythonProject5/
├─ gui.py                    PySide6 桌面界面（5 个任务页 + 动画预览）
├─ blender_rig.py            单人形网格绑骨核心（被 batch_rig 复用）
├─ batch_rig.py              批量绑骨：model/*.glb → model/rigged/<名>_rigged.blend
├─ batch_render.py           批量渲染绑骨验证图 → model/preview/<模型>/
├─ batch_animate.py          批量套动作 + 裙摆跟随 + 导出 GLB → output/
├─ retarget_anim.py          动作重定向核心（骨名映射、约束烘焙、原地化）
├─ skirt_sway.py             裙摆跟随摆动（阻尼弹簧，烘焙进关键帧）
├─ smooth_weights.py         权重平滑（补救骨热/兜底造成的硬交界）
├─ make_test_actions.py      生成程序化测试动作（idle/walk/run/jump/wave）
├─ render_glb_clips.py       从动画库 GLB 取片段渲成 MP4（命令行）
├─ render_actions_video.py   用 model/actions 的动作渲成 MP4（命令行）
├─ three_viewer/             内置 three.js 播放器页面
├─ model/
│  ├─ 2.glb ~ 6.glb                   源模型
│  ├─ Universal Animation Library[Standard]/Unreal-Godot/UAL1_Standard_RM.glb
│  │                                  动作库（UE 骨架，43 段动作）
│  ├─ rigged/                         绑骨结果
│  ├─ preview/                        验证图 / 视频
│  └─ actions/                        程序化测试动作
└─ output/                            成品多动画 GLB
```

---

## 脚本用法

所有 Blender 脚本都以 `-b --python <脚本> -- <参数>` 的方式后台运行。

```bash
# 1. 批量绑骨（不传参数则处理 model 下全部 glb）
"G:\blender\blender.exe" -b --python batch_rig.py -- model/2.glb model/3.glb

# 2. 渲染绑骨验证图（骨架、裙摆权重、扇区、形变测试）
"G:\blender\blender.exe" -b --python batch_render.py -- model/rigged/4_rigged.blend

# 3. 套动作并导出多动画 GLB（--all-clips 把源里 43 段全部烘进一个文件）
"G:\blender\blender.exe" -b --python batch_animate.py -- \
    --source "model/Universal Animation Library[Standard]/Unreal-Godot/UAL1_Standard_RM.glb" \
    --models 2 3 4 5 6 --all-clips --in-place

# 4. 调权重（骨热交界发硬时用）
"G:\blender\blender.exe" -b --python smooth_weights.py -- --models 4 5 --repeat 1 --factor 0.3
```

`batch_animate.py` 关键参数：

| 参数 | 含义 |
| --- | --- |
| `--source` | 动作源，支持 `.fbx` / `.bvh` / `.blend` / `.glb`（GLB 可含多段） |
| `--all-clips` | 导入源里全部片段，每个模型输出一个含多段动画的 GLB |
| `--in-place` | 去掉水平 root 位移，角色留在画面里（默认开启更安全） |
| `--no-sway` / `--amplitude` / `--lag` | 关闭裙摆摆动 / 最大摆角（度）/ 跟随滞后帧数 |
| `--verify` | 导出后回读 GLB，打印骨骼与动作数量 |

---

## 桌面界面

```bash
venv\Scripts\pythonw.exe gui.py          # 启动
venv\Scripts\python.exe gui.py --self-check   # 无窗口自检，打印各页将要执行的命令
```

| 页签 | 作用 |
| --- | --- |
| 绑定骨骼 | 勾选 `model` 下的 glb，批量绑骨 |
| 预览图 | 勾选 `model/rigged` 下的 blend，出验证图 |
| 套动作导出 GLB | 选动作源 + 目标模型，单段或全库导出 |
| 生成测试动作 | 生成 idle / walk / run / jump / wave 占位动作 |
| 动画预览 | 本地 HTTP + QWebEngine 加载 three.js，切换 GLB 里任意动作片段、显示/隐藏骨骼 |

界面顶部统一管理模型目录与 Blender 路径，底部实时显示将要执行的命令与 Blender 日志输出。

---

## 骨架与权重策略

**骨骼规模**

| 组成 | 数量 | 说明 |
| --- | --- | --- |
| 基础人形 | 23 | `root`、`hips`、`spine`、`chest`、`upper_chest`、`neck`、`head`、锁骨/上臂/前臂/手、大腿/小腿/脚/脚趾（左右各一） |
| 手指 | 30 | 每手 5 指 × 3 节，逐指自动识别 |
| 裙摆 | 0 或 8 | 判定为有裙摆才加，绕角色每 45° 一根，挂在 `hips` 下 |

合计：无裙摆 **53 骨**，有裙摆 **61 骨**。

**躯干四段**：`hips → spine → chest → upper_chest`，对应动作库的 `spine_01/02/03` 三段，
`shoulder` 挂在 `upper_chest` 下，这样弯腰、扭转时腰腹过渡不会塌。

**关键处理**

- **焊接**（`WELD_DISTANCE = 3e-4`）：碎壳模型不焊接时骨热必然失败。3e-4 能把上万个孤岛熔成连通面，实测可 100% 解出权重。
- **减面**（`DECIMATE_RATIO = 0.5`）：绑骨前减半，骨热更快、导出更小；手指检测阈值随顶点密度自动缩放，避免减面后只识别到一只手。
- **自动权重 + 兜底**（`FILL_MISSING_WEIGHTS`）：骨热漏掉的顶点用最近身体骨反距离补齐，保证 100% 有权重。
- **裙摆判定**（`SKIRT_HEM_MARGIN`）：必须同时满足高度、半径和下摆悬空三个条件，避免把紧身裤、短裤误判成裙摆。
- **手指识别**：多阈值重试 + 手掌等分兜底，适配不同朝向的手掌。
- **骨盆补权**（`HIPS_BOOST_PEAK = 0.6`）：骨热常把胯部权重全分给 `spine`/`thigh`，这里给骨盆带补 `hips` 主导权重，其余骨骼按 `1-target` 等比压缩，蹲下时臀胯才跟得住。
- **裙摆跟随**：按胯部加速度 + 大腿摆动角速度做阻尼弹簧模拟，逐帧烘焙成裙摆骨关键帧（不是运行时约束），导出 GLB 不会丢。

---

## 产物

`output/<模型>_UAL1_Standard_RM_all.glb`：单个模型一个文件，内含全部 **43 段动作**，
骨架 `joints` 为 53（无裙摆）或 61（有裙摆），可直接用 three.js `AnimationMixer`、Unity、UE 加载。

| 模型 | 骨骼 | 体积 |
| --- | --- | --- |
| 2 / 3 | 61（含 8 裙摆） | 46.9 / 46.0 MB |
| 4 / 5 | 53 | 66.6 / 68.3 MB |
| 6 | 61（含 8 裙摆） | 41.5 MB |

体积里贴图占大头（约 30 MB / 模型），顶点数据其次，动画数据仅约 1 MB。

---

## 环境依赖

| 项 | 说明 |
| --- | --- |
| Blender | 5.2.2，需 `-b` 后台可用；`blender_rig.py` 兼容 4.x / 5.x |
| Python | 项目内 venv，`PySide6 6.12.1`（含 Qt WebEngine） |
| FFmpeg | 仅视频渲染脚本需要（GUI 已不再调用） |

Blender 路径在 `gui.py` 顶部的 `DEFAULT_BLENDER` 或界面「路径」栏调整；FFmpeg 路径由视频渲染脚本内部解析。

---

## 已知限制

- **头身比差异**：动作库是写实比例，套到大头身二次元模型上，深蹲时头部会贴近肩膀——这是骨架比例与体型不匹配，不是权重问题。
- **碎壳模型权重偏硬**：4 / 5 号这类上千碎壳的网格，骨热会整壳绑同一根骨，拓扑平滑与空间近邻平滑都跨不过壳界，关节过渡不如整体网格自然。
- **无辅助骨**：骨架不含 twist、ball 等形变辅助骨，源动作里这些骨的扭转信息会被丢弃。
- **体积下限**：贴图未做压缩（未转 WebP / 未降分辨率），想再瘦身需要单独处理贴图。
- **脚部滑步**：重定向只复制旋转，未做支撑脚锁地，走跑动作在硬地面上会有轻微滑动。
