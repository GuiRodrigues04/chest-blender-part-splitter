"""Targeted controls for observed failures and measurement of assembled interference."""
import itertools
import json
import math
from unittest.mock import patch

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bateria as qa
import bmesh
import bpy
from mathutils import Vector
from chest_part_splitter.src import geometry_material


def primitive_capsules():
    for diameter, ratio, unit in itertools.product((2,8,24),(1,1.015,1.49,2),(.001,.01,1)):
        dims = Vector((diameter,diameter,diameter*ratio))/(1000*unit)
        row = dict(id=f"primitive-capsule-{diameter}-{ratio}-{unit}",group="primitive_capsule")
        mesh = qa.geometry_solid.create_primitive_cutter_mesh("Capsule","CAPSULE",dims)
        try:
            factor = 1000*unit
            r = diameter/2
            expected = max(diameter*ratio,3*r)
            eq = [v.co.z*factor for v in mesh.vertices if
                  abs(math.hypot(v.co.x,v.co.y)*factor-r)<.0001]
            row.update(expected_length_mm=expected,
                       measured_length_mm=(max(v.co.z for v in mesh.vertices)-min(v.co.z for v in mesh.vertices))*factor,
                       cylinder_length_mm=max(eq)-min(eq))
            qa.close(row["measured_length_mm"],expected,.0001,"comprimento total")
            qa.close(row["cylinder_length_mm"],expected-diameter,.0001,"corpo cilíndrico")
        except Exception as exc:
            row.update(outcome="failed",detail=str(exc))
        else:
            row["outcome"] = "passed"
        finally:
            bpy.data.meshes.remove(mesh)
        yield row


def controls():
    cases = {item["id"]:item for item in itertools.chain(qa.plane_cases(),qa.contour_cases(),qa.real_cases())}
    for name in ("plane-lobe-0-0","plane-faceted-0-0","plane-twisted-0-0",
                 "contour-flat-EXTRUDE-0","contour-flat-MATERIAL_DEPTH-0",
                 "contour-flat-WHOLE-0","contour-low_relief-AUTO-0",
                 "real-Placa_Chest_Inteira-0-0.37-0","plane-ellipsoid-2-0.12"):
        case = cases[name]
        if case.get("real") and not qa.extras:
            continue
        for mode in ("baseline","triangulated_source","skip_invalid_quad_boundary"):
            if mode=="skip_invalid_quad_boundary" and not case.get("real"):
                continue
            row = dict(case,id=f"{mode}-{name}",group="control",control=mode)
            old_target = qa.target
            def triangulate(obj, settings):
                bm = bmesh.new()
                bm.from_mesh(obj.data)
                bmesh.ops.triangulate(bm,faces=bm.faces[:])
                bm.to_mesh(obj.data)
                bm.free()
                old_target(obj,settings)

            order = geometry_material._order_boundary_loops
            def boundaries(edges):
                output = order(edges)
                if output is None:
                    row["boundaries_without_closed_cycles"] = row.get("boundaries_without_closed_cycles",0)+1
                    return []
                return output

            def save_input(obj, settings, *args, **kwargs):
                if mode=="baseline" and qa.GROUP=="controle" and name in (
                    "real-Placa_Chest_Inteira-0-0.37-0","plane-ellipsoid-2-0.12",
                    "contour-flat-EXTRUDE-0"
                ):
                    bpy.ops.wm.save_as_mainfile(filepath=str(qa.OUTPUT/f"{name}-entrada.blend"))
                return original_preview(obj,settings,*args,**kwargs)

            original_preview = qa.preview
            try:
                with patch.object(qa,"target",triangulate if mode=="triangulated_source" else old_target), \
                     patch.object(geometry_material,"_order_boundary_loops",
                                  boundaries if mode=="skip_invalid_quad_boundary" else order), \
                     patch.object(qa,"preview",save_input):
                    qa.execute(case,row)
            except Exception as exc:
                row.update(outcome="failed",detail=str(exc))
            yield row


def overlap_mm3(a, b, factor):
    probe = a.copy()
    probe.data = a.data.copy()
    bpy.context.scene.collection.objects.link(probe)
    mod = probe.modifiers.new("Assembly intersection","BOOLEAN")
    mod.operation = "INTERSECT"
    mod.solver = "EXACT"
    mod.object = b
    bpy.context.view_layer.update()
    evaluated = probe.evaluated_get(bpy.context.evaluated_depsgraph_get())
    bm = bmesh.new()
    try:
        bm.from_mesh(evaluated.data)
        bm.transform(probe.matrix_world)
        return abs(bm.calc_volume(signed=True))*factor**3
    finally:
        bm.free()
        mesh = probe.data
        bpy.data.objects.remove(probe,do_unlink=True)
        bpy.data.meshes.remove(mesh)


def assembled():
    for name, kind, male, (side,end), gap in itertools.product(
        ("box","ellipsoid","lobe"),("CYLINDER","CAPSULE"),"AB",((0,0),(.05,.1),(.2,.4)),(0,.18)
    ):
        cfg = qa.spec(kind,male,side,end)
        case = dict(id=f"assembly-{name}-{kind}-{male}-{side}-{gap}",model=name,group="assembly",
                    axis=(.21,.14,1),offset_mm=1.2,gap_mm=gap,cfg=cfg)
        row = dict(case)
        try:
            qa.execute(case,row)
            parts = {o["chest_role"][-1]:o for o in bpy.context.scene.objects
                     if o.get("chest_role") in {"PREVIEW_A","PREVIEW_B"}}
            a,b = parts["A"],parts["B"]
            intersections = []
            normal = Vector(case["axis"]).normalized()
            pin = Vector(row["measured_pins"][0]["center_mm"])/1000
            # Infer the orientation from the final pin by testing both axial
            # rays around the recorded center; compare the shallower end.
            _, tree = qa.mesh_metrics(parts[male],1000)
            distances = [tree.ray_cast(pin+direction*.006,-direction,.012)[3]
                         for direction in (normal,-normal)]
            toward = normal if distances[0] is not None and (
                distances[1] is None or distances[0]<distances[1]) else -normal
            moving = parts[male]
            at_rest = moving.location.copy()
            for withdrawn in (0,.25,1.75,3.4,4.0):
                moving.location = at_rest - toward*withdrawn/1000
                bpy.context.view_layer.update()
                intersections.append(dict(withdrawn_mm=withdrawn,overlap_mm3=overlap_mm3(a,b,1000)))
            moving.location = at_rest
            row["intersections"] = intersections
            maximum = max(value["overlap_mm3"] for value in intersections)
            qa.require(maximum <= .005,f"interferência volumétrica: {maximum:.6g} mm³")
        except Exception as exc:
            row.update(outcome="failed",detail=str(exc))
        yield row


groups = {"primitiva":primitive_capsules,"controle":controls,"montagem":assembled}
with (qa.OUTPUT/f"{qa.GROUP}.jsonl").open("w",encoding="utf-8") as log:
    for row in groups[qa.GROUP]():
        log.write(json.dumps(row,ensure_ascii=False)+"\n")
        log.flush()
        print("CHECK",row["id"],row["outcome"],flush=True)
