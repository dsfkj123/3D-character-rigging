"""在 Blender 中为一套人形网格搭建骨架并自动蒙皮。

用法：
1. Blender 中导入模型，保持 T-pose / A-pose（手臂接近水平），并选中该网格。
2. Scripting 工作区打开本文件，按需改下面的配置，点 Run Script。
3. 脚本会新建 Rig 骨架、按实测几何摆好关节、自动权重蒙皮，并打印权重审计结果。
4. 之后进入权重绘制模式手动精修肩、胯、膝、肘四处。

脚本会做四件事：
- 应用网格变换、焊接碎壳（三角面导出模型不焊接时骨热权重必然失败）
- 实测手臂高度、腿轴位置、脚尖方向，避免关节摆在网格外面
- 自动权重蒙皮
- 把裙摆等躯干下摆从腿骨改绑到 hips，避免抬腿时裙面被拉裂

支持 Blender 4.x / 5.x。
"""

import bpy
import bmesh
import numpy as np
from math import atan2, cos, degrees, pi, radians, sin
from mathutils import Vector

# ===== 配置 =====
MODEL_PATH = ""          # 例如 r"G:\models\hero.fbx"；留空则使用当前选中的网格
MESH_NAME = ""           # 指定网格对象名；留空则使用当前选中的网格
ARMATURE_NAME = "Rig"
AUTO_WEIGHTS = True      # True = 自动权重；False = 只建空顶点组，权重全手刷
FILL_MISSING_WEIGHTS = True  # 骨热权重漏掉（甚至整片失败）的顶点，用最近两根形变骨反距离补权重
APPLY_TRANSFORMS = True  # 绑骨前应用网格的位移/旋转/缩放，否则骨热权重容易失败
WELD_DISTANCE = 3e-4     # 绑骨前合并重合顶点；0 = 关闭。模型是一堆碎壳时必须焊接
                         # 1e-5 对碎壳模型几乎不合并（8261 个孤岛），骨热必然失败；
                         # 3e-4（约 0.3mm）能把碎壳熔成连通面，实测 5.glb 骨热可 100% 覆盖
DECIMATE_RATIO = 0.5     # 绑骨前减面比例；0 = 关闭。减面后骨热更快、导出体积更小
HIPS_BOOST_PEAK = 0.6    # 骨盆带 hips 权重峰值；0 = 关闭。其余骨骼按 1-该值 等比压缩
HIPS_BOOST_BAND = 0.07   # 骨盆带高度范围（相对身高），以 hip 关节为中心上下各一半
POINT_SCALE = 1.0        # 手指检测的点数阈值缩放；measure() 按顶点数设置，减面后不会因点太少分不出手指
FIX_SKIRT = True         # 没有裙摆骨时，把裙面从腿骨改绑到 hips
ADD_SKIRT_BONES = True   # 加放射状裙摆骨，挂在 hips 下
SKIRT_BONE_COUNT = 8     # 裙摆骨根数，绕角色一圈均匀分布
SKIRT_HEM_MARGIN = 0.07  # 下摆必须比裙面窗口下沿高出的比例（相对身高）；贴边说明只是大腿/紧身衣在延续
ADD_FINGER_BONES = True  # 逐指建骨：每只手 5 指 × 3 节
FINGER_SEGMENTS = 3
FINGER_RADIUS = 0.012    # 判定手部顶点的最大距离，可按模型手感调
FORWARD = -1             # 角色面朝 -Y 时为 -1，面朝 +Y 时为 1

# 关节位置相对身高的比例，模型比例特殊时改这里。
# 手臂高度、腿轴横向位置、脚尖朝向会从网格实测，不依赖这里的值。
PROPORTION = {
    "hip": 0.53,         # 骨盆高度
    "spine": 0.60,
    "chest": 0.68,
    "chest_upper": 0.73, # 上胸；源动作库脊柱是 spine_01/02/03 三节，对不上会丢掉中间那节
    "neck": 0.78,
    "neck_top": 0.82,
    "knee": 0.28,
    "ankle": 0.06,
    "shoulder": 0.75,    # 手臂高度实测失败时的兜底值
    "shoulder_x": 0.14,  # 锁骨起点横向偏移（相对半边身宽）
    "upper_arm_x": 0.22,
    "elbow_x": 0.58,
    "wrist_x": 0.90,
    "hand_end_x": 1.00,
}


def _ensure_object_mode():
    obj = bpy.context.object
    if obj is not None and obj.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")


def _import_model(path):
    ext = path.lower().rsplit(".", 1)[-1]
    if ext == "fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext in ("gltf", "glb"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == "obj":
        bpy.ops.wm.obj_import(filepath=path)
    else:
        raise ValueError(f"暂不支持的文件类型：{ext}")


def pick_mesh():
    if MODEL_PATH:
        _import_model(MODEL_PATH)

    if MESH_NAME:
        obj = bpy.data.objects.get(MESH_NAME)
        if obj is None or obj.type != "MESH":
            raise ValueError(f"找不到网格对象：{MESH_NAME}")
        return obj

    for obj in bpy.context.selected_objects:
        if obj.type == "MESH":
            return obj
    active = bpy.context.object
    if active is not None and active.type == "MESH":
        return active
    return None


