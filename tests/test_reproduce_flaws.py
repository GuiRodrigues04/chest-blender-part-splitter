"""Verify the extracted relief in world coordinates for both loop orders."""

import math
import sys
import os
import bpy
import bmesh
from mathutils import Vector, Euler

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.geometry_loop import slice_mesh_by_loop


def create_protrusion_fixture(name="ProtrusionModel", loc=(10, 20, 30), rot=(0, 0, 0), scale=(1, 1, 1)):
    """Cria a fixture exata descrita no plano:
    Base 60x60x20 mm, saliência 24x18x15 mm com paredes inclinadas, malha contínua manifold.
    Dimensões em mm (assumindo 1 BU = 1 mm para a geometria interna ou escalada).
    """
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete()

    bm = bmesh.new()
    
    # 1. Base 60x60x20: X [-30, 30], Y [-30, 30], Z [0, 20]
    # Cria o cubo base
    bmesh.ops.create_cube(bm, size=1.0)
    # Escala para 60x60x20 e posiciona de 0 a 20 em Z
    bmesh.ops.scale(bm, vec=Vector((60.0, 60.0, 20.0)), verts=bm.verts[:])
    bmesh.ops.translate(bm, vec=Vector((0.0, 0.0, 10.0)), verts=bm.verts[:])
    
    # Top face da base está em Z=20
    bm.faces.ensure_lookup_table()
    top_face = [f for f in bm.faces if abs(f.calc_center_median().z - 20.0) < 1e-4][0]
    
    # Subdivide a face superior para criar a base da saliência 24x18 em Z=20
    # Inset face top
    bmesh.ops.inset_individual(bm, faces=[top_face], thickness=18.0, depth=0.0)
    protrusion_base_face = top_face
    
    # Ajusta os 4 vértices para formar o retângulo 24x18 (X [-12, 12], Y [-9, 9], Z=20)
    for v in protrusion_base_face.verts:
        sx = 12.0 if v.co.x > 0 else -12.0
        sy = 9.0 if v.co.y > 0 else -9.0
        v.co.x = sx
        v.co.y = sy
        v.co.z = 20.0
        
    # Extrude para criar a saliência com altura 15 mm (Z de 20 a 35) e paredes inclinadas
    ext_res = bmesh.ops.extrude_face_region(bm, geom=[protrusion_base_face])
    ext_verts = [v for v in ext_res["geom"] if isinstance(v, bmesh.types.BMVert)]
    # The original face is internal after the extrusion.
    if protrusion_base_face.is_valid and all(len(e.link_faces) == 3 for e in protrusion_base_face.edges):
        bmesh.ops.delete(bm, geom=[protrusion_base_face], context='FACES_ONLY')
    
    # Eleva os vértices extrudados para Z=35 e inclina as paredes (contrai para 20x14)
    for v in ext_verts:
        v.co.z = 35.0
        v.co.x *= (20.0 / 24.0)
        v.co.y *= (14.0 / 18.0)
        
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.location = Vector(loc)
    obj.rotation_euler = Euler(rot)
    obj.scale = Vector(scale)
    bpy.context.view_layer.update()
    return obj


def test_reproduce():
    print("===============================================================")
    print("=== REPRODUZINDO FALHAS APONTADAS NO PLANO (ETAPAS 1 E 2) ===")
    print("===============================================================")
    
    obj = create_protrusion_fixture(loc=(50.0, 100.0, 20.0))
    print(f"\n[1] Fixture criada em loc={obj.location}, rot={obj.rotation_euler}, scale={obj.scale}")
    
    # Encontrar as 4 arestas da base da saliência (Z=20 local)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.edges.ensure_lookup_table()
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    
    loop_edges = []
    for e in bm.edges:
        if abs(e.verts[0].co.z - 20.0) < 1e-4 and abs(e.verts[1].co.z - 20.0) < 1e-4:
            # Deve estar no contorno da saliência: X em [-12, 12] e Y em [-9, 9]
            if (abs(e.verts[0].co.x) <= 12.001 and abs(e.verts[0].co.y) <= 9.001 and
                abs(e.verts[1].co.x) <= 12.001 and abs(e.verts[1].co.y) <= 9.001):
                # Aresta compartilhada entre parede inclinada e face da base
                loop_edges.append(e)
                
    print(f"    Arestas do loop encontradas na base da saliência: {len(loop_edges)}")
    loop_verts = set()
    for e in loop_edges:
        loop_verts.add(e.verts[0].index)
        loop_verts.add(e.verts[1].index)
    assert len(loop_verts) == 4 and all(e.is_manifold for e in bm.edges)
    loop_vert_indices = sorted(loop_verts, key=lambda i: math.atan2(bm.verts[i].co.y, bm.verts[i].co.x))
    
    # Achar face-semente da saliência (Z > 20)
    seed_face = [f for f in bm.faces if f.calc_center_median().z > 30.0][0]
    seed_face_index = seed_face.index
    bm.free()
    
    previous = None
    bpy.context.scene.unit_settings.scale_length = .001
    for order in (loop_vert_indices, loop_vert_indices[::-1]):
        result = slice_mesh_by_loop(obj, obj.name, order, seed_face_index, bpy.context.scene)
        try:
            points = [v.co for v in result.bm_a.verts]
            center = sum(points, Vector()) / len(points)
            assert (center - Vector((50, 100, 47.5))).length < .001, center
            assert all(e.is_manifold for part in result for e in part.edges)
            normal = result.interface.normal_a_to_b_world
            if previous is not None:
                assert normal.dot(previous) > .999
            previous = normal.copy()
        finally:
            result.bm_a.free()
            result.bm_b.free()

if __name__ == "__main__":
    test_reproduce()
