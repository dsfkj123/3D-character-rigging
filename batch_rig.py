"""批量绑骨：对 model 目录下的多个 glb 逐个跑 blender_rig 的绑骨流程。

用法（Blender 后台执行）：
    "G:\\blender\\blender.exe" -b --python batch_rig.py
    "G:\\blender\\blender.exe" -b --python batch_rig.py -- model/2.glb model/3.glb

输出：model/rigged/<文件名>_rigged.blend，并在控制台打印每个文件的 SUMMARY。
单个文件失败不会中断整批，失败原因会打印在该文件的 FAILED 行里。
"""

import os
import sys
import time
import traceback

import bpy

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
sys.path.insert(0, HERE)
import blender_rig

MODEL_DIR = os.path.join(HERE, "model")
OUT_DIR = os.path.join(MODEL_DIR, "rigged")
DEFAULT_MODELS = ["6.glb", "2.glb", "3.glb", "4.glb", "5.glb"]
SKIP_IF_RIGGED = True  # 输入自带骨架时跳过，避免叠出第二套 Rig


def collect_targets():
    argv = sys.argv
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    if not extra:
        return [os.path.join(MODEL_DIR, name) for name in DEFAULT_MODELS]
    targets = []
    for path in extra:
        if os.path.isabs(path):
            targets.append(path)
        elif os.path.exists(os.path.join(HERE, path)):
            targets.append(os.path.join(HERE, path))
        else:
            targets.append(os.path.join(MODEL_DIR, path))
    return targets


def pick_main_mesh():
    """glb 可能拆成多个网格对象，取顶点最多的那个当主体。"""
    meshes = [obj for obj in bpy.data.objects if obj.type == "MESH"]
    if not meshes:
        return None
    return max(meshes, key=lambda obj: len(obj.data.vertices))


def audit(mesh, arm):
    index2name = {group.index: group.name for group in mesh.vertex_groups}
    skirt_names = {bone.name for bone in arm.data.bones if bone.name.startswith("skirt_")}
    unweighted = 0
    skirt_driven = 0
    for vert in mesh.data.vertices:
        total = sum(entry.weight for entry in vert.groups)
        if total <= 1e-4:
            unweighted += 1
            continue
        if any(index2name[entry.group] in skirt_names for entry in vert.groups):
            skirt_driven += 1
    return {
        "bones": len(arm.data.bones),
        "skirt_bones": len(skirt_names),
        "verts": len(mesh.data.vertices),
        "unweighted": unweighted,
        "skirt_driven": skirt_driven,
    }


def process(path):
    started = time.time()
    name = os.path.basename(path)
    print(f"BATCH start {name}")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=path)

    before = {obj.name for obj in bpy.data.objects if obj.type == "ARMATURE"}
    rigged_input = sorted(
        obj.name for obj in bpy.data.objects if obj.type == "ARMATURE" and len(obj.data.bones) > 1
    )
    if SKIP_IF_RIGGED and rigged_input:
        print(f"BATCH skip {name}: 输入已带骨架 {rigged_input}，跳过以免重复绑定")
        return

    mesh = pick_main_mesh()
    if mesh is None:
        print(f"BATCH skip {name}: 没有网格对象")
        return

    bpy.ops.object.select_all(action="DESELECT")
    mesh.select_set(True)
    bpy.context.view_layer.objects.active = mesh
    print(f"BATCH rig {name}: 网格 {mesh.name}，顶点 {len(mesh.data.vertices)}")

    blender_rig.main()

    new_armatures = [
        obj for obj in bpy.data.objects
        if obj.type == "ARMATURE" and obj.name not in before
    ]
    if not new_armatures:
        print(f"BATCH fail {name}: 没有生成骨架")
        return
    arm = new_armatures[0]

    stats = audit(mesh, arm)
    os.makedirs(OUT_DIR, exist_ok=True)
    out_path = os.path.join(OUT_DIR, f"{os.path.splitext(name)[0]}_rigged.blend")
    bpy.ops.wm.save_as_mainfile(filepath=out_path)
    elapsed = time.time() - started
    print(
        f"SUMMARY {name} bones={stats['bones']} skirt_bones={stats['skirt_bones']} "
        f"verts={stats['verts']} unweighted={stats['unweighted']} "
        f"skirt_driven={stats['skirt_driven']} out={out_path} sec={elapsed:.0f}"
    )


def main():
    targets = collect_targets()
    print(f"BATCH targets {len(targets)}: {[os.path.basename(path) for path in targets]}")
    done = 0
    failed = []
    for path in targets:
        if not os.path.exists(path):
            print(f"BATCH skip {path}: 文件不存在")
            failed.append(path)
            continue
        try:
            process(path)
            done += 1
        except Exception:
            print(f"BATCH FAILED {os.path.basename(path)}")
            traceback.print_exc()
            failed.append(path)
    print(f"BATCH finished processed={done} failed={len(failed)} {failed}")


if __name__ == "__main__":
    main()