def apply_transforms(mesh_obj):
    """把网格的位移/旋转/缩放烘进顶点数据，让骨骼与网格处在同一坐标系。"""
    _ensure_object_mode()
    bpy.ops.object.select_all(action="DESELECT")
    mesh_obj.select_set(True)
    bpy.context.view_layer.objects.active = mesh_obj
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)


def weld_mesh(mesh_obj, dist):
    """合并重合顶点。三角面导出或扫描类模型常带几千个碎壳，不焊接骨热权重一定失败。"""
    before = len(mesh_obj.data.vertices)
    bm = bmesh.new()
    bm.from_mesh(mesh_obj.data)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=dist)
    bm.to_mesh(mesh_obj.data)
    bm.free()
    mesh_obj.data.update()
    after = len(mesh_obj.data.vertices)
    print(f"[rig] 焊接顶点 {before} -> {after}")
    return after


def _min_points(base):
    """按顶点密度缩放分簇阈值：减面后的模型手部点数只有原来的几分之一。"""
    return max(3, int(base * POINT_SCALE))


def _median(values):
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


def _segment_distance(point, head, tail):
    direction = tail - head
    denom = direction.length_squared
    if denom <= 1e-12:
        return (point - head).length
    t = max(0.0, min(1.0, (point - head).dot(direction) / denom))
    return (point - (head + direction * t)).length


def _fit_axis(points):
    """用幂迭代求点云的主方向，用来对齐手指的轴向。"""
    count = len(points)
    cx = sum(p.x for p in points) / count
    cy = sum(p.y for p in points) / count
    cz = sum(p.z for p in points) / count
    center = Vector((cx, cy, cz))
    cov = [[0.0] * 3 for _ in range(3)]
    for p in points:
        d = (p.x - cx, p.y - cy, p.z - cz)
        for i in range(3):
            for j in range(3):
                cov[i][j] += d[i] * d[j]
    axis = Vector((1.0, 0.0, 0.0))
    for _ in range(24):
        nxt = Vector(
            (
                cov[0][0] * axis.x + cov[0][1] * axis.y + cov[0][2] * axis.z,
                cov[1][0] * axis.x + cov[1][1] * axis.y + cov[1][2] * axis.z,
                cov[2][0] * axis.x + cov[2][1] * axis.y + cov[2][2] * axis.z,
            )
        )
        if nxt.length < 1e-12:
            break
        axis = nxt.normalized()
    projections = [(p - center).dot(axis) for p in points]
    return center + axis * min(projections), center + axis * max(projections), axis


def _slice_chain(points, sign, bins=6):
    """沿手指走向切片取中心点，比直接 PCA 更能抗锥形收尖。"""
    values = [c.x * sign for c in points]
    lo, hi = min(values), max(values)
    if hi - lo < 1e-6:
        return None, None
    step = (hi - lo) / bins
    centroids = []
    for index in range(bins):
        a = lo + step * index
        b = a + step
        part = [
            c
            for c in points
            if a <= c.x * sign < b or (index == bins - 1 and c.x * sign >= b)
        ]
        if part:
            centroids.append(
                Vector(
                    (
                        sum(c.x for c in part) / len(part),
                        sum(c.y for c in part) / len(part),
                        sum(c.z for c in part) / len(part),
                    )
                )
            )
    if len(centroids) < 2:
        return None, None
    return centroids[0], centroids[-1]


def _measure_wrist(coords, sign, x_half, arm_z, arm_y, height):
    """沿手臂切片找截面收细的位置当手腕。

    固定用 0.90 × 半身宽 当手腕只对“手很短”的模型成立；手臂长或手大的模型会在指尖
    才切到，导致手指整片分不出簇。
    """
    points = [
        c
        for c in coords
        if c.x * sign > 0.55 * x_half
        and abs(c.z - arm_z) < 0.08 * height
        and abs(c.y - arm_y) < 0.15 * height
    ]
    if len(points) < _min_points(200):
        return PROPORTION["wrist_x"] * x_half

    step = 0.02 * x_half
    edge = 0.55 * x_half
    profile = []
    while edge < x_half:
        band = [c for c in points if edge < c.x * sign <= edge + step]
        if len(band) >= _min_points(12):
            y_extent = max(c.y for c in band) - min(c.y for c in band)
            z_extent = max(c.z for c in band) - min(c.z for c in band)
            profile.append((edge + 0.5 * step, max(y_extent, z_extent)))
        edge += step
    if len(profile) < 5:
        return PROPORTION["wrist_x"] * x_half

    # 手腕：截面局部最小，且再往外（手指张开）截面又变大
    for index in range(len(profile) - 2, 0, -1):
        spread = profile[index][1]
        if spread < profile[index - 1][1] and spread < profile[index + 1][1]:
            return profile[index][0]
    return PROPORTION["wrist_x"] * x_half


