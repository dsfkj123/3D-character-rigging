"""批量：给每个已绑骨的模型套同一段动作 → 烘焙裙摆跟随 → 导出 GLB。

用法（Blender 后台执行）：
    "G:\\blender\\blender.exe" -b --python batch_animate.py -- --source walk.fbx
    "G:\\blender\\blender.exe" -b --python batch_animate.py -- --source walk.fbx run.fbx --models 2 4

参数：
    --source    一个或多个动作文件（.fbx / .bvh / .blend），会为每个模型 × 每个动作各出一份
    --models    只处理这些模型（默认 model/rigged 下全部 *_rigged.blend）
    --out       GLB 输出目录，默认 model/animated
    --amplitude 裙摆最大摆角（度，默认 7）
    --lag       裙摆跟随滞后帧数（默认 2）
    --no-sway   不加裙摆摆动
    --keep-blend 同时保存一份带动画的 blend
    --verify    导出后重新导入 GLB，检查骨骼/动作/时长是否正常

输出：model/animated/<模型>_<动作>.glb
"""

import argparse
import os
import sys

import bpy

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
sys.path.insert(0, HERE)
import retarget_anim
import skirt_sway

RIGGED_DIR = os.path.join(HERE, "model", "rigged")
OUT_DIR = os.path.join(HERE, "output")


def collect_models(names):
    if names:
        return [
            os.path.join(RIGGED_DIR, f"{name}_rigged.blend")
            if not name.endswith(".blend")
            else (name if os.path.isabs(name) else os.path.join(HERE, name))
            for name in names
        ]
    return sorted(
        os.path.join(RIGGED_DIR, filename)
        for filename in os.listdir(RIGGED_DIR)
        if filename.endswith("_rigged.blend")
    )


def export_glb(path, mode="ACTIONS"):
    bpy.ops.export_scene.gltf(
        filepath=path,
        export_format="GLB",
        export_animations=True,
        export_animation_mode=mode,
        export_yup=True,
    )


def verify_glb(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=path)
    armatures = [obj for obj in bpy.data.objects if obj.type == "ARMATURE"]
    meshes = [obj for obj in bpy.data.objects if obj.type == "MESH"]
    actions = [(action.name, tuple(round(v) for v in action.frame_range)) for action in bpy.data.actions]
    return {
        "armatures": len(armatures),
        "bones": max((len(obj.data.bones) for obj in armatures), default=0),
        "meshes": len(meshes),
        "actions": actions,
    }


