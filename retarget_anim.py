"""把外部动作重定向到本项目的 Rig（世界空间旋转拷贝 + 烘焙 + 胯部位移按身高缩放）。

用法（Blender 后台执行）：
    "G:\\blender\\blender.exe" -b --python retarget_anim.py -- \
        --source anim.fbx --target model/rigged/2_rigged.blend --out model/animated/2_walk.blend

参数：
    --source   源动作文件：.fbx / .bvh（.fbx 支持 Mixamo、Rokoko 等）
    --target   已绑骨的 blend（batch_rig.py 的产物）
    --out      输出 blend，默认 model/animated/<目标名>_<源文件名>.blend
    --frames   只截取源动作的帧区间，如 --frames 1 60
    --no-hips  不拷贝胯部位移（只保留原地动作）

做法：
    1. 先把源骨架的骨骼名归一化（去掉 mixamorig: 前缀、拆分 Left/Right、识别 CamelCase）；
    2. 按“角色 + 侧别”映射到目标骨名（hips/spine/chest/upper_arm.L/...）；
    3. 给目标骨加世界空间 Copy Rotation 约束，让 Blender 去处理父子层级；
    4. 逐帧烘焙成动作，并清掉约束；
    5. 胯部位移按两个骨架的身高比例缩放后写回 hips 的 location。
    裙摆骨、指骨在源动作里不存在时会保持静止，裙摆可用跟随约束单独驱动。
"""

import argparse
import os
import re
import sys

import bpy
from mathutils import Vector

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()

# 角色 -> 目标骨骼名模板（{s} 会被替换成 L/R）
ROLE_TARGETS = {
    "hips": "hips",
    "spine": "spine",
    "chest": "chest",
    "neck": "neck",
    "head": "head",
    "shoulder": "shoulder.{s}",
    "upper_arm": "upper_arm.{s}",
    "forearm": "forearm.{s}",
    "hand": "hand.{s}",
    "thigh": "thigh.{s}",
    "shin": "shin.{s}",
    "foot": "foot.{s}",
    "toe": "toe.{s}",
    "thumb1": "thumb_01.{s}",
    "thumb2": "thumb_02.{s}",
    "thumb3": "thumb_03.{s}",
    "index1": "f_index_01.{s}",
    "index2": "f_index_02.{s}",
    "index3": "f_index_03.{s}",
    "middle1": "f_middle_01.{s}",
    "middle2": "f_middle_02.{s}",
    "middle3": "f_middle_03.{s}",
    "ring1": "f_ring_01.{s}",
    "ring2": "f_ring_02.{s}",
    "ring3": "f_ring_03.{s}",
    "pinky1": "f_pinky_01.{s}",
    "pinky2": "f_pinky_02.{s}",
    "pinky3": "f_pinky_03.{s}",
}

SIDE_WORDS = {"left": "L", "right": "R", "l": "L", "r": "R"}

ROLE_WORDS = {
    "hips": "hips",
    "hip": "hips",
    "pelvis": "hips",
    "spine": "spine",
    "chest": "chest",
    "upperchest": "chest",
    "neck": "neck",
    "head": "head",
    "shoulder": "shoulder",
    "clavicle": "shoulder",
    "collar": "shoulder",
    "arm": "upper_arm",
    "upperarm": "upper_arm",
    "forearm": "forearm",
    "lowerarm": "forearm",
    "hand": "hand",
    "upleg": "thigh",
    "upperleg": "thigh",
    "thigh": "thigh",
    "leg": "shin",
    "lowerleg": "shin",
    "shin": "shin",
    "calf": "shin",
    "foot": "foot",
    "ball": "toe",
    "toebase": "toe",
    "toe": "toe",
}


def load_source(path):
    ext = path.lower().rsplit(".", 1)[-1]
    imported = []
    if ext == "fbx":
        bpy.ops.import_scene.fbx(filepath=path)
        imported = list(bpy.context.selected_objects)
    elif ext == "bvh":
        bpy.ops.wm.bvh_import(filepath=path)
        imported = list(bpy.context.selected_objects)
    elif ext in ("glb", "gltf"):
        # 动画库 GLB：一个文件里通常带很多段动作，导入后都在 bpy.data.actions 里
        bpy.ops.import_scene.gltf(filepath=path)
        imported = list(bpy.context.selected_objects)
    elif ext == "blend":
        # 从别的 blend 里取骨架和它自带的动作
        with bpy.data.libraries.load(path) as (data_from, data_to):
            data_to.objects = list(data_from.objects)
        imported = [obj for obj in data_to.objects if obj is not None]
        for obj in imported:
            if obj.name not in bpy.context.scene.collection.objects:
                bpy.context.scene.collection.objects.link(obj)
    else:
        raise ValueError(f"暂不支持的源文件类型：{ext}（支持 .fbx / .bvh / .blend）")

    armatures = [obj for obj in imported if obj.type == "ARMATURE"]
    if not armatures:
        armatures = [obj for obj in bpy.data.objects if obj.type == "ARMATURE"]
    if not armatures:
        raise ValueError("源文件里没有骨架")
    return max(armatures, key=lambda obj: len(obj.data.bones))


