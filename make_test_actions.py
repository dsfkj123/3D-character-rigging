"""生成一组程序化测试动作（idle / walk / run / jump / wave）。

用法（Blender 后台执行）：
    "G:\\blender\\blender.exe" -b --python make_test_actions.py -- --model 2

每个动作存成只含骨架的 blend：model/actions/<动作名>.blend，
之后用 batch_animate.py --source model/actions/*.blend 就能批量出 GLB。

注意：这些是脚本生成的占位动作，用来验证管线与播放，不是真正的 mocap；
真实动作请从 Mixamo / CMU 等导入。
"""

import argparse
import os
import sys
from math import cos, pi, radians, sin

import bpy
from mathutils import Quaternion, Vector

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
OUT_DIR = os.path.join(HERE, "model", "actions")

X, Y, Z = (1, 0, 0), (0, 1, 0), (0, 0, 1)


def set_rotation(pose_bone, rotations):
    """rotations: [(世界轴, 角度)]，按顺序相乘；用世界轴避免踩骨骼朝向的坑。"""
    inverse = pose_bone.bone.matrix_local.to_3x3().inverted()
    quat = Quaternion((1.0, 0.0, 0.0, 0.0))
    for axis, degrees in rotations:
        local = (inverse @ Vector(axis)).normalized()
        quat = quat @ Quaternion(local, radians(degrees))
    pose_bone.rotation_quaternion = quat


def clip_idle(t):
    s = sin(2 * pi * t)
    return {
        "hips": [],
        "spine": [(X, 1.2 * s)],
        "chest": [(X, 1.5 * s)],
        "head": [(X, -1.0 * s), (Z, 3.0 * sin(2 * pi * t + 0.8))],
        "upper_arm.L": [(Z, 3.0 * s)],
        "upper_arm.R": [(Z, -3.0 * s)],
        "forearm.L": [(Z, 4.0 + 2.0 * s)],
        "forearm.R": [(Z, -4.0 - 2.0 * s)],
    }, (0.0, 0.0, 0.004 * s)


def clip_walk(t):
    s = sin(2 * pi * t)
    return {
        "hips": [(Z, 3.0 * s)],
        "spine": [(X, 2.0), (Z, -4.0 * s)],
        "chest": [(X, 1.0), (Z, -3.0 * s)],
        "head": [(Z, 3.0 * s)],
        "thigh.L": [(X, -28.0 * s)],
        "thigh.R": [(X, 28.0 * s)],
        "shin.L": [(X, 34.0 * max(0.0, s))],
        "shin.R": [(X, 34.0 * max(0.0, -s))],
        "foot.L": [(X, 10.0 * max(0.0, s))],
        "foot.R": [(X, 10.0 * max(0.0, -s))],
        "upper_arm.L": [(Z, 20.0 * s)],
        "upper_arm.R": [(Z, -20.0 * s)],
        "forearm.L": [(Z, 12.0)],
        "forearm.R": [(Z, -12.0)],
    }, (0.0, 0.0, 0.010 * cos(4 * pi * t))


def clip_run(t):
    s = sin(2 * pi * t)
    return {
        "hips": [(Z, 5.0 * s)],
        "spine": [(X, 10.0), (Z, -7.0 * s)],
        "chest": [(X, 5.0), (Z, -5.0 * s)],
        "head": [(X, -8.0), (Z, 4.0 * s)],
        "thigh.L": [(X, -45.0 * s)],
        "thigh.R": [(X, 45.0 * s)],
        "shin.L": [(X, 70.0 * max(0.0, s) + 10.0)],
        "shin.R": [(X, 70.0 * max(0.0, -s) + 10.0)],
        "foot.L": [(X, 16.0)],
        "foot.R": [(X, 16.0)],
        "upper_arm.L": [(Z, 42.0 * s), (Y, 12.0)],
        "upper_arm.R": [(Z, -42.0 * s), (Y, -12.0)],
        "forearm.L": [(Z, 65.0)],
        "forearm.R": [(Z, -65.0)],
    }, (0.0, 0.0, 0.022 * cos(4 * pi * t))