def _cluster_fingers(points, sign, gap):
    """按 y 分簇：拇指是独立一簇，四指根部粘连成一团。"""
    ordered = sorted(points, key=lambda c: c.y)
    clusters = [[ordered[0]]]
    for prev, cur in zip(ordered, ordered[1:]):
        if cur.y - prev.y > gap:
            clusters.append([cur])
        else:
            clusters[-1].append(cur)
    clusters = [cluster for cluster in clusters if len(cluster) >= _min_points(20)]
    if len(clusters) < 2:
        return []

    # 拇指：x 方向跨度最短的那一簇（它朝前伸，不跟四指同向）
    span = lambda cluster: max(c.x * sign for c in cluster) - min(c.x * sign for c in cluster)
    thumb = min(clusters, key=span)
    blob = [c for cluster in clusters if cluster is not thumb for c in cluster]
    if len(blob) < _min_points(80):
        return []

    ys = [c.y for c in blob]
    y_lo, y_hi = min(ys), max(ys)
    width = (y_hi - y_lo) / 4.0
    if width <= 1e-6:
        return []

    chains = []
    for index, name in enumerate(("f_index", "f_middle", "f_ring", "f_pinky")):
        a = y_lo + width * index
        b = a + width
        band = [c for c in blob if a - 1e-6 <= c.y <= b + 1e-6]
        if len(band) < _min_points(20):
            return []
        base, tip = _slice_chain(band, sign)
        if base is None:
            return []
        chains.append({"name": name, "joints": _split_joints(base, tip, FINGER_SEGMENTS)})

    base, tip, _axis = _fit_axis(thumb)
    if (tip - base).length < 5e-4:
        return []
    chains.append({"name": "thumb", "joints": _split_joints(base, tip, FINGER_SEGMENTS)})
    return chains


def _fallback_fingers(coords, sign, wrist_x, tip_x):
    """沿手掌展开方向等分 5 条，最短的一条当拇指。

    手指粘连、或者手掌朝向偏转（手指朝 z 方向张开）时，y 方向永远分不出簇，
    这时按手掌最宽的那个方向等分，至少能得到每指三节的可用骨骼。
    """
    # 指尖区域从腕部往指尖方向缩 35%，避免把整段手掌也算进手指骨
    start = wrist_x + 0.35 * max(tip_x - wrist_x, 1e-6)
    hand = [c for c in coords if c.x * sign > start]
    if len(hand) < _min_points(250):
        return []

    y_lo, y_hi = min(c.y for c in hand), max(c.y for c in hand)
    z_lo, z_hi = min(c.z for c in hand), max(c.z for c in hand)
    if (y_hi - y_lo) >= (z_hi - z_lo):
        axis, lo, hi = "y", y_lo, y_hi
    else:
        axis, lo, hi = "z", z_lo, z_hi
    width = (hi - lo) / 5.0
    if width <= 1e-6:
        return []

    candidates = []
    for index in range(5):
        a = lo + width * index
        b = a + width
        band = [c for c in hand if a - 1e-6 <= getattr(c, axis) <= b + 1e-6]
        if len(band) < _min_points(20):
            return []
        base, tip = _slice_chain(band, sign)
        if base is None or (tip - base).length < 5e-4:
            return []
        middle = (getattr(base, axis) + getattr(tip, axis)) * 0.5
        candidates.append((middle, base, tip))

    thumb = min(candidates, key=lambda item: (item[2] - item[1]).length)
    rest = sorted((item for item in candidates if item is not thumb), key=lambda item: item[0])
    chains = [{"name": "thumb", "joints": _split_joints(thumb[1], thumb[2], FINGER_SEGMENTS)}]
    for name, item in zip(("f_index", "f_middle", "f_ring", "f_pinky"), rest):
        chains.append({"name": name, "joints": _split_joints(item[1], item[2], FINGER_SEGMENTS)})
    return chains


def _detect_fingers(coords, sign, wrist_x, tip_x, height):
    """先试分簇找拇指；都不成时退回沿手掌展开方向等分。"""
    scale = height / 1.15
    hand_len = max(tip_x - wrist_x, 1e-6)
    for fraction, gap in (
        (0.30, 0.006),
        (0.30, 0.004),
        (0.30, 0.002),
        (0.45, 0.004),
        (0.60, 0.004),
    ):
        points = [c for c in coords if c.x * sign > wrist_x + fraction * hand_len]
        if len(points) < _min_points(120):
            continue
        chains = _cluster_fingers(points, sign, gap * scale)
        if chains:
            return chains
    return _fallback_fingers(coords, sign, wrist_x, tip_x)


def _split_joints(base, tip, parts):
    step = (tip - base) / parts
    return [base + step * index for index in range(parts + 1)]



