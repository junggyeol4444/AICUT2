"""Render a VRM avatar (glTF binary) waist-up, arms lowered, on a transparent background.

Test-material tool for the B8 person-detection measurement (not part of the app):
  pip install moderngl pygltflib numpy pillow
  python scripts/render_vrm_avatar.py MODEL.vrm OUT.png [--yaw DEG] [--size 768]
The output can be given to scripts/check_avatar_person_scores.py --avatar-3d.
Skinning is done in numpy (linear blend), drawing in an offscreen OpenGL context
(moderngl; EGL on Linux). Materials are drawn unlit with a mild normal-based shade
(an MToon-like look); blend shapes are ignored (neutral face). Only the upper arms are
posed (lowered from the T-pose), so it is a stand-in for a streaming avatar, not a
faithful render of any tracking software.
"""
import argparse
import io
import math
import sys

import numpy as np
from PIL import Image
from pygltflib import GLTF2
import moderngl

COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
WIDTH = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}


def accessor(g, blob, index):
    acc = g.accessors[index]
    view = g.bufferViews[acc.bufferView]
    dtype = np.dtype(COMPONENT[acc.componentType])
    n = WIDTH[acc.type]
    offset = (view.byteOffset or 0) + (acc.byteOffset or 0)
    stride = view.byteStride or dtype.itemsize * n
    array = np.ndarray(shape=(acc.count, n), dtype=dtype, buffer=blob, offset=offset,
                       strides=(stride, dtype.itemsize)).copy()
    if acc.normalized and dtype.kind in 'iu':
        array = array.astype(np.float32) / np.iinfo(dtype).max
    return array


def trs(node):
    if node.matrix:
        return np.array(node.matrix, dtype=np.float64).reshape(4, 4).T
    t = np.array(node.translation or [0, 0, 0], dtype=np.float64)
    x, y, z, w = node.rotation or [0, 0, 0, 1]
    s = np.array(node.scale or [1, 1, 1], dtype=np.float64)
    r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    m = np.eye(4)
    m[:3, :3] = r * s
    m[:3, 3] = t
    return m


def globals_of(g, local):
    parent = {}
    for index, node in enumerate(g.nodes):
        for child in node.children or []:
            parent[child] = index
    result = {}

    def resolve(index):
        if index not in result:
            result[index] = (resolve(parent[index]) if index in parent else np.eye(4)) @ local[index]
        return result[index]
    for index in range(len(g.nodes)):
        resolve(index)
    return result


def human_bones(g):
    ext = g.extensions or {}
    if 'VRMC_vrm' in ext:
        return {name: item['node'] for name, item in ext['VRMC_vrm']['humanoid']['humanBones'].items()}, 1
    if 'VRM' in ext:
        return {item['bone']: item['node'] for item in ext['VRM']['humanoid']['humanBones']}, 0
    raise ValueError('not a VRM file')


def rotation_z(angle):
    c, s = math.cos(angle), math.sin(angle)
    m = np.eye(4)
    m[:3, :3] = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
    return m


def pose(g, bones, arm_down_deg):
    local = {index: trs(node) for index, node in enumerate(g.nodes)}
    rest = globals_of(g, local)
    for side in ('left', 'right'):
        upper, lower = bones.get(f'{side}UpperArm'), bones.get(f'{side}LowerArm')
        if upper is None or lower is None:
            continue
        direction = rest[lower][:3, 3] - rest[upper][:3, 3]
        world = rotation_z(-math.radians(arm_down_deg) * (1 if direction[0] > 0 else -1))
        g_rot = rest[upper][:3, :3]
        g_rot = g_rot / np.linalg.norm(g_rot, axis=0, keepdims=True)
        post = np.eye(4)
        post[:3, :3] = g_rot.T @ world[:3, :3] @ g_rot
        local[upper] = local[upper] @ post
    return globals_of(g, local)


def texture_image(g, blob, texture_index, cache):
    if texture_index in cache:
        return cache[texture_index]
    image = g.images[g.textures[texture_index].source]
    view = g.bufferViews[image.bufferView]
    data = bytes(blob[(view.byteOffset or 0):(view.byteOffset or 0) + view.byteLength])
    picture = Image.open(io.BytesIO(data)).convert('RGBA')
    cache[texture_index] = picture
    return picture