def split_name(name):
    """把骨骼名拆成 (角色, 侧别)：mixamorig:LeftUpLeg -> (thigh, L)，spine_02 -> (spine2, '')。"""
    raw = name.split(":")[-1]
    raw = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", raw)
    tokens = [token.lower() for token in re.split(r"[^A-Za-z0-9]+", raw) if token]
    if "leaf" in tokens:
        return None, ""

    side = ""
    for token in list(tokens):
        if token in SIDE_WORDS:
            side = SIDE_WORDS[token]
            tokens.remove(token)
            break

    digits = ""
    if tokens and tokens[-1].isdigit():
        digits = tokens.pop()

    joined = "".join(tokens)
    if not joined:
        return None, side

    # 手指：handthumb1 / thumb1 / index_02 / middle3 ...
    match = re.search(r"(thumb|index|middle|ring|pinky)(\d*)$", joined)
    if match:
        tail = match.group(2)
        number = int(tail) if tail else (int(digits) if digits else 1)
        return f"{match.group(1)}{number}", side
    # 脊柱：spine / spine1 / spine_02 / spine_03
    if joined in ("spine", "spine0"):
        # spine_02 这种下划线编号会被拆成 joined="spine" + digits="02"，
        # 必须保留编号，否则三段脊柱会挤到同一根目标骨上、中间段等于丢失
        if digits and int(digits) > 0:
            return f"spine{int(digits)}", side
        return "spine", side
    if joined.startswith("spine") and (joined[5:].isdigit() or digits.isdigit()):
        number = int(joined[5:]) if joined[5:].isdigit() else int(digits)
        return f"spine{number}", side
    return ROLE_WORDS.get(joined), side


def build_mapping(source_obj, target_obj):
    """返回 [(源骨名, 目标骨名)]；脊柱按段数依次分给 spine/chest/upper_chest。"""
    target_names = {bone.name for bone in target_obj.data.bones}
    pairs = []
    spine_chain = []

    for bone in source_obj.data.bones:
        role, side = split_name(bone.name)
        if role is None:
            continue
        if role.startswith("spine"):
            # 脊柱整段入链统一分配，避免 spine 与 spine1 抢同一根目标骨
            spine_chain.append((bone.name, role))
            continue
        if role in ("hips", "chest", "neck", "head"):
            name = ROLE_TARGETS[role]
            if name in target_names:
                pairs.append((bone.name, name))
            continue
        if not side:
            continue
        template = ROLE_TARGETS.get(role)
        if template is None:
            continue
        name = template.format(s=side)
        if name in target_names:
            pairs.append((bone.name, name))

    if spine_chain:
        spine_chain.sort(key=lambda item: int(re.sub(r"\D", "", item[1]) or 0))
        chain = [name for name in ("spine", "chest", "upper_chest") if name in target_names]
        if not chain:
            chain = ["spine"]
        if len(spine_chain) >= len(chain):
            # 源脊柱段数够（动作库是 spine_01/02/03 三节）：按顺序一一对应，多余的段丢掉
            for (src, _), dst in zip(spine_chain, chain):
                pairs.append((src, dst))
        else:
            # 源段数比目标少：首尾对齐，中间的源段给 chest，upper_chest 保持静止
            pairs.append((spine_chain[0][0], chain[0]))
            if len(spine_chain) > 1:
                last = "chest" if "chest" in chain else chain[-1]
                pairs.append((spine_chain[-1][0], last))
    return [(src, dst) for src, dst in pairs if dst in target_names]


def armature_height(obj):
    zs = [(obj.matrix_world @ bone.head_local).z for bone in obj.data.bones]
    zs += [(obj.matrix_world @ bone.tail_local).z for bone in obj.data.bones]
    return max(zs) - min(zs)


def bind_and_bake(source_obj, target_obj, mapping, start, end):
    for source_name, bone_name in mapping:
        pose_bone = target_obj.pose.bones[bone_name]
        constraint = pose_bone.constraints.new("COPY_ROTATION")
        constraint.name = "retarget"
        constraint.target = source_obj
        constraint.subtarget = source_name
        constraint.target_space = "WORLD"
        constraint.owner_space = "WORLD"
        constraint.mix_mode = "REPLACE"

    bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    target_obj.select_set(True)
    bpy.context.view_layer.objects.active = target_obj
    bpy.ops.object.mode_set(mode="POSE")
    bpy.ops.pose.select_all(action="SELECT")
    bpy.ops.nla.bake(
        frame_start=start,
        frame_end=end,
        step=1,
        only_selected=False,
        visual_keying=True,
        clear_constraints=True,
        clear_parents=False,
        use_current_action=True,
        bake_types={"POSE"},
    )
    bpy.ops.object.mode_set(mode="OBJECT")