def measure(mesh_obj):
    """测量包围盒，并从网格本身推算手臂高度、腿轴位置、脚尖朝向。"""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = mesh_obj.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    matrix = mesh_obj.matrix_world
    coords = [matrix @ vert.co for vert in mesh.vertices]
    evaluated.to_mesh_clear()

    if not coords:
        raise ValueError("网格没有顶点，无法测算尺寸")

    # 减面后手部点数骤减，分簇阈值要跟着降，否则手指会只识别到一只手
    global POINT_SCALE
    POINT_SCALE = max(0.25, min(1.0, len(coords) / 250000.0))

    min_z = min(c.z for c in coords)
    max_z = max(c.z for c in coords)
    height = max_z - min_z
    x_half = max((abs(c.x) for c in coords), default=0.0)
    if x_half <= 1e-6:
        x_half = height * 0.5

    # 手臂高度：看最外侧 1/3 的顶点，它们一定在手臂上
    outer = [c.z for c in coords if abs(c.x) > 0.68 * x_half]
    arm_z = _median(outer) if outer else min_z + PROPORTION["shoulder"] * height
    outer_y = _median([c.y for c in coords if abs(c.x) > 0.68 * x_half]) or 0.0

    # 腿轴：取小腿区间的顶点质心（只看左腿 x>0 一侧）
    band = [
        c
        for c in coords
        if min_z + 0.10 * height <= c.z <= min_z + 0.30 * height
        and 0.0 < c.x < 0.5 * x_half
    ]
    if band:
        leg_x = sum(c.x for c in band) / len(band)
        leg_y = sum(c.y for c in band) / len(band)
    else:
        leg_x = 0.18 * x_half
        leg_y = 0.0

    # 脚尖朝向：脚部区域在前后方向上的最远点
    foot_pts = [c for c in coords if c.z < min_z + 0.09 * height]
    if foot_pts:
        tip = min((c.y for c in foot_pts), default=0.0) if FORWARD < 0 else max(
            (c.y for c in foot_pts), default=0.0
        )
    else:
        tip = FORWARD * 0.11 * height

    # 手指：手腕到指尖之间分带拟合
    finger_tip_x = PROPORTION["hand_end_x"] * x_half
    default_wrist = PROPORTION["wrist_x"] * x_half
    fingers = []
    for sign, suffix in ((1, "L"), (-1, "R")):
        # 左右手长度不一定一样，指尖用各自那侧的最远点
        tip_side = max((c.x * sign for c in coords), default=finger_tip_x)
        chains = _detect_fingers(coords, sign, default_wrist, tip_side, height)
        if not chains:
            # 固定比例切到指尖上时，换实测手腕再试
            wrist_x = _measure_wrist(coords, sign, x_half, arm_z, outer_y, height)
            chains = _detect_fingers(coords, sign, wrist_x, tip_side, height)
        for chain in chains:
            chain["symbol"] = suffix
            fingers.append(chain)

    # 裙摆：离中轴足够远的顶点（腿在中轴附近，裙面在外圈）
    radius_limit = 0.07 * height
    skirt_lo = min_z + 0.30 * height
    skirt_hi = min_z + 0.56 * height
    skirt_pts = [
        c
        for c in coords
        if skirt_lo <= c.z <= skirt_hi and (c.x ** 2 + c.y ** 2) ** 0.5 > radius_limit
    ]
    if len(skirt_pts) > 200:
        radius = max((c.x ** 2 + c.y ** 2) ** 0.5 for c in skirt_pts)
        hem_z = min(c.z for c in skirt_pts if (c.x ** 2 + c.y ** 2) ** 0.5 > 0.7 * radius)
        # 真裙子的下摆会在躯干下方明显收住；紧身衣/腿部在同样的半径上一路延续，
        # 检测出来的“下摆”就会贴到窗口下沿，这时不能当裙子处理。
        if hem_z - skirt_lo < SKIRT_HEM_MARGIN * height:
            print(
                f"[rig] 裙面“下摆”只比窗口下沿高 {(hem_z - skirt_lo) / height:.3f}H，"
                "判定为紧身衣/短裤而不是裙摆，跳过裙摆骨"
            )
            skirt = None
        else:
            skirt = {
                "radius": radius,
                "radius_min": radius_limit,
                "hem_z": hem_z,
                "waist_z": skirt_hi,
            }
    else:
        skirt = None
    print(f"[rig] 检测到手指簇 {len(fingers)} 根、裙面顶点 {len(skirt_pts)} 个")

    return {
        "minz": min_z,
        "maxz": max_z,
        "H": height,
        "x_half": x_half,
        "arm_z": arm_z,
        "arm_y": outer_y,
        "leg_x": leg_x,
        "leg_y": leg_y,
        "foot_tip_y": tip,
        "fingers": fingers,
        "skirt": skirt,
    }


