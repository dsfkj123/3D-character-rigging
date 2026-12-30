"""批量渲染：对 model/rigged 下每个已绑骨的 blend 渲染一套验证图。

用法（Blender 后台执行）：
    "G:\\blender\\blender.exe" -b --python batch_render.py
    "G:\\blender\\blender.exe" -b --python batch_render.py -- model/rigged/4_rigged.blend

每个模型输出到 model/preview/<模型名>/：
    01_armature_full.png   全身骨架（网格半透明）
    02_weights_front.png   正面裙摆权重分布
    03_weights_back.png    背面裙摆权重分布
    04_weights_top.png     俯视裙摆骨与扇区
    05_flare_test.png      8 根裙摆骨各外扩 12° 的形变测试
    06_flare_top.png       形变测试俯视
"""

import colorsys
import os
import sys
from math import atan2, cos, radians, sin

import bpy
import numpy as np
from mathutils import Quaternion, Vector

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
RIGGED_DIR = os.path.join(HERE, "model", "rigged")
OUT_ROOT = os.path.join(HERE, "model", "preview")
DEFAULT_MODELS = ["6", "2", "3", "4", "5"]
FLARE_DEGREES = 12.0
SHOW_FINGER_BONES = False

BONE_FACES = [
    (0, 1, 2),
    (0, 2, 3),
    (0, 3, 4),
    (0, 4, 1),
    (5, 2, 1),
    (5, 3, 2),
    (5, 4, 3),
    (5, 1, 4),
]


def collect_targets():
    argv = sys.argv
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    if not extra:
        return [os.path.join(RIGGED_DIR, f"{name}_rigged.blend") for name in DEFAULT_MODELS]
    targets = []
    for path in extra:
        if os.path.isabs(path):
            targets.append(path)
        elif os.path.exists(os.path.join(HERE, path)):
            targets.append(os.path.join(HERE, path))
        else:
            targets.append(os.path.join(RIGGED_DIR, os.path.basename(path)))
    return targets


def main_mesh():
    return max(
        (obj for obj in bpy.data.objects if obj.type == "MESH"),
        key=lambda obj: len(obj.data.vertices),
    )


def skirt_bones(arm):
    """按方位角排序，保证从正前方开始绕一圈，颜色顺序和扇区对应。"""
    bones = [bone for bone in arm.data.bones if bone.name.startswith("skirt_")]
    return sorted(bones, key=lambda bone: atan2(bone.tail_local.y, bone.tail_local.x))


def build_tint(mesh, skirt_names, palette):
    index2name = {group.index: group.name for group in mesh.vertex_groups}
    existing = mesh.data.color_attributes.get("tint")
    if existing is not None:
        mesh.data.color_attributes.remove(existing)
    attr = mesh.data.color_attributes.new(name="tint", type="FLOAT_COLOR", domain="POINT")
    for vert in mesh.data.vertices:
        total = 0.0
        rgb = Vector((0.0, 0.0, 0.0))
        for entry in vert.groups:
            name = index2name[entry.group]
            if name in palette:
                rgb += Vector(palette[name]) * entry.weight
                total += entry.weight
        if total > 1e-5:
            rgb = rgb / total
            attr.data[vert.index].color = (rgb.x, rgb.y, rgb.z, 1.0)
        else:
            attr.data[vert.index].color = (0.42, 0.42, 0.45, 1.0)
    return attr


def mesh_material(name, alpha):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    nodes.clear()
    attr_node = nodes.new("ShaderNodeAttribute")
    attr_node.attribute_name = "tint"
    shader = nodes.new("ShaderNodeBsdfPrincipled")
    shader.inputs["Roughness"].default_value = 0.55
    shader.inputs["Alpha"].default_value = alpha
    out = nodes.new("ShaderNodeOutputMaterial")
    links.new(attr_node.outputs["Color"], shader.inputs["Base Color"])
    links.new(shader.outputs["BSDF"], out.inputs["Surface"])
    return mat


def bone_material(name, color, strength):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    nodes.clear()
    emit = nodes.new("ShaderNodeEmission")
    emit.inputs["Color"].default_value = (*color, 1.0)
    emit.inputs["Strength"].default_value = strength
    out = nodes.new("ShaderNodeOutputMaterial")
    links.new(emit.outputs["Emission"], out.inputs["Surface"])
    return mat


