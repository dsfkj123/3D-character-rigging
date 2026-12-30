"""对已绑骨模型做权重平滑（主要是补救骨热失败、靠最近骨兜底的模型）。

用法（Blender 后台执行）：
    "G:\\blender\\blender.exe" -b --python smooth_weights.py -- --models 4 5 --repeat 4

流程：打开 model/rigged/<模型>_rigged.blend → 对网格所有顶点组做 vertex_group_smooth
→ 归一化 → 覆盖保存。之后再用 batch_animate.py 重新导出 GLB。
"""

import argparse
import os
import sys

import bpy

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
RIGGED_DIR = os.path.join(HERE, "model", "rigged")


def smooth_one(path, factor, repeat, expand):
    bpy.ops.wm.open_mainfile(filepath=path)
    armature = next((obj for obj in bpy.data.objects if obj.type == "ARMATURE"), None)
    meshes = [obj for obj in bpy.data.objects if obj.type == "MESH"]
    print(f"SMOOTH {os.path.basename(path)}: 网格 {len(meshes)} 个，骨骼 {len(armature.data.bones) if armature else 0}")

    total = 0
    for mesh in meshes:
        if not mesh.vertex_groups:
            continue
        bpy.ops.object.select_all(action="DESELECT")
        mesh.select_set(True)
        bpy.context.view_layer.objects.active = mesh
        bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
        mesh.data.use_paint_mask_vertex = True
        mesh.data.vertices.foreach_set("select", [True] * len(mesh.data.vertices))
        mesh.data.update()
        bpy.ops.object.vertex_group_smooth(
            group_select_mode="ALL",
            factor=factor,
            repeat=repeat,
            expand=expand,
        )
        bpy.ops.object.vertex_group_normalize_all(group_select_mode="ALL", lock_active=False)
        bpy.ops.object.mode_set(mode="OBJECT")
        print(
            f"SMOOTH {mesh.name}: 顶点 {len(mesh.data.vertices)}，"
            f"顶点组 {len(mesh.vertex_groups)}，factor={factor} repeat={repeat}"
        )
        total += len(mesh.data.vertices)

    bpy.ops.wm.save_mainfile()
    print(f"SMOOTH saved {path} (顶点 {total})")


def main():
    argv = sys.argv
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", default=["4", "5"])
    parser.add_argument("--factor", type=float, default=0.5)
    parser.add_argument("--repeat", type=int, default=4)
    parser.add_argument("--expand", type=float, default=0.0)
    args = parser.parse_args(extra)

    for name in args.models:
        path = os.path.join(RIGGED_DIR, f"{name}_rigged.blend")
        if not os.path.exists(path):
            print(f"SMOOTH skip {name}: 缺少 {path}")
            continue
        smooth_one(path, args.factor, args.repeat, args.expand)


if __name__ == "__main__":
    main()