def primitives(g, blob, posed):
    """Yield (positions, normals, uvs, indices, material) in world space."""
    joint_cache = {}
    for node_index, node in enumerate(g.nodes):
        if node.mesh is None:
            continue
        if node.skin is not None:
            if node.skin not in joint_cache:
                skin = g.skins[node.skin]
                ibm = accessor(g, blob, skin.inverseBindMatrices).reshape(-1, 4, 4).transpose(0, 2, 1)
                joint_cache[node.skin] = np.stack([posed[j] @ ibm[k] for k, j in enumerate(skin.joints)])
            mats = joint_cache[node.skin]
        for prim in g.meshes[node.mesh].primitives:
            if (prim.mode if prim.mode is not None else 4) != 4:
                continue
            attrs = prim.attributes
            pos = accessor(g, blob, attrs.POSITION).astype(np.float64)
            nrm = accessor(g, blob, attrs.NORMAL).astype(np.float64) if attrs.NORMAL is not None else None
            uv = accessor(g, blob, attrs.TEXCOORD_0).astype(np.float32) if attrs.TEXCOORD_0 is not None else np.zeros((len(pos), 2), np.float32)
            if node.skin is not None and attrs.JOINTS_0 is not None:
                joints = accessor(g, blob, attrs.JOINTS_0).astype(np.int64)
                weights = accessor(g, blob, attrs.WEIGHTS_0).astype(np.float64)
                weights = weights / np.maximum(weights.sum(axis=1, keepdims=True), 1e-8)
                blend = np.einsum('vk,vkij->vij', weights, mats[joints])
                homogeneous = np.concatenate([pos, np.ones((len(pos), 1))], axis=1)
                pos = np.einsum('vij,vj->vi', blend, homogeneous)[:, :3]
                if nrm is not None:
                    nrm = np.einsum('vij,vj->vi', blend[:, :3, :3], nrm)
            else:
                m = posed[node_index]
                pos = pos @ m[:3, :3].T + m[:3, 3]
                if nrm is not None:
                    nrm = nrm @ m[:3, :3].T
            if nrm is not None:
                nrm = nrm / np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-8)
            else:
                nrm = np.zeros_like(pos)
            indices = (accessor(g, blob, prim.indices).reshape(-1).astype(np.uint32) if prim.indices is not None
                       else np.arange(len(pos), dtype=np.uint32))
            yield pos.astype(np.float32), nrm.astype(np.float32), uv, indices, prim.material


VERTEX = '''
#version 330
uniform mat4 mvp;
in vec3 in_pos; in vec3 in_nrm; in vec2 in_uv;
out vec2 v_uv; out vec3 v_nrm;
void main() { gl_Position = mvp * vec4(in_pos, 1.0); v_uv = in_uv; v_nrm = in_nrm; }
'''
FRAGMENT = '''
#version 330
uniform sampler2D tex; uniform bool has_tex; uniform vec4 factor; uniform float cutoff; uniform vec3 light;
in vec2 v_uv; in vec3 v_nrm; out vec4 color;
void main() {
  vec4 c = (has_tex ? texture(tex, v_uv) : vec4(1.0)) * factor;
  if (c.a < cutoff) discard;
  float shade = length(v_nrm) > 0.5 ? 0.82 + 0.18 * max(dot(normalize(v_nrm), light), 0.0) : 1.0;
  color = vec4(c.rgb * shade, c.a);
}
'''


def look_at(eye, target, up):
    f = target - eye
    f = f / np.linalg.norm(f)
    s = np.cross(f, up)
    s = s / np.linalg.norm(s)
    u = np.cross(s, f)
    m = np.eye(4)
    m[0, :3], m[1, :3], m[2, :3] = s, u, -f
    m[:3, 3] = -m[:3, :3] @ eye
    return m


def perspective(fov_y, aspect, near, far):
    f = 1 / math.tan(fov_y / 2)
    m = np.zeros((4, 4))
    m[0, 0], m[1, 1] = f / aspect, f
    m[2, 2], m[2, 3] = (far + near) / (near - far), 2 * far * near / (near - far)
    m[3, 2] = -1
    return m