def process(model_path, source_path, out_dir, args):
    model_name = os.path.splitext(os.path.basename(model_path))[0].replace("_rigged", "")
    anim_name = os.path.splitext(os.path.basename(source_path))[0]
    print(f"ANIM start {model_name} <- {anim_name}")

    bpy.ops.wm.open_mainfile(filepath=model_path)
    target = next(obj for obj in bpy.data.objects if obj.type == "ARMATURE")
    before_objects = {obj.name for obj in bpy.data.objects}
    source = retarget_anim.load_source(source_path)
    # 动画库 GLB 常自带演示网格，不要让它混进导出结果
    for obj in list(bpy.data.objects):
        if obj.name not in before_objects and obj.type != "ARMATURE":
            bpy.data.objects.remove(obj, do_unlink=True)
    print(f"ANIM {model_name}: 目标 {len(target.data.bones)} 骨，源 {len(source.data.bones)} 骨")

    # 动作源里的全部片段（GLB/FBX 动画库会一次带进多段）
    clips = list(bpy.data.actions) if args.all_clips else []

    produced = []
    swayed = 0
    start, end = 0, 0
    if not args.all_clips:
        action = retarget_anim.retarget(
            source, target, hips=True, action_name=anim_name, in_place=args.in_place
        )
        start, end = int(action.frame_range[0]), int(action.frame_range[1])
        if not args.no_sway:
            swayed = skirt_sway.add_sway(
                target, range(start, end + 1), amplitude_deg=args.amplitude, lag=args.lag
            )
        produced.append((anim_name, action))
    for clip in clips:
        if clip.name == anim_name:
            continue
        source.animation_data_create()
        source.animation_data.action = clip
        baked = retarget_anim.retarget(
            source, target, hips=True, action_name=clip.name, in_place=args.in_place
        )
        clip_start, clip_end = int(baked.frame_range[0]), int(baked.frame_range[1])
        if not args.no_sway:
            swayed += skirt_sway.add_sway(
                target, range(clip_start, clip_end + 1),
                amplitude_deg=args.amplitude, lag=args.lag,
            )
        produced.append((clip.name, baked))
    if args.all_clips:
        print(f"ANIM {model_name}: 共导入 {len(produced)} 段动作")

    for obj in list(bpy.data.objects):
        if obj.type == "ARMATURE" and obj is not target:
            bpy.data.objects.remove(obj, do_unlink=True)
    # 源骨架自带动作会被一并导出成一个多余的动画轨道，只保留自己烘焙的动作
    keep = {baked for _, baked in produced}
    for other in list(bpy.data.actions):
        if other not in keep:
            bpy.data.actions.remove(other)

    if args.all_clips:
        # 源动作删掉后再统一命名，避免撞名变 .001
        for name, baked in produced:
            baked.name = name
            baked.use_fake_user = True
            track = target.animation_data.nla_tracks.new()
            track.name = name
            strip = track.strips.new(name, int(baked.frame_range[0]), baked)
            strip.name = name
        target.animation_data.action = None
        start, end = 0, 0

    os.makedirs(out_dir, exist_ok=True)
    stem = f"{model_name}_{anim_name}" + ("_all" if args.all_clips else "")
    glb_path = os.path.join(out_dir, stem + ".glb")
    export_glb(glb_path, mode="NLA_TRACKS" if args.all_clips else "ACTIONS")
    size_mb = os.path.getsize(glb_path) / 1024 / 1024
    print(
        f"RESULT {stem} bones={len(target.data.bones)} frames={start}-{end}"
        f" skirt_sway_bones={swayed} glb={glb_path} size={size_mb:.1f}MB"
    )

    if args.keep_blend:
        blend_path = os.path.join(out_dir, stem + ".blend")
        bpy.ops.wm.save_as_mainfile(filepath=blend_path)
        print(f"ANIM saved blend {blend_path}")

    if args.verify:
        info = verify_glb(glb_path)
        print(
            f"VERIFY {stem} armatures={info['armatures']} bones={info['bones']}"
            f" meshes={info['meshes']} actions={info['actions']}"
        )


def parse_args():
    argv = sys.argv
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", nargs="+", required=True)
    parser.add_argument("--models", nargs="+", default=None)
    parser.add_argument("--out", default=OUT_DIR)
    parser.add_argument("--amplitude", type=float, default=7.0)
    parser.add_argument("--lag", type=int, default=2)
    parser.add_argument("--no-sway", action="store_true")
    parser.add_argument("--in-place", action="store_true")
    parser.add_argument("--all-clips", action="store_true")
    parser.add_argument("--keep-blend", action="store_true")
    parser.add_argument("--verify", action="store_true")
    return parser.parse_args(extra)


def main():
    args = parse_args()
    sources = [
        path if os.path.isabs(path) else os.path.join(HERE, path) for path in args.source
    ]
    models = collect_models(args.models)
    out_dir = args.out if os.path.isabs(args.out) else os.path.join(HERE, args.out)
    print(f"ANIM models={[os.path.basename(p) for p in models]}")
    print(f"ANIM sources={[os.path.basename(p) for p in sources]}")

    done = 0
    failed = []
    for model_path in models:
        for source_path in sources:
            if not os.path.exists(model_path):
                print(f"ANIM skip {model_path}: 文件不存在")
                failed.append(model_path)
                continue
            try:
                process(model_path, source_path, out_dir, args)
                done += 1
            except Exception:
                import traceback

                print(f"ANIM FAILED {os.path.basename(model_path)} <- {os.path.basename(source_path)}")
                traceback.print_exc()
                failed.append(f"{os.path.basename(model_path)}<-{os.path.basename(source_path)}")
    print(f"ANIM finished exported={done} failed={len(failed)} {failed}")


if __name__ == "__main__":
    main()
