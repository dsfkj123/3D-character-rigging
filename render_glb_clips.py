"""从动画库 GLB 里挑片段，重定向到本项目模型并渲染成 MP4。

用法（Blender 后台执行）：
    "G:\\blender\\blender.exe" -b --python render_glb_clips.py -- \
        --glb "model/Universal Animation Library[Standard]/Unreal-Godot/UAL1_Standard_RM.glb" \
        --clips Idle_Loop Jog_Fwd_Loop Sprint_Loop Dance_Loop --model 2

输出：model/preview/video/<模型>_<片段>.mp4
"""

import argparse
import os
import shutil
import subprocess
import sys

import bpy

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
sys.path.insert(0, HERE)
import render_actions_video as rav
import retarget_anim
import skirt_sway

OUT_DIR = os.path.join(HERE, "model", "preview", "video")
FRAMES_DIR = os.path.join(HERE, "model", "preview", "_frames")


def resolve_models(value):
    """--model 支持 "2" / "all" / 具体的 blend 路径。"""
    if value in ("all", "*"):
        folder = os.path.join(HERE, "model", "rigged")
        return sorted(
            os.path.join(folder, name)
            for name in os.listdir(folder)
            if name.endswith("_rigged.blend")
        )
    if value.endswith(".blend"):
        return [value if os.path.isabs(value) else os.path.join(HERE, value)]
    return [os.path.join(HERE, "model", "rigged", f"{value}_rigged.blend")]


def render_clip(model_path, glb_path, clip_name, samples, res, fps, ffmpeg, amplitude, in_place):
    model_name = os.path.splitext(os.path.basename(model_path))[0].replace("_rigged", "")
    print(f"CLIP start {model_name} <- {clip_name}")

    bpy.ops.wm.open_mainfile(filepath=model_path)
    arm = next(obj for obj in bpy.data.objects if obj.type == "ARMATURE")
    before = {obj.name for obj in bpy.data.objects}

    source = retarget_anim.load_source(glb_path)
    # 动画库 GLB 里可能带演示网格，渲染前清掉
    for obj in list(bpy.data.objects):
        if obj.name not in before and obj.type != "ARMATURE":
            bpy.data.objects.remove(obj, do_unlink=True)

    action = bpy.data.actions.get(clip_name)
    if action is None:
        raise RuntimeError(f"GLB 里没有片段 {clip_name}")
    source.animation_data_create()
    source.animation_data.action = action

    produced = retarget_anim.retarget(
        source, arm, hips=True, action_name=clip_name, in_place=in_place
    )
    start, end = int(produced.frame_range[0]), int(produced.frame_range[1])
    swayed = skirt_sway.add_sway(arm, range(start, end + 1), amplitude_deg=amplitude, lag=2)

    for obj in list(bpy.data.objects):
        if obj.type == "ARMATURE" and obj is not arm:
            bpy.data.objects.remove(obj, do_unlink=True)
    keep = arm.animation_data.action if arm.animation_data else None
    for other in list(bpy.data.actions):
        if other is not keep:
            bpy.data.actions.remove(other)

    scene = rav.setup_scene(samples, res, fps)
    scene.frame_start, scene.frame_end = start, end
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"

    stem = f"{model_name}_{clip_name}"
    frames_dir = os.path.join(FRAMES_DIR, stem)
    if os.path.isdir(frames_dir):
        shutil.rmtree(frames_dir)
    os.makedirs(frames_dir, exist_ok=True)
    scene.render.filepath = frames_dir + os.sep
    bpy.ops.render.render(animation=True)

    os.makedirs(OUT_DIR, exist_ok=True)
    mp4_path = os.path.join(OUT_DIR, stem + ".mp4")
    subprocess.run(
        [
            ffmpeg, "-y", "-framerate", str(fps), "-i", os.path.join(frames_dir, "%04d.png"),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", mp4_path,
        ],
        check=True,
        capture_output=True,
    )
    shutil.rmtree(frames_dir, ignore_errors=True)
    size_mb = os.path.getsize(mp4_path) / 1024 / 1024
    print(
        f"RESULT {stem} frames={start}-{end} fps={fps} sway_bones={swayed}"
        f" video={mp4_path} size={size_mb:.1f}MB"
    )


def main():
    argv = sys.argv
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--glb", required=True)
    parser.add_argument("--clips", nargs="+", required=True)
    parser.add_argument("--model", default="2")
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--res", nargs=2, type=int, default=[480, 800])
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--amplitude", type=float, default=7.0)
    parser.add_argument("--ffmpeg", default="")
    parser.add_argument("--keep-root-motion", action="store_true",
                        help="保留水平位移（默认去掉，避免带 root motion 的动作跑出画面）")
    args = parser.parse_args(extra)

    glb_path = args.glb if os.path.isabs(args.glb) else os.path.join(HERE, args.glb)
    models = resolve_models(args.model)
    ffmpeg = rav.find_ffmpeg(args.ffmpeg)
    print(f"CLIP glb={glb_path}")
    print(f"CLIP models={[os.path.basename(path) for path in models]}")
    print(f"CLIP clips={args.clips} ffmpeg={ffmpeg}")

    done = 0
    failed = []
    for model_path in models:
        for clip in args.clips:
            try:
                render_clip(
                    model_path, glb_path, clip, args.samples, tuple(args.res), args.fps,
                    ffmpeg, args.amplitude, in_place=not args.keep_root_motion,
                )
                done += 1
            except Exception:
                import traceback

                print(f"CLIP FAILED {os.path.basename(model_path)} :: {clip}")
                traceback.print_exc()
                failed.append(f"{os.path.basename(model_path)}::{clip}")
    print(f"CLIP finished rendered={done} failed={len(failed)} {failed}")


if __name__ == "__main__":
    main()
