"""给裙摆骨加跟随摆动：按胯部加速度 + 大腿摆动速度做阻尼弹簧模拟，烘焙成关键帧。

用法（Blender 后台执行）：
    "G:\\blender\\blender.exe" -b --python skirt_sway.py -- \
        --blend model/animated/2_walk.blend --out model/animated/2_walk_sway.blend

参数：
    --blend    带动画的 blend（骨架上有 Action）
    --out      输出路径，默认在输入文件名后加 _sway
    --frames   只处理该帧区间，默认用动作自身的范围
    --amplitude 最大摆角（度，默认 7）
    --lag      腿部摆动滞后帧数（默认 2）

原理：
    每根裙摆骨绕自己的水平切线轴摆动；驱动力来自
      1) 胯部在该扇区径向上的加速度（角色加速/转身时裙摆外甩）；
      2) 两条大腿前后摆动的角速度（腿往前甩时裙摆滞后）。
    阻尼弹簧积分后按动作强度自动归一化到 --amplitude 上限，再逐帧写关键帧；
    这样静止动作不会被凭空加上摆动，剧烈动作也不会甩到穿模。
"""

import argparse
import os
import sys
from math import atan2, cos, degrees, radians, sin

import bpy
from mathutils import Quaternion, Vector

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()

STIFFNESS = 0.22
DAMPING = 0.18
POSITION_GAIN = 100.0
LEG_GAIN = 4.0


def skirt_pose_bones(arm_obj):
    """按方位角排序，保证每根骨的正负号一致。"""
    bones = [pose_bone for pose_bone in arm_obj.pose.bones if pose_bone.name.startswith("skirt_")]
    return sorted(bones, key=lambda pb: atan2(pb.bone.tail_local.y, pb.bone.tail_local.x))


def sample_drivers(arm_obj, frames):
    """采样胯部位移和两条大腿的前后摆角。"""
    scene = bpy.context.scene
    hips = arm_obj.pose.bones.get("hips")
    positions = []
    leg_swing = {"L": [], "R": []}
    for frame in frames:
        scene.frame_set(frame)
        positions.append((arm_obj.matrix_world @ hips.matrix).translation.copy())
        for side in ("L", "R"):
            pose_bone = arm_obj.pose.bones.get(f"thigh.{side}")
            if pose_bone is None:
                leg_swing[side].append(0.0)
                continue
            rest = pose_bone.bone.matrix_local.to_quaternion()
            delta = pose_bone.matrix.to_quaternion() @ rest.inverted()
            axis, angle = delta.to_axis_angle()
            leg_swing[side].append(angle * axis.x)
    return positions, leg_swing


def simulate(frames, positions, leg_swing, phi, lag):
    """单根裙摆骨的阻尼弹簧积分，返回每帧原始摆角（弧度，未归一化）。"""
    radial = Vector((cos(phi), sin(phi), 0.0))
    align = {"L": 0.5 * (1.0 + cos(phi)), "R": 0.5 * (1.0 - cos(phi))}
    angle = 0.0
    velocity = 0.0
    series = []
    for index, _frame in enumerate(frames):
        if index < 2:
            accel = 0.0
        else:
            accel = (
                positions[index] - 2.0 * positions[index - 1] + positions[index - 2]
            ).dot(radial)

        leg_velocity = 0.0
        leg_index = max(1, index - lag)
        for side in ("L", "R"):
            values = leg_swing[side]
            if len(values) < 2:
                continue
            leg_velocity += (values[leg_index] - values[leg_index - 1]) * align[side]

        force = -POSITION_GAIN * accel - LEG_GAIN * leg_velocity
        velocity += -STIFFNESS * angle - DAMPING * velocity + force
        angle += velocity
        series.append(angle)
    return series


def add_sway(arm_obj, frames, amplitude_deg=7.0, lag=2):
    frames = list(frames)
    bones = skirt_pose_bones(arm_obj)
    if not bones:
        print("[sway] 没有裙摆骨，跳过")
        return 0
    if arm_obj.pose.bones.get("hips") is None:
        print("[sway] 没有 hips，跳过")
        return 0

    positions, leg_swing = sample_drivers(arm_obj, frames)
    cap = radians(amplitude_deg)
    baked = 0

    scene = bpy.context.scene
    for pose_bone in bones:
        phi = atan2(pose_bone.bone.tail_local.y, pose_bone.bone.tail_local.x)
        tangent = Vector((-sin(phi), cos(phi), 0.0))
        local_axis = (pose_bone.bone.matrix_local.to_3x3().inverted() @ tangent).normalized()

        series = simulate(frames, positions, leg_swing, phi, lag)
        peak = max((abs(value) for value in series), default=0.0)
        if peak < 1e-9:
            print(f"[sway] {pose_bone.name}: 驱动量太小，保持静置")
            continue
        # 按动作强度归一化：静动作不摆，剧烈动作最多摆到 amplitude
        scale = cap / peak
        pose_bone.rotation_mode = "QUATERNION"
        for index, frame in enumerate(frames):
            angle = series[index] * scale
            pose_bone.rotation_quaternion = Quaternion(local_axis, angle)
            pose_bone.keyframe_insert("rotation_quaternion", frame=frame)
        baked += 1
        print(
            f"[sway] {pose_bone.name}: 方位 {degrees(phi):+.0f}°，"
            f"原始峰值 {peak:.5f}，实际最大摆角 {degrees(cap):.1f}°"
        )

    scene.frame_set(frames[0])
    print(f"[sway] 已为 {baked}/{len(bones)} 根裙摆骨烘焙摆动")
    return baked


def parse_args():
    argv = sys.argv
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--blend", required=True)
    parser.add_argument("--out", default="")
    parser.add_argument("--frames", nargs=2, type=int, default=None)
    parser.add_argument("--amplitude", type=float, default=7.0)
    parser.add_argument("--lag", type=int, default=2)
    return parser.parse_args(extra)


def main():
    args = parse_args()
    blend_path = args.blend if os.path.isabs(args.blend) else os.path.join(HERE, args.blend)
    bpy.ops.wm.open_mainfile(filepath=blend_path)
    arm_obj = next(obj for obj in bpy.data.objects if obj.type == "ARMATURE")
    action = getattr(arm_obj.animation_data, "action", None)
    if action is None:
        raise RuntimeError("这个骨架没有动作，先用 retarget_anim.py 套一段动作")

    if args.frames:
        start, end = args.frames
    else:
        start, end = int(action.frame_range[0]), int(action.frame_range[1])
    print(f"[sway] 动作 {action.name} 帧区间 {start}-{end}")

    add_sway(arm_obj, range(start, end + 1), amplitude_deg=args.amplitude, lag=args.lag)

    out = args.out
    if not out:
        stem, ext = os.path.splitext(blend_path)
        out = f"{stem}_sway{ext}"
    elif not os.path.isabs(out):
        out = os.path.join(HERE, out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=out)
    print(f"[sway] 已保存 {out}")


if __name__ == "__main__":
    main()