def clip_jump(t):
    if t < 0.3:
        k = t / 0.3
        crouch = 45.0 * k
        lift = -0.07 * k
    elif t < 0.65:
        k = (t - 0.3) / 0.35
        crouch = 45.0 * (1.0 - k)
        lift = -0.07 + 0.20 * k
    else:
        k = (t - 0.65) / 0.35
        crouch = 25.0 * k
        lift = 0.13 * (1.0 - k) - 0.04 * k
    return {
        "hips": [(X, 6.0)],
        "spine": [(X, 8.0 * (crouch / 45.0))],
        "chest": [(X, 4.0 * (crouch / 45.0))],
        "head": [(X, -6.0 * (crouch / 45.0))],
        "thigh.L": [(X, -crouch)],
        "thigh.R": [(X, -crouch)],
        "shin.L": [(X, 1.5 * crouch)],
        "shin.R": [(X, 1.5 * crouch)],
        "foot.L": [(X, 0.5 * crouch)],
        "foot.R": [(X, 0.5 * crouch)],
        "upper_arm.L": [(Z, 40.0 * (crouch / 45.0)), (Y, 25.0)],
        "upper_arm.R": [(Z, -40.0 * (crouch / 45.0)), (Y, -25.0)],
    }, (0.0, 0.0, lift)


def clip_wave(t):
    s = sin(2 * pi * t)
    wave = sin(2 * pi * 3 * t)
    return {
        "hips": [],
        "spine": [(Z, -4.0 + 2.0 * s)],
        "chest": [(Z, -3.0)],
        "head": [(Z, 6.0 * s), (X, -2.0)],
        "upper_arm.R": [(Y, 105.0), (X, 10.0 * s)],
        "forearm.R": [(Y, 18.0 * wave)],
        "hand.R": [(Y, 12.0 * wave)],
        "upper_arm.L": [(Z, -6.0 * s)],
        "forearm.L": [(Z, 8.0)],
        "thigh.L": [(X, 2.0 * s)],
        "thigh.R": [(X, -2.0 * s)],
    }, (0.0, 0.0, 0.002 * s)


CLIPS = {
    "idle": (clip_idle, 60),
    "walk": (clip_walk, 32),
    "run": (clip_run, 20),
    "jump": (clip_jump, 40),
    "wave": (clip_wave, 48),
}


def build_action(arm_obj, name, function, length):
    action = bpy.data.actions.new(name)
    arm_obj.animation_data_create()
    arm_obj.animation_data.action = action
    for pose_bone in arm_obj.pose.bones:
        pose_bone.rotation_mode = "QUATERNION"

    for frame in range(1, length + 1):
        t = (frame - 1) / length
        rotations, hips_location = function(t)
        for bone_name, spec in rotations.items():
            pose_bone = arm_obj.pose.bones.get(bone_name)
            if pose_bone is None:
                continue
            set_rotation(pose_bone, spec)
            pose_bone.keyframe_insert("rotation_quaternion", frame=frame)
        hips = arm_obj.pose.bones.get("hips")
        if hips is not None:
            hips.location = hips_location
            hips.keyframe_insert("location", frame=frame)
    action.use_fake_user = True
    print(f"[actions] {name}: {length} 帧，{len(action.fcurves) if hasattr(action, 'fcurves') else '?'} 条曲线")
    return action


def main():
    argv = sys.argv
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="2")
    parser.add_argument("--only", nargs="+", default=None)
    args = parser.parse_args(extra)

    rigged = os.path.join(HERE, "model", "rigged", f"{args.model}_rigged.blend")
    bpy.ops.wm.open_mainfile(filepath=rigged)
    arm_obj = next(obj for obj in bpy.data.objects if obj.type == "ARMATURE")
    for obj in list(bpy.data.objects):
        if obj.type == "MESH":
            bpy.data.objects.remove(obj, do_unlink=True)
    os.makedirs(OUT_DIR, exist_ok=True)
    print(f"[actions] 源骨架 {arm_obj.name}：{len(arm_obj.data.bones)} 根骨骼")

    names = args.only or list(CLIPS)
    for name in names:
        function, length = CLIPS[name]
        # 每个动作独立存一份，只留当前动作
        for action in list(bpy.data.actions):
            bpy.data.actions.remove(action)
        build_action(arm_obj, name, function, length)
        path = os.path.join(OUT_DIR, f"{name}.blend")
        bpy.ops.wm.save_as_mainfile(filepath=path)
        print(f"[actions] 已保存 {path}")


if __name__ == "__main__":
    main()
