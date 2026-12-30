"""把动作渲染成 MP4：套动作 → 裙摆跟随 → 逐帧渲染。

用法（Blender 后台执行）：
    "G:\\blender\\blender.exe" -b --python render_actions_video.py -- --model 2
    "G:\\blender\\blender.exe" -b --python render_actions_video.py -- --model 2 --actions walk run

输出：model/preview/video/<模型>_<动作>.mp4（24fps，H.264）
参数：--samples 采样数（默认 10）、--res 分辨率（默认 480 800）、--fps 帧率
"""

import argparse
import os
import shutil
import subprocess
import sys

import bpy
from mathutils import Vector

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
sys.path.insert(0, HERE)
import retarget_anim
import skirt_sway

ACTIONS_DIR = os.path.join(HERE, "model", "actions")
OUT_DIR = os.path.join(HERE, "model", "preview", "video")
FRAMES_DIR = os.path.join(HERE, "model", "preview", "_frames")
FFMPEG_CANDIDATES = [
    os.environ.get("FFMPEG", ""),
    r"D:\py_pro\Server\ffmpeg\bin\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
]


def find_ffmpeg(explicit=""):
    """这个 Blender 构建没有 FFMPEG 输出，只能先出 PNG 再用外部 ffmpeg 合成。"""
    if explicit:
        return explicit
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in FFMPEG_CANDIDATES:
        if candidate and os.path.exists(candidate):
            return candidate
    raise RuntimeError("找不到 ffmpeg，请用 --ffmpeg 指定路径")


def setup_scene(samples, res, fps):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = False
    scene.view_settings.view_transform = "Standard"
    scene.render.resolution_x, scene.render.resolution_y = res
    scene.render.resolution_percentage = 100
    scene.render.fps = fps

    world = bpy.data.worlds.new("video_world")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.045, 0.05, 0.06, 1.0)
    scene.world = world

    for name, loc, energy, size in (
        ("key", (-1.9, -2.3, 2.4), 150.0, 2.2),
        ("fill", (2.2, -1.4, 1.3), 45.0, 2.0),
        ("rim", (0.4, 2.4, 1.9), 55.0, 2.0),
    ):
        data = bpy.data.lights.new(name, type="AREA")
        data.energy = energy
        data.size = size
        obj = bpy.data.objects.new(name, data)
        obj.location = loc
        obj.rotation_euler = (Vector((0.0, 0.0, 0.75)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
        scene.collection.objects.link(obj)

    cam_data = bpy.data.cameras.new("video_cam")
    cam_data.lens = 55.0
    camera = bpy.data.objects.new("video_cam", cam_data)
    camera.location = (-1.15, -2.65, 1.05)
    camera.rotation_euler = (
        (Vector((0.0, 0.0, 0.58)) - Vector(camera.location)).to_track_quat("-Z", "Y").to_euler()
    )
    scene.collection.objects.link(camera)
    scene.camera = camera
    return scene


def render_one(model_path, action_path, out_dir, samples, res, fps, ffmpeg):
    action_name = os.path.splitext(os.path.basename(action_path))[0]
    model_name = os.path.splitext(os.path.basename(model_path))[0].replace("_rigged", "")
    print(f"VIDEO start {model_name} <- {action_name}")

    bpy.ops.wm.open_mainfile(filepath=model_path)
    arm = next(obj for obj in bpy.data.objects if obj.type == "ARMATURE")
    source = retarget_anim.load_source(action_path)
    produced = retarget_anim.retarget(source, arm, hips=True, action_name=action_name)
    start, end = int(produced.frame_range[0]), int(produced.frame_range[1])
    swayed = skirt_sway.add_sway(arm, range(start, end + 1), amplitude_deg=7.0, lag=2)

    for obj in list(bpy.data.objects):
        if obj.type == "ARMATURE" and obj is not arm:
            bpy.data.objects.remove(obj, do_unlink=True)
    keep = arm.animation_data.action if arm.animation_data else None
    for other in list(bpy.data.actions):
        if other is not keep:
            bpy.data.actions.remove(other)

    scene = setup_scene(samples, res, fps)
    scene.frame_start, scene.frame_end = start, end
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"

    stem = f"{model_name}_{action_name}"
    frames_dir = os.path.join(FRAMES_DIR, stem)
    if os.path.isdir(frames_dir):
        shutil.rmtree(frames_dir)
    os.makedirs(frames_dir, exist_ok=True)
    scene.render.filepath = frames_dir + os.sep
    bpy.ops.render.render(animation=True)

    os.makedirs(out_dir, exist_ok=True)
    mp4_path = os.path.join(out_dir, stem + ".mp4")
    command = [
        ffmpeg, "-y", "-framerate", str(fps), "-i", os.path.join(frames_dir, "%04d.png"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", mp4_path,
    ]
    subprocess.run(command, check=True, capture_output=True)
    size_mb = os.path.getsize(mp4_path) / 1024 / 1024
    shutil.rmtree(frames_dir, ignore_errors=True)
    print(
        f"RESULT {stem} frames={start}-{end} fps={fps} sway_bones={swayed}"
        f" video={mp4_path} size={size_mb:.1f}MB"
    )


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


def main():
    argv = sys.argv
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="2")
    parser.add_argument("--actions", nargs="+", default=None)
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--res", nargs=2, type=int, default=[480, 800])
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--ffmpeg", default="")
    args = parser.parse_args(extra)
    ffmpeg = find_ffmpeg(args.ffmpeg)
    print(f"VIDEO ffmpeg={ffmpeg}")

    models = resolve_models(args.model)
    names = args.actions or sorted(
        filename[:-6] for filename in os.listdir(ACTIONS_DIR) if filename.endswith(".blend")
    )
    print(f"VIDEO models={[os.path.basename(path) for path in models]}")
    print(f"VIDEO actions={names}")
    done = 0
    failed = []
    for model_path in models:
        for name in names:
            path = os.path.join(ACTIONS_DIR, f"{name}.blend")
            if not os.path.exists(path):
                print(f"VIDEO skip {name}: 缺少 {path}")
                failed.append(name)
                continue
            try:
                render_one(
                    model_path, path, OUT_DIR, args.samples, tuple(args.res), args.fps, ffmpeg
                )
                done += 1
            except Exception:
                import traceback

                print(f"VIDEO FAILED {os.path.basename(model_path)} :: {name}")
                traceback.print_exc()
                failed.append(f"{os.path.basename(model_path)}::{name}")
    print(f"VIDEO finished rendered={done} failed={len(failed)} {failed}")


if __name__ == "__main__":
    main()