def render(path, output, yaw_deg=0.0, size=768, arm_down=72.0, framing='waist'):
    g = GLTF2().load_binary(path)
    blob = g.binary_blob()
    bones, version = human_bones(g)
    posed = pose(g, bones, arm_down)
    head = posed[bones['head']][:3, 3]
    hips = posed[bones['hips']][:3, 3]
    eyes = [posed[bones[name]][:3, 3] for name in ('leftEye', 'rightEye') if name in bones]
    if eyes:
        facing = 1.0 if np.mean([eye[2] for eye in eyes]) > head[2] else -1.0
    else:
        facing = 1.0 if version == 1 else -1.0
    top = head[1] + (head[1] - hips[1]) * 0.42
    bottom = hips[1] - (head[1] - hips[1]) * (0.05 if framing == 'waist' else 1.6)
    centre = np.array([head[0], (top + bottom) / 2, head[2]])
    fov = math.radians(22)
    distance = (top - bottom) / 2 / math.tan(fov / 2) * 1.05
    yaw = math.radians(yaw_deg)
    eye = centre + distance * np.array([math.sin(yaw) * facing, 0.0, math.cos(yaw) * facing])
    aspect = 0.75
    mvp = perspective(fov, aspect, 0.05, 100.0) @ look_at(eye, centre, np.array([0.0, 1.0, 0.0]))
    light = np.array([math.sin(yaw) * facing, 0.6, math.cos(yaw) * facing])
    light = light / np.linalg.norm(light)

    width, height = int(size * aspect) * 2, size * 2
    ctx = (moderngl.create_standalone_context(backend='egl') if sys.platform.startswith('linux')
           else moderngl.create_standalone_context())
    fbo = ctx.framebuffer(color_attachments=[ctx.texture((width, height), 4)],
                          depth_attachment=ctx.depth_texture((width, height)))
    fbo.use()
    ctx.viewport = (0, 0, width, height)
    fbo.clear(0.0, 0.0, 0.0, 0.0, depth=1.0)
    ctx.enable(moderngl.DEPTH_TEST)
    program = ctx.program(vertex_shader=VERTEX, fragment_shader=FRAGMENT)
    program['mvp'].write(mvp.T.astype('f4').tobytes())
    program['light'].value = tuple(light)
    textures, uploaded = {}, {}
    draws = []
    for pos, nrm, uv, indices, material_index in primitives(g, blob, posed):
        material = g.materials[material_index] if material_index is not None else None
        mode = (material.alphaMode if material else 'OPAQUE') or 'OPAQUE'
        draws.append((0 if mode == 'OPAQUE' else 1 if mode == 'MASK' else 2, pos, nrm, uv, indices, material))
    for order, pos, nrm, uv, indices, material in sorted(draws, key=lambda item: item[0]):
        pbr = material.pbrMetallicRoughness if material else None
        factor = tuple((pbr.baseColorFactor if pbr and pbr.baseColorFactor else [1, 1, 1, 1]))
        tex_info = pbr.baseColorTexture if pbr else None
        has_tex = tex_info is not None
        if has_tex:
            key = tex_info.index
            if key not in uploaded:
                picture = texture_image(g, blob, key, textures)
                texture = ctx.texture(picture.size, 4, picture.tobytes())
                texture.build_mipmaps()
                texture.filter = (moderngl.LINEAR_MIPMAP_LINEAR, moderngl.LINEAR)
                texture.repeat_x = texture.repeat_y = True
                uploaded[key] = texture
            uploaded[key].use(0)
            program['tex'].value = 0
        program['has_tex'].value = has_tex
        program['factor'].value = factor
        if order == 1:
            program['cutoff'].value = float(material.alphaCutoff if material.alphaCutoff is not None else 0.5)
        else:
            program['cutoff'].value = 0.02 if order == 2 else -1.0
        if order == 2:
            ctx.enable(moderngl.BLEND)
            ctx.blend_func = (moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA, moderngl.ONE, moderngl.ONE_MINUS_SRC_ALPHA)
        else:
            ctx.disable(moderngl.BLEND)
        data = np.concatenate([pos, nrm, uv], axis=1).astype('f4')
        vbo = ctx.buffer(data.tobytes())
        ibo = ctx.buffer(indices.astype('u4').tobytes())
        vao = ctx.vertex_array(program, [(vbo, '3f 3f 2f', 'in_pos', 'in_nrm', 'in_uv')], index_buffer=ibo,
                               index_element_size=4)
        vao.render(moderngl.TRIANGLES)
        vao.release(); vbo.release(); ibo.release()
    raw = fbo.read(components=4, alignment=1)
    picture = Image.frombytes('RGBA', (width, height), raw).transpose(Image.FLIP_TOP_BOTTOM)
    picture = picture.resize((width // 2, height // 2), Image.LANCZOS)
    picture.save(output)
    ctx.release()
    return {'facing': facing, 'version': version, 'size': picture.size}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('model')
    parser.add_argument('output')
    parser.add_argument('--yaw', type=float, default=0.0)
    parser.add_argument('--size', type=int, default=768)
    parser.add_argument('--framing', choices=('waist', 'full'), default='waist')
    args = parser.parse_args()
    print(render(args.model, args.output, args.yaw, args.size, framing=args.framing))
