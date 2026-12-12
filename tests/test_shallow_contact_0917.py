"""Clearance on a shallow tapered feature in Detach and Whole Region."""
import math
from pathlib import Path
import sys
import unittest

import bmesh
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import src
from src.diagnostic import validate_bmesh_mesh_geometry
from src.geometry_region import mesh_signature
from src.localized_errors import LocalizedGeometryError


def shallow_relief(route, gap):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1
    settings = scene.chest_splitter
    settings.view_mode = "ASSEMBLED"
    settings.part_clearance_mm = gap
    settings.part_clearance_bottom_enable = False
    settings.part_clearance_apply_to = "PART"
    settings.connector_enabled = False

    count = 24
    points = []
    for z, rx, ry, rotation in ((-.022, .029, .023, 0), (0, .029, .023, 0),
                                (.00025, .024, .01824, .12)):
        for i in range(count):
            angle = math.tau * i / count + rotation
            points.append((rx * math.cos(angle), ry * math.sin(angle), z))
    faces = [tuple(reversed(range(count)))]
    for layer in (0, count):
        for i in range(count):
            a, b = layer + i, layer + (i + 1) % count
            faces.append((a, b, b + count, a + count))
    faces.append(tuple(range(2 * count, 3 * count)))
    mesh = bpy.data.meshes.new("Shallow relief")
    mesh.from_pydata(points, [], faces)
    mesh.update()
    for name in ("Body", "Relief"):
        mesh.materials.append(bpy.data.materials.new(name))
    selected = [face.index for face in mesh.polygons if face.index >= count + 1]
    for i in selected:
        mesh.polygons[i].material_index = 1

    obj = bpy.data.objects.new("Shallow relief", mesh)
    scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    settings.target_object = obj
    if route == "DETACH":
        settings.split_mode = "LOOP"
        scene.tool_settings.mesh_select_mode = (False, False, True)
        bpy.ops.object.mode_set(mode="EDIT")
        bm = bmesh.from_edit_mesh(mesh)
        for face in bm.faces:
            face.select_set(face.material_index == 1)
        bm.select_flush_mode()
        bm.faces.active = next(face for face in bm.faces if face.material_index == 1)
        bmesh.update_edit_mesh(mesh)
        if bpy.ops.chest.splitter_capture_face_boundary() != {"FINISHED"}:
            raise AssertionError(settings.get_localized_status())
        bpy.ops.object.mode_set(mode="OBJECT")
        settings.loop_behavior = "DETACH"
    else:
        settings.split_mode = "MATERIAL"
        settings.material_split_index = 1
        settings.material_region_index = 0
        settings.material_extraction_mode = "WHOLE"
        settings.region_target = obj
        settings.region_face_indices = ",".join(map(str, selected))
        settings.region_mesh_signature = mesh_signature(mesh)
    return obj


def previews():
    return {obj["chest_role"]: obj for obj in bpy.context.scene.objects
            if obj.get("chest_role") in {"PREVIEW_A", "PREVIEW_B"}}


class ShallowContact0917Tests(unittest.TestCase):
    def test_gap_leaves_closed_parts(self):
        for route in ("DETACH", "WHOLE"):
            with self.subTest(route=route):
                source = shallow_relief(route, .10)
                signature = mesh_signature(source.data)
                self.assertEqual(bpy.ops.chest.splitter_generate_preview(), {"FINISHED"})
                self.assertEqual(mesh_signature(source.data), signature)
                parts = previews()
                self.assertEqual(set(parts), {"PREVIEW_A", "PREVIEW_B"})
                for obj in parts.values():
                    bm = bmesh.new()
                    try:
                        bm.from_mesh(obj.data)
                        report = validate_bmesh_mesh_geometry(bm, 1000)
                        self.assertTrue(report["is_valid"], report)
                        self.assertTrue(report["is_manifold"], report)
                        self.assertGreater(report["volume_mm3"], 0)
                    finally:
                        bm.free()
                a, b = (parts[key] for key in ("PREVIEW_A", "PREVIEW_B"))
                lower_a = min((a.matrix_world @ vertex.co).z for vertex in a.data.vertices)
                upper_b = max((b.matrix_world @ vertex.co).z for vertex in b.data.vertices)
                self.assertAlmostEqual((lower_a - upper_b) * 1000, .10, delta=.0002)

    def test_gap_consuming_relief_is_rejected(self):
        for route in ("DETACH", "WHOLE"):
            with self.subTest(route=route):
                source = shallow_relief(route, .25)
                signature = mesh_signature(source.data)
                with self.assertRaises(RuntimeError) as error:
                    bpy.ops.chest.splitter_generate_preview()
                self.assertIn(str(LocalizedGeometryError("geometry.clearance_excessive")),
                              str(error.exception))
                self.assertEqual(previews(), {})
                self.assertEqual(mesh_signature(source.data), signature)


if __name__ == "__main__":
    src.register()
    unittest.main(argv=[sys.argv[0]])