def build_armature(dims):
    arm_data = bpy.data.armatures.new(ARMATURE_NAME)
    arm_obj = bpy.data.objects.new(ARMATURE_NAME, arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    arm_obj.show_in_front = True
    arm_data.display_type = "OCTAHEDRAL"

    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")

    bones = arm_data.edit_bones
    minz = dims["minz"]
    height = dims["H"]
    x_half = dims["x_half"]
    p = PROPORTION

    def z(ratio):
        return minz + ratio * height

    def add(name, head, tail, parent=None, connect=False, deform=True):
        bone = bones.new(name)
        bone.head = Vector(head)
        bone.tail = Vector(tail)
        bone.use_deform = deform
        if parent is not None:
            bone.parent = bones[parent]
            bone.use_connect = connect
        return bone

    # 根骨骼不参与形变，只用于整体位移
    add("root", (0, 0, minz), (0, FORWARD * 0.2 * height, minz), deform=False)
    add("hips", (0, 0, z(p["hip"])), (0, 0, z(p["spine"])), "root")
    add("spine", (0, 0, z(p["spine"])), (0, 0, z(p["chest"])), "hips", True)
    add("chest", (0, 0, z(p["chest"])), (0, 0, z(p["chest_upper"])), "spine", True)
    add(
        "upper_chest",
        (0, 0, z(p["chest_upper"])),
        (0, 0, z(p["neck"])),
        "chest",
        True,
    )
    add("neck", (0, 0, z(p["neck"])), (0, 0, z(p["neck_top"])), "upper_chest", True)
    add("head", (0, 0, z(p["neck_top"])), (0, 0, dims["maxz"]), "neck", True)

    def build_arm(sign):
        side = "L" if sign > 0 else "R"
        sx = lambda v: sign * v
        arm_z = dims["arm_z"]
        arm_y = dims["arm_y"]
        add(
            f"shoulder.{side}",
            (sx(p["shoulder_x"] * x_half), arm_y, arm_z - 0.01 * height),
            (sx(p["upper_arm_x"] * x_half), arm_y, arm_z),
            "upper_chest",
        )
        add(
            f"upper_arm.{side}",
            (sx(p["upper_arm_x"] * x_half), arm_y, arm_z),
            (sx(p["elbow_x"] * x_half), arm_y, arm_z),
            f"shoulder.{side}",
            True,
        )
        add(
            f"forearm.{side}",
            (sx(p["elbow_x"] * x_half), arm_y, arm_z),
            (sx(p["wrist_x"] * x_half), arm_y, arm_z),
            f"upper_arm.{side}",
            True,
        )
        add(
            f"hand.{side}",
            (sx(p["wrist_x"] * x_half), arm_y, arm_z),
            (sx(p["hand_end_x"] * x_half), arm_y, arm_z),
            f"forearm.{side}",
            True,
        )

    def build_leg(sign):
        side = "L" if sign > 0 else "R"
        x = sign * dims["leg_x"]
        y = dims["leg_y"]
        ankle_z = z(p["ankle"])
        toe_z = minz + 0.02 * height
        toe_tip = dims["foot_tip_y"]
        toe_split = toe_tip * 0.6
        add(f"thigh.{side}", (x, y, z(p["hip"])), (x, y, z(p["knee"])), "hips")
        add(f"shin.{side}", (x, y, z(p["knee"])), (x, y, ankle_z), f"thigh.{side}", True)
        add(f"foot.{side}", (x, y, ankle_z), (x, toe_split, toe_z), f"shin.{side}", True)
        add(f"toe.{side}", (x, toe_split, toe_z), (x, toe_tip, toe_z), f"foot.{side}", True)

    build_arm(1)
    build_arm(-1)
    build_leg(1)
    build_leg(-1)

    bpy.ops.object.mode_set(mode="OBJECT")
    return arm_obj


def bind(mesh_obj, arm_obj):
    bpy.ops.object.select_all(action="DESELECT")
    mesh_obj.select_set(True)
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj

    if not AUTO_WEIGHTS:
        bpy.ops.object.parent_set(type="ARMATURE_NAME")
        return "空顶点组"

    try:
        bpy.ops.object.parent_set(type="ARMATURE_AUTO")
        return "自动权重"
    except RuntimeError as err:
        print(f"自动权重失败（{err}），退回到空顶点组绑定")
        bpy.ops.object.parent_set(type="ARMATURE_NAME")
        return "空顶点组（自动权重失败）"


def fix_skirt_weights(mesh_obj, dims):
    """没有裙摆骨时，把裙面从腿骨改绑到 hips，避免抬腿把裙面撕开。"""
    groups = {group.name: group for group in mesh_obj.vertex_groups}
    hips = groups.get("hips")
    skirt = dims.get("skirt")
    if hips is None or not skirt:
        return 0

    fixed = 0
    for vert in mesh_obj.data.vertices:
        if not _is_skirt(vert.co, skirt, dims["H"]):
            continue
        if not vert.groups:
            continue
        for index in [entry.group for entry in vert.groups]:
            mesh_obj.vertex_groups[index].remove([vert.index])
        hips.add([vert.index], 1.0, "REPLACE")
        fixed += 1

    print(f"[rig] 裙摆顶点改绑 hips：{fixed}")
    return fixed


def _is_skirt(co, skirt, height):
    """裙面判定：高度在裙摆范围内，且离中轴足够远（腿都在中轴附近）。"""
    if not skirt:
        return False
    # 下摆只放宽 0.5% 身高：放太松会把裙下的短裤/大腿一起算成裙面，外扩时被拖成锯齿
    if co.z < skirt["hem_z"] - 0.005 * height or co.z > skirt["waist_z"]:
        return False
    return (co.x ** 2 + co.y ** 2) ** 0.5 > skirt["radius_min"]


SKIRT_LABELS = (
    "front",
    "front_left",
    "left",
    "back_left",
    "back",
    "back_right",
    "right",
    "front_right",
)


def _skirt_angles():
    """按 SKIRT_BONE_COUNT 均匀铺开角度，起点是正前方，顺着 +X（角色左侧）转。"""
    front = -90.0 if FORWARD < 0 else 90.0
    step = 360.0 / SKIRT_BONE_COUNT
    if SKIRT_BONE_COUNT == len(SKIRT_LABELS):
        labels = list(SKIRT_LABELS)
    else:
        labels = [f"{index:02d}" for index in range(SKIRT_BONE_COUNT)]
    return {f"skirt_{label}": front + step * index for index, label in enumerate(labels)}


def _ensure_groups(mesh_obj, names):
    existing = {group.name for group in mesh_obj.vertex_groups}
    for name in names:
        if name not in existing:
            mesh_obj.vertex_groups.new(name=name)


def add_extra_bones(arm_obj, dims):
    """在主骨架已经蒙皮之后追加裙摆骨和手指骨，避免碎骨让骨热权重失败。"""
    _ensure_object_mode()
    bpy.ops.object.select_all(action="DESELECT")
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    bones = arm_obj.data.edit_bones
    skirt_added = []
    finger_added = []

    skirt = dims.get("skirt")
    if ADD_SKIRT_BONES and skirt and "hips" in bones:
        radius = skirt["radius"]
        for name, angle in _skirt_angles().items():
            rad = radians(angle)
            bone = bones.new(name)
            bone.head = Vector(
                (cos(rad) * 0.28 * radius, sin(rad) * 0.28 * radius, skirt["waist_z"])
            )
            bone.tail = Vector(
                (cos(rad) * 0.95 * radius, sin(rad) * 0.95 * radius, skirt["hem_z"])
            )
            bone.parent = bones["hips"]
            skirt_added.append(name)

    if ADD_FINGER_BONES and dims.get("fingers") and "hand.L" in bones:
        for chain in dims["fingers"]:
            joints = chain["joints"]
            suffix = chain["symbol"]
            parent_name = f"hand.{suffix}"
            for index in range(FINGER_SEGMENTS):
                name = f"{chain['name']}_{index + 1:02d}.{suffix}"
                bone = bones.new(name)
                bone.head = joints[index]
                bone.tail = joints[index + 1]
                bone.parent = bones[parent_name]
                bone.use_connect = index > 0
                parent_name = name
                finger_added.append(name)

    bpy.ops.object.mode_set(mode="OBJECT")
    print(f"[rig] 新增骨骼：裙摆 {len(skirt_added)} 根，手指 {len(finger_added)} 根")
    return skirt_added, finger_added


def assign_skirt_bone_weights(mesh_obj, dims):
    """腰部到裙摆做权重连续过渡：越往下裙摆骨说话越多，方位角决定分给哪根骨。"""
    if not ADD_SKIRT_BONES or not dims.get("skirt"):
        return 0
    groups = {group.name: group for group in mesh_obj.vertex_groups}
    hips = groups.get("hips")
    bone_angles = [(name, angle) for name, angle in _skirt_angles().items() if name in groups]
    if hips is None or len(bone_angles) < 2:
        return 0

    skirt = dims["skirt"]
    height = dims["H"]
    span = max(skirt["waist_z"] - skirt["hem_z"], 1e-6)
    spacing = 360.0 / len(bone_angles)
    count = 0

    for vert in mesh_obj.data.vertices:
        co = vert.co
        if not _is_skirt(co, skirt, height):
            continue
        falloff = min(1.0, max(0.0, (skirt["waist_z"] - co.z) / span))

        angle = degrees(atan2(co.y, co.x))
        scored = []
        for name, target in bone_angles:
            diff = abs((angle - target + 180.0) % 360.0 - 180.0)
            scored.append((diff, name))
        scored.sort()
        pair = scored[:2]
        # 两根相邻裙摆骨之间线性过渡：正好落在骨头上时全给该骨，落到中线时各一半
        weights = [(name, spacing - diff) for diff, name in pair if spacing - diff > 0.0]
        if not weights:
            weights = [(pair[0][1], 1.0)]
        total = sum(weight for _, weight in weights)

        for index in [entry.group for entry in vert.groups]:
            mesh_obj.vertex_groups[index].remove([vert.index])
        for name, weight in weights:
            groups[name].add([vert.index], weight / total * falloff, "REPLACE")
        if falloff < 1.0:
            hips.add([vert.index], 1.0 - falloff, "REPLACE")
        count += 1

    print(f"[rig] 裙摆顶点改由裙摆骨驱动：{count}")
    return count


def assign_finger_weights(mesh_obj, dims):
    """距离最近的两节指骨按反距离加权，保证关节处有过渡。"""
    chains = dims.get("fingers") or []
    if not chains:
        return 0

    segments = []
    limits = {}
    for chain in chains:
        suffix = chain["symbol"]
        base_x = abs(chain["joints"][0].x)
        limits[suffix] = min(limits.get(suffix, 1e9), base_x)
        for index in range(FINGER_SEGMENTS):
            name = f"{chain['name']}_{index + 1:02d}.{suffix}"
            segments.append((name, chain["joints"][index], chain["joints"][index + 1], suffix))

    radius_limit = FINGER_RADIUS * dims["H"] / 1.15
    count = 0
    for vert in mesh_obj.data.vertices:
        co = vert.co
        suffix = "L" if co.x >= 0 else "R"
        if suffix not in limits:
            continue
        if abs(co.x) < limits[suffix] - 0.004:
            continue

        nearest = []
        for name, head, tail, side in segments:
            if side != suffix:
                continue
            nearest.append((_segment_distance(co, head, tail), name))
        if not nearest:
            continue
        nearest.sort()
        if nearest[0][0] > radius_limit:
            continue

        weights = [(name, 1.0 / (dist + 1e-4) ** 2) for dist, name in nearest[:2]]
        total = sum(weight for _, weight in weights)

        for index in [entry.group for entry in vert.groups]:
            mesh_obj.vertex_groups[index].remove([vert.index])
        for name, weight in weights:
            mesh_obj.vertex_groups[name].add([vert.index], weight / total, "REPLACE")
        count += 1

    print(f"[rig] 手部顶点改由指骨驱动：{count}")
    return count


def fill_missing_weights(mesh_obj, arm_obj):
    """骨热权重漏掉（甚至整片失败）的顶点，按最近两根形变骨反距离补权重。

    骨热求解失败时 Blender 只打印警告不抛异常，结果是大部分顶点没有权重；
    这里兜底，保证模型至少能按骨骼整体动起来。
    """
    group_names = {group.name for group in mesh_obj.vertex_groups}
    segments = [
        (bone.name, np.array(bone.head_local, dtype=np.float32),
         np.array(bone.tail_local, dtype=np.float32))
        for bone in arm_obj.data.bones
        if bone.use_deform
        and bone.name in group_names
        # 裙摆骨/指骨各有自己的权重规则，别把身体顶点补到它们身上
        and not bone.name.startswith(("skirt_", "f_", "thumb"))
    ]
    if not segments:
        return 0

    total = len(mesh_obj.data.vertices)
    coords = np.empty(total * 3, dtype=np.float32)
    mesh_obj.data.vertices.foreach_get("co", coords)
    coords = coords.reshape(total, 3)

    covered = np.zeros(total, dtype=bool)
    for vert in mesh_obj.data.vertices:
        for entry in vert.groups:
            if entry.weight > 1e-4:
                covered[vert.index] = True
                break
    missing = np.nonzero(~covered)[0]
    if missing.size == 0:
        return 0

    points = coords[missing]
    best1 = np.full(missing.size, np.inf, dtype=np.float32)
    best2 = np.full(missing.size, np.inf, dtype=np.float32)
    near1 = np.zeros(missing.size, dtype=np.int16)
    near2 = np.zeros(missing.size, dtype=np.int16)
    for index, (_, head, tail) in enumerate(segments):
        axis = tail - head
        denom = float(axis @ axis)
        if denom <= 1e-12:
            distance = np.linalg.norm(points - head, axis=1)
        else:
            t = np.clip(((points - head) @ axis) / denom, 0.0, 1.0)
            distance = np.linalg.norm(points - (head + t[:, None] * axis), axis=1)
        closer_first = distance < best1
        closer_second = distance < best2
        near2 = np.where(closer_first, near1, np.where(closer_second, index, near2))
        best2 = np.where(closer_first, best1, np.where(closer_second, distance, best2))
        near1 = np.where(closer_first, index, near1)
        best1 = np.where(closer_first, distance, best1)

    first_weight = 1.0 / (best1 + 1e-4) ** 2
    # 第二根骨距离比最近骨远 4 倍以上就不参与，避免远处骨骼串味
    second_weight = np.where(best2 < best1 * 4.0, 1.0 / (best2 + 1e-4) ** 2, 0.0)
    total_weight = first_weight + second_weight

    groups = {group.name: group for group in mesh_obj.vertex_groups}
    assigned = 0
    for index, (bone_name, _, _) in enumerate(segments):
        group = groups[bone_name]
        for near, weight in ((near1, first_weight), (near2, second_weight)):
            mask = (near == index) & (weight > 0.0)
            if not mask.any():
                continue
            vertex_indices = missing[mask]
            values = np.round(weight[mask] / total_weight[mask] * 256.0) / 256.0
            keep = values > 0.0
            vertex_indices = vertex_indices[keep]
            values = values[keep]
            for level in np.unique(values):
                group.add(vertex_indices[values == level].tolist(), float(level), "REPLACE")
            assigned += int(keep.sum())

    print(f"[rig] 无权重点按最近骨补齐：{int(missing.size)} 个顶点，写入 {assigned} 条权重")
    return int(missing.size)


def decimate_mesh(mesh_obj, ratio):
    """绑骨前减面。顶点越少骨热越快，导出 GLB 也越小，代价是细节略降。"""
    if ratio <= 0.0 or ratio >= 1.0:
        return len(mesh_obj.data.vertices)
    _ensure_object_mode()
    bpy.ops.object.select_all(action="DESELECT")
    mesh_obj.select_set(True)
    bpy.context.view_layer.objects.active = mesh_obj
    before = len(mesh_obj.data.vertices)
    modifier = mesh_obj.modifiers.new("decimate", "DECIMATE")
    modifier.decimate_type = "COLLAPSE"
    modifier.ratio = ratio
    modifier.use_collapse_triangulate = True
    bpy.ops.object.modifier_apply(modifier=modifier.name)
    after = len(mesh_obj.data.vertices)
    print(f"[rig] 减面 {before} -> {after}（比例 {ratio}）")
    return after


def boost_hips_weights(mesh_obj, dims):
    """给骨盆带补 hips 权重。

    骨热常把胯部整片分给 spine/thigh（实测 4 号 hips 最高权重只有 0.25、没有一个
    顶点以 hips 为主），蹲下时臀胯不跟随、大腿根被撕开。这里按高度加正弦包络的
    hips 权重，并把其余骨骼等比压到 1-target，避免被归一化又摊薄回去。
    """
    group = mesh_obj.vertex_groups.get("hips")
    if group is None or HIPS_BOOST_PEAK <= 0.0:
        return 0

    height = dims["H"]
    hip_z = dims["minz"] + PROPORTION["hip"] * height
    half = 0.5 * HIPS_BOOST_BAND * height
    x_limit = 0.75 * dims["x_half"]

    records = []
    for vert in mesh_obj.data.vertices:
        records.append({entry.group: entry.weight for entry in vert.groups})

    plans = {}
    for vert in mesh_obj.data.vertices:
        rel = (vert.co.z - (hip_z - half)) / (2 * half)
        if rel <= 0.0 or rel >= 1.0 or abs(vert.co.x) > x_limit:
            continue
        target = HIPS_BOOST_PEAK * sin(pi * rel)
        others = {
            g: w for g, w in records[vert.index].items()
            if g != group.index and w > 0.0
        }
        others_sum = sum(others.values())
        if others_sum <= 1e-6:
            continue
        if records[vert.index].get(group.index, 0.0) >= target:
            continue
        scale = (1.0 - target) / others_sum
        plans[vert.index] = (target, {g: w * scale for g, w in others.items()})

    stale = {}
    fresh = {}
    for index, (target, others) in plans.items():
        for existing in records[index]:
            if existing != group.index and existing not in others:
                stale.setdefault(existing, []).append(index)
        for g, w in others.items():
            level = round(w * 512.0) / 512.0
            if level > 0.0:
                fresh.setdefault((g, level), []).append(index)
        fresh.setdefault((group.index, round(target * 512.0) / 512.0), []).append(index)

    for g, indices in stale.items():
        mesh_obj.vertex_groups[g].remove(indices)
    for (g, level), indices in fresh.items():
        mesh_obj.vertex_groups[g].add(indices, float(level), "REPLACE")

    print(f"[rig] 骨盆带 hips 权重补强：{len(plans)} 个顶点")

    if plans:
        bpy.ops.object.select_all(action="DESELECT")
        mesh_obj.select_set(True)
        bpy.context.view_layer.objects.active = mesh_obj
        bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
        bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
        bpy.ops.object.mode_set(mode="OBJECT")
    return len(plans)


def report(mesh_obj):
    mesh = mesh_obj.data
    names = {group.index: group.name for group in mesh_obj.vertex_groups}
    unweighted = 0
    dominant = set()
    for vert in mesh.vertices:
        if not vert.groups:
            unweighted += 1
            continue
        total = 0.0
        best_name = None
        best_weight = -1.0
        for entry in vert.groups:
            total += entry.weight
            if entry.weight > best_weight:
                best_weight = entry.weight
                best_name = names[entry.group]
        if total <= 0.0001:
            unweighted += 1
        if best_name is not None and best_weight > 0.5:
            dominant.add(best_name)

    total = len(mesh.vertices)
    covered = total - unweighted
    ratio = (covered / total * 100) if total else 0.0
    print(f"[rig] 网格 {mesh_obj.name}：顶点 {total}，已受权重影响 {covered}（{ratio:.1f}%），未受影响 {unweighted}")
    if unweighted == total:
        print("[rig] 全部顶点都没权重：网格不是流形，先调大 WELD_DISTANCE 焊接碎壳再重跑")
    elif unweighted:
        print("[rig] 未受影响的顶点需要进权重绘制模式手动补权重")

    empty = [group.name for group in mesh_obj.vertex_groups if group.name not in dominant]
    if empty:
        print(f"[rig] 没有主导权重的骨骼（需要补权重或调整位置）：{', '.join(empty)}")


def main():
    _ensure_object_mode()
    mesh_obj = pick_mesh()
    if mesh_obj is None:
        print("[rig] 没有找到网格对象：请先导入模型并选中它")
        return

    dims = measure(mesh_obj)
    print(f"[rig] 身高 {dims['H']:.3f}，底面 z={dims['minz']:.3f}，半边身宽 {dims['x_half']:.3f}")

    if APPLY_TRANSFORMS:
        apply_transforms(mesh_obj)
        dims = measure(mesh_obj)

    if WELD_DISTANCE:
        weld_mesh(mesh_obj, WELD_DISTANCE)
        dims = measure(mesh_obj)

    if DECIMATE_RATIO:
        decimate_mesh(mesh_obj, DECIMATE_RATIO)
        dims = measure(mesh_obj)

    print(
        f"[rig] 实测：手臂高度 {dims['arm_z']:.3f}（y={dims['arm_y']:.3f}），"
        f"腿轴 x={dims['leg_x']:.3f} y={dims['leg_y']:.3f}，脚尖 y={dims['foot_tip_y']:.3f}"
    )

    arm_obj = build_armature(dims)
    mode = bind(mesh_obj, arm_obj)
    print(f"[rig] 骨架 {arm_obj.name}：{len(arm_obj.data.bones)} 根骨骼，蒙皮方式 {mode}")
    skirt_bones, finger_bones = add_extra_bones(arm_obj, dims)
    _ensure_groups(mesh_obj, skirt_bones + finger_bones)
    if FIX_SKIRT and not skirt_bones:
        fix_skirt_weights(mesh_obj, dims)
    assign_skirt_bone_weights(mesh_obj, dims)
    assign_finger_weights(mesh_obj, dims)
    boost_hips_weights(mesh_obj, dims)
    if FILL_MISSING_WEIGHTS and AUTO_WEIGHTS:
        fill_missing_weights(mesh_obj, arm_obj)
    print(f"[rig] 最终骨骼总数：{len(arm_obj.data.bones)}")
    report(mesh_obj)


if __name__ == "__main__":
    main()