def make_bone_object(bone, mat, radius_limit):
    head = bone.head_local.copy()
    tail = bone.tail_local.copy()
    axis = tail - head
    length = axis.length
    if length < 1e-6:
        return None
    direction = axis / length
    helper = Vector((0.0, 0.0, 1.0))
    if abs(direction.dot(helper)) > 0.95:
        helper = Vector((0.0, 1.0, 0.0))
    side_a = direction.cross(helper).normalized()
    side_b = direction.cross(side_a).normalized()
    radius = min(radius_limit, 0.085 * length)
    mid = head + axis * 0.22
    verts = [head, mid + side_a * radius, mid + side_b * radius,
             mid - side_a * radius, mid - side_b * radius, tail]
    data = bpy.data.meshes.new(f"vis_{bone.name}")
    data.from_pydata([tuple(v) for v in verts], [], BONE_FACES)
    data.materials.append(mat)
    data.update()
    obj = bpy.data.objects.new(f"vis_{bone.name}", data)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def setup_scene(center_z, height):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 24
    scene.cycles.use_denoising = True
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.exposure = -0.2
    scene.render.film_transparent = False

    world = bpy.data.worlds.new("preview_world")
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.035, 0.035, 0.045, 1.0)
    scene.world = world

    for name, loc, energy in (
        ("key", (-1.4 * height, -1.7 * height, 2.1 * height), 110.0),
        ("fill", (1.9 * height, -1.0 * height, 1.2 * height), 35.0),
        ("rim", (0.0, 2.1 * height, 1.7 * height), 30.0),
    ):
        data = bpy.data.lights.new(name, type="AREA")
        data.energy = energy
        data.size = 2.2
        obj = bpy.data.objects.new(name, data)
        obj.location = loc
        direction = Vector((0.0, 0.0, center_z)) - Vector(loc)
        obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        scene.collection.objects.link(obj)

    cam_data = bpy.data.cameras.new("preview_cam")
    cam_data.type = "ORTHO"
    camera = bpy.data.objects.new("preview_cam", cam_data)
    scene.collection.objects.link(camera)
    scene.camera = camera
    return scene, camera, cam_data