def apply_hips_translation(source_obj, source_name, target_obj, frames, scale, allow_horizontal=True):
    """把源胯部的位移按身高比例写回目标 hips 的 location。

    allow_horizontal=False 时丢掉水平位移（把带 root motion 的走跑动作变成原地动作，
    否则角色会一直往前跑出画面）。
    """
    if source_name is None or "hips" not in target_obj.pose.bones:
        return 0
    scene = bpy.context.scene
    source_bone = source_obj.pose.bones[source_name]
    target_bone = target_obj.pose.bones["hips"]
    source_rest = (source_obj.matrix_world @ source_bone.bone.matrix_local).translation
    target_rest = (target_obj.matrix_world @ target_bone.bone.matrix_local).translation
    inverse = target_obj.matrix_world.inverted()
    count = 0
    for frame in frames:
        scene.frame_set(frame)
        source_world = (source_obj.matrix_world @ source_bone.matrix).translation
        delta = source_world - source_rest
        if not allow_horizontal:
            delta.x = 0.0
            delta.y = 0.0
        desired = target_rest + delta * scale
        matrix = target_bone.matrix.copy()
        matrix.translation = inverse @ desired
        target_bone.matrix = matrix
        target_bone.keyframe_insert("location", frame=frame)
        count += 1
    return count


def retarget(source_obj, target_obj, frames=None, hips=True, action_name="", in_place=False):
    mapping = build_mapping(source_obj, target_obj)
    if not mapping:
        raise RuntimeError("源骨架和目标骨架没有任何能对应上的骨骼")
    print(f"[retarget] 映射到 {len(mapping)} 根骨骼：")
    for source_name, bone_name in mapping:
        print(f"    {source_name} -> {bone_name}")

    unmapped = [
        bone.name for bone in target_obj.data.bones
        if bone.name not in {dst for _, dst in mapping}
    ]
    print(f"[retarget] 未驱动（保持静置）的骨骼 {len(unmapped)} 根：{', '.join(unmapped[:12])}"
          + (" ..." if len(unmapped) > 12 else ""))

    if frames is None:
        action = getattr(source_obj.animation_data, "action", None)
        if action is None:
            raise RuntimeError("源骨架没有动作")
        start, end = (int(action.frame_range[0]), int(action.frame_range[1]))
    else:
        start, end = frames
    print(f"[retarget] 帧区间 {start}-{end}")

    scale = armature_height(target_obj) / max(armature_height(source_obj), 1e-6)
    print(f"[retarget] 身高比例 {scale:.3f}（目标 / 源）")

    if action_name:
        # nla.bake 是烤进“当前动作”的，必须先给目标挂一个全新的动作，
        # 否则多段动作会全部叠进同一个 action
        target_obj.animation_data_create()
        target_obj.animation_data.action = bpy.data.actions.new(action_name)

    bind_and_bake(source_obj, target_obj, mapping, start, end)

    scene = bpy.context.scene
    scene.frame_start, scene.frame_end = start, end
    if hips:
        source_hips = next((src for src, dst in mapping if dst == "hips"), None)
        written = apply_hips_translation(
            source_obj, source_hips, target_obj, range(start, end + 1), scale,
            allow_horizontal=not in_place,
        )
        print(f"[retarget] 写回胯部位移关键帧 {written} 个")

    action = getattr(target_obj.animation_data, "action", None)
    if action is not None and action_name:
        action.name = action_name
    print(f"[retarget] 生成动作：{action.name if action else '(无)'}")
    return action


def parse_args():
    argv = sys.argv
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--out", default="")
    parser.add_argument("--frames", nargs=2, type=int, default=None)
    parser.add_argument("--no-hips", action="store_true")
    return parser.parse_args(extra)


def main():
    args = parse_args()
    target_path = args.target if os.path.isabs(args.target) else os.path.join(HERE, args.target)
    source_path = args.source if os.path.isabs(args.source) else os.path.join(HERE, args.source)

    bpy.ops.wm.open_mainfile(filepath=target_path)
    target_obj = next(obj for obj in bpy.data.objects if obj.type == "ARMATURE")
    print(f"[retarget] 目标骨架 {target_obj.name}：{len(target_obj.data.bones)} 根骨骼")

    source_obj = load_source(source_path)
    print(f"[retarget] 源骨架 {source_obj.name}：{len(source_obj.data.bones)} 根骨骼")

    stem = os.path.splitext(os.path.basename(target_path))[0].replace("_rigged", "")
    source_stem = os.path.splitext(os.path.basename(source_path))[0]
    out_path = args.out or os.path.join(
        HERE, "model", "animated", f"{stem}_{source_stem}.blend"
    )
    if not os.path.isabs(out_path):
        out_path = os.path.join(HERE, out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    retarget(
        source_obj,
        target_obj,
        frames=tuple(args.frames) if args.frames else None,
        hips=not args.no_hips,
    )

    # 源骨架只是临时用，保存前删掉，避免输出文件里混进两套骨架
    for obj in bpy.data.objects:
        if obj.type == "ARMATURE" and obj.name != target_obj.name:
            bpy.data.objects.remove(obj, do_unlink=True)

    bpy.ops.wm.save_as_mainfile(filepath=out_path)
    print(f"[retarget] 已保存 {out_path}")


if __name__ == "__main__":
    main()
