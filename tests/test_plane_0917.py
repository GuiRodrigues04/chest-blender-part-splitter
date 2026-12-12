"""Regressions for planar clipping and speculative cap topology."""
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import bmesh
import bpy
from mathutils import Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src import geometry_material
from src.diagnostic import validate_bmesh_mesh_geometry
from src.geometry_plane import slice_mesh_by_plane
from src.geometry_quad_cap import finish_cut_mesh, finish_cut_pair


def visible_volume_mm3(mesh):
    mesh.calc_loop_triangles()
    points = [tuple(float(axis) * 1000 for axis in v.co) for v in mesh.vertices]
    terms = []
    for triangle in mesh.loop_triangles:
        a, b, c = [points[i] for i in triangle.vertices]
        terms.append(a[0] * (b[1] * c[2] - b[2] * c[1])
                     + a[1] * (b[2] * c[0] - b[0] * c[2])
                     + a[2] * (b[0] * c[1] - b[1] * c[0]))
    return abs(math.fsum(terms)) / 6


class Plane0917Tests(unittest.TestCase):
    def mesh(self, name):
        mesh = bpy.data.meshes.new(name)
        self.addCleanup(bpy.data.meshes.remove, mesh, do_unlink=True)
        return mesh

    def cut(self, source, origin, normal, gap=0):
        a, b = self.mesh("Cut A"), self.mesh("Cut B")
        result = slice_mesh_by_plane(source, Matrix.Identity(4), origin, normal, a, b,
                                     part_clearance_mm=gap)
        return a, b, result

    def assert_printable(self, mesh):
        bm = bmesh.new()
        try:
            bm.from_mesh(mesh)
            report = validate_bmesh_mesh_geometry(bm, 1000)
        finally:
            bm.free()
        self.assertTrue(report["is_valid"], report)
        self.assertTrue(report["is_manifold"], report)

    def test_warped_polygons_preserve_visible_volume_and_attributes(self):
        source = self.mesh("Warped prism")
        count = 7
        vertices = []
        for z, rx, ry, twist in ((-.024, .030, .023, 0), (.019, .026, .018, .34)):
            for index in range(count):
                angle = math.tau * index / count + twist
                vertices.append((rx * math.cos(angle), ry * math.sin(angle), z))
        faces = [tuple(reversed(range(count))), tuple(range(count, 2 * count))]
        for i in range(count):
            j = (i + 1) % count
            faces.append((i, j, j + count, i + count))
        source.from_pydata(vertices, [], faces)
        for index in range(2):
            material = bpy.data.materials.new(f"Test material {index}")
            self.addCleanup(bpy.data.materials.remove, material, do_unlink=True)
            source.materials.append(material)
        uvs = source.uv_layers.new(name="Mapped").uv
        for polygon in source.polygons:
            polygon.material_index = int(len(polygon.vertices) == 4)
            for index in polygon.loop_indices:
                point = source.vertices[source.loops[index].vertex_index].co
                uvs[index].vector = (point.x * 10 + polygon.material_index, point.y * 10)
        initial_volume = visible_volume_mm3(source)
        section_z = .0016
        a, b, result = self.cut(source, Vector((0, 0, section_z)), Vector((0, 0, 1)))
        self.assertEqual([len(p.vertices) for p in source.polygons], [count, count] + [4] * count)
        self.assertAlmostEqual(initial_volume, visible_volume_mm3(a) + visible_volume_mm3(b),
                               delta=max(.03, initial_volume * .00005))
        self.assertAlmostEqual(initial_volume, result["sum_volume_mm3"],
                               delta=max(.03, initial_volume * .00005))
        self.assertGreater(result["interface"].area_mm2, 0)
        for mesh in (a, b):
            self.assert_printable(mesh)
            material_faces = 0
            for polygon in mesh.polygons:
                points = [mesh.vertices[i].co for i in polygon.vertices]
                if all(abs(point.z - section_z) < 1e-7 for point in points):
                    continue
                is_side = any(point.z != points[0].z for point in points)
                self.assertEqual(polygon.material_index, int(is_side))
                material_faces += is_side
                for index, point in zip(polygon.loop_indices, points):
                    uv = mesh.uv_layers["Mapped"].uv[index].vector
                    self.assertAlmostEqual(uv.x, point.x * 10 + polygon.material_index, places=5)
                    self.assertAlmostEqual(uv.y, point.y * 10, places=5)
            self.assertGreater(material_faces, 0)

    def test_near_vertical_ellipsoid_retains_valid_parts_after_finishing(self):
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=20, radius=.024)
        obj = bpy.context.object
        self.addCleanup(bpy.data.meshes.remove, obj.data, do_unlink=True)
        self.addCleanup(bpy.data.objects.remove, obj, do_unlink=True)
        source = obj.data
        source.transform(Matrix.Diagonal((1.4, .66, 1.2, 1.0)))
        normal = Vector((1, .1, .05)).normalized()
        origin = normal * .0016
        a, b, _ = self.cut(source, origin, normal, gap=.12)
        finish_cut_pair(a, b, source, Matrix.Identity(4), 1000)
        for mesh in (a, b):
            self.assert_printable(mesh)
        hi_a = max((v.co - origin).dot(normal) for v in a.vertices)
        lo_b = min((v.co - origin).dot(normal) for v in b.vertices)
        self.assertAlmostEqual((lo_b - hi_a) * 1000, .12, delta=.0002)

    def test_quad_finishing_keeps_triangles_when_boundary_ordering_fails(self):
        mesh = self.mesh("Triangulated cube")
        bm = bmesh.new()
        try:
            bmesh.ops.create_cube(bm, size=.02)
            marker = bm.faces.layers.int.new("splitter_contact_surface")
            top = next(face for face in bm.faces if all(v.co.z > 0 for v in face.verts))
            for triangle in bmesh.ops.triangulate(bm, faces=[top])["faces"]:
                triangle[marker] = 1
            bm.to_mesh(mesh)
        finally:
            bm.free()
        original = [tuple(face.vertices) for face in mesh.polygons]
        with patch.object(geometry_material, "_order_boundary_loops", return_value=None):
            stats = finish_cut_mesh(mesh, None, 1000)
        self.assertTrue(stats["fallback"])
        self.assertEqual(stats["quads_created"], 0)
        self.assertEqual(original, [tuple(face.vertices) for face in mesh.polygons])
        self.assert_printable(mesh)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