def render(scene, camera, cam_data, path, size, scale, loc, target):
    camera.location = Vector(loc)
    camera.rotation_euler = (Vector(target) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    cam_data.ortho_scale = scale
    scene.render.resolution_x = size[0]
    scene.render.resolution_y = size[1]
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    print("RENDER saved", path)


def process(path):
    name = os.path.splitext(os.path.basename(path))[0]
    if name.endswith("_rigged"):
        name = name[: -len("_rigged")]
    out_dir = os.path.join(OUT_ROOT, name)
    os.makedirs(out_dir, exist_ok=True)

    bpy.ops.wm.open_mainfile(filepath=path)
    mesh = main_mesh()
    arm = next(obj for obj in bpy.data.objects if obj.type == "ARMATURE")
    print(f"RENDER start {name}: 网格 {mesh.name} 顶点 {len(mesh.data.vertices)}")

    count = len(mesh.data.vertices)
    coords = np.empty(count * 3, dtype=np.float32)
    mesh.data.vertices.foreach_get("co", coords)
    coords = coords.reshape(count, 3)
    row = np.array(mesh.matrix_world[2], dtype=np.float32)
    zs = coords @ row[:3] + row[3]
    min_z, max_z = float(zs.min()), float(zs.max())
    height = max_z - min_z

    skirt = skirt_bones(arm)
    has_skirt = bool(skirt)
    if has_skirt:
        radius = max((bone.tail_local.x ** 2 + bone.tail_local.y ** 2) ** 0.5 for bone in skirt)
        waist_z = max(bone.head_local.z for bone in skirt)
        hem_z = min(bone.tail_local.z for bone in skirt)
        skirt_center = 0.5 * (waist_z + hem_z)
    else:
        # 没有裙摆骨（紧身衣/短裤模型）：只出全身骨架和正背面整体图
        print(f"RENDER {name}: 没有裙摆骨，只渲染整体图")
        radius = 0.0
        skirt_center = min_z + 0.42 * height

    palette = {}
    for index, bone in enumerate(skirt):
        palette[bone.name] = colorsys.hsv_to_rgb(index / len(skirt), 0.85, 1.0)
    build_tint(mesh, set(palette), palette)

    opaque = mesh_material("tint_opaque", 1.0)
    ghost = mesh_material("tint_ghost", 0.16)

    bone_objects = []
    for bone in arm.data.bones:
        if bone.name.startswith(("root", "toe")):
            continue
        if not SHOW_FINGER_BONES and bone.name.startswith(("f_", "thumb")):
            continue
        if bone.name in palette:
            mat = bone_material(f"bone_{bone.name}", palette[bone.name], 0.9)
            radius_limit = 0.016
        elif bone.name == "hips":
            mat = bone_material("bone_hips", (0.15, 0.85, 0.5), 0.9)
            radius_limit = 0.016
        else:
            mat = bone_material("bone_body", (0.35, 0.4, 0.55), 0.7)
            radius_limit = 0.012
        obj = make_bone_object(bone, mat, radius_limit)
        if obj is not None:
            bone_objects.append(obj)
    print(f"RENDER {name}: 骨架 {len(arm.data.bones)} 根，可视化骨骼 {len(bone_objects)} 根")

    def set_mesh_material(mat):
        mesh.data.materials.clear()
        mesh.data.materials.append(mat)
        for poly in mesh.data.polygons:
            poly.material_index = 0

    def show_bones(visible):
        for obj in bone_objects:
            obj.hide_render = not visible

    scene, camera, cam_data = setup_scene(0.5 * (min_z + max_z), height)
    full_center = 0.5 * (min_z + max_z)

    set_mesh_material(ghost)
    show_bones(True)
    render(scene, camera, cam_data, os.path.join(out_dir, "01_armature_full.png"),
           (900, 1200), 1.2 * height, (0.0, -2.6 * height, full_center), (0.0, 0.0, full_center))

    set_mesh_material(opaque)
    show_bones(False)
    if not has_skirt:
        render(scene, camera, cam_data, os.path.join(out_dir, "02_body_front.png"),
               (900, 1200), 1.2 * height, (0.0, -2.6 * height, full_center), (0.0, 0.0, full_center))
        render(scene, camera, cam_data, os.path.join(out_dir, "03_body_back.png"),
               (900, 1200), 1.2 * height, (0.0, 2.6 * height, full_center), (0.0, 0.0, full_center))
        print(f"RESULT {name} bones={len(arm.data.bones)} skirt_bones=0 out={out_dir}")
        return

    close_scale = 0.68 * height
    render(scene, camera, cam_data, os.path.join(out_dir, "02_weights_front.png"),
           (900, 900), close_scale, (0.0, -2.6 * height, skirt_center), (0.0, 0.0, skirt_center))
    render(scene, camera, cam_data, os.path.join(out_dir, "03_weights_back.png"),
           (900, 900), close_scale, (0.0, 2.6 * height, skirt_center), (0.0, 0.0, skirt_center))

    set_mesh_material(ghost)
    show_bones(True)
    render(scene, camera, cam_data, os.path.join(out_dir, "04_weights_top.png"),
           (1000, 1000), 3.2 * radius, (0.0, 0.0, max_z + height), (0.0, 0.0, skirt_center))

    for bone in skirt:
        pose_bone = arm.pose.bones[bone.name]
        azimuth = atan2(bone.tail_local.y, bone.tail_local.x)
        axis_world = Vector((-sin(azimuth), cos(azimuth), 0.0))
        local_axis = (bone.matrix_local.to_3x3().inverted() @ axis_world).normalized()
        pose_bone.rotation_mode = "QUATERNION"
        pose_bone.rotation_quaternion = Quaternion(local_axis, radians(-FLARE_DEGREES))
    bpy.context.view_layer.update()

    set_mesh_material(opaque)
    show_bones(False)
    render(scene, camera, cam_data, os.path.join(out_dir, "05_flare_test.png"),
           (900, 900), 0.74 * height, (0.0, -2.6 * height, skirt_center), (0.0, 0.0, skirt_center))
    render(scene, camera, cam_data, os.path.join(out_dir, "06_flare_top.png"),
           (1000, 1000), 3.8 * radius, (0.0, 0.0, max_z + height), (0.0, 0.0, skirt_center))

    print(
        f"RESULT {name} bones={len(arm.data.bones)} skirt_bones={len(skirt)}"
        f" radius={radius:.3f} out={out_dir}"
    )


def main():
    targets = collect_targets()
    print(f"RENDER targets {len(targets)}: {[os.path.basename(path) for path in targets]}")
    done = 0
    failed = []
    for path in targets:
        if not os.path.exists(path):
            print(f"RENDER skip {path}: 文件不存在")
            failed.append(path)
            continue
        try:
            process(path)
            done += 1
        except Exception:
            import traceback

            print(f"RENDER FAILED {os.path.basename(path)}")
            traceback.print_exc()
            failed.append(path)
    print(f"RENDER finished rendered={done} failed={len(failed)} {failed}")


if __name__ == "__main__":
    main()
