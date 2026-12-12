"""End-to-end geometry checks for an extracted Splitter release ZIP.
Run with Blender --background --factory-startup --threads 2 --python-exit-code 1
--python bateria.py -- PACKAGE_DIR RESULTS_DIR GROUP [LOCAL_MODELS_DIR].
"""
import hashlib
import itertools
import json
import math
import sys
import time
import traceback
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector
from mathutils.bvhtree import BVHTree

PACKAGE_DIR, OUTPUT, GROUP, *extras = sys.argv[sys.argv.index("--") + 1:]
PACKAGE_DIR, OUTPUT = Path(PACKAGE_DIR), Path(OUTPUT)
OUTPUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(PACKAGE_DIR.parent))
import chest_part_splitter as addon
from chest_part_splitter.src import geometry_solid, operators
from chest_part_splitter.src.connector_surface import clear_prepared_split_cache
from chest_part_splitter.src.geometry_region import mesh_signature

addon.register()
Z = Vector((0, 0, 1))
TOL = .006


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def close(actual, expected, tolerance, label):
    require(abs(actual - expected) <= tolerance,
            f"{label}: {actual:.6f} mm; esperado {expected:.6f} ± {tolerance} mm")


def reset(unit=1.0):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    clear_prepared_split_cache()
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = unit
    settings = scene.chest_splitter
    settings.view_mode = "ASSEMBLED"
    settings.part_clearance_bottom_enable = False
    settings.part_clearance_apply_to = "PART"
    settings.connector_enabled = False
    return settings, 1000.0 * unit


def mesh_object(name, points, faces, factor):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(v / factor for v in p) for p in points], [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def rings(name, factor, count, levels, profile, triangulate=False):
    points = []
    for z, sx, sy, turn, wave in levels:
        for index in range(count):
            angle = math.tau * index / count
            r = profile(angle)
            points.append((sx*r*math.cos(angle+turn), sy*r*math.sin(angle+turn),
                           z + wave*math.sin(2*angle)))
    faces = [tuple(reversed(range(count)))]
    for ring in range(len(levels)-1):
        for i in range(count):
            a = ring*count+i
            b = ring*count+(i+1)%count
            faces.append((a,b,b+count,a+count))
    faces.append(tuple(range(len(points)-count, len(points))))
    obj = mesh_object(name, points, faces, factor)
    if triangulate:
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
        bm.to_mesh(obj.data)
        bm.free()
    return obj


def primitive(name, factor):
    smooth = lambda angle: 1
    star = lambda angle: 1 + .16*math.cos(5*angle)
    if name in ("sphere", "ellipsoid"):
        bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=20, radius=24/factor)
        obj = bpy.context.object
        if name == "ellipsoid":
            obj.data.transform(Matrix.Diagonal((1.4,.66,1.2,1)))
        return obj
    if name == "torus":
        bpy.ops.mesh.primitive_torus_add(major_segments=48, minor_segments=20,
                                         major_radius=25/factor, minor_radius=8/factor)
        return bpy.context.object
    if name == "U_profile":
        outline = [(-30,-22),(30,-22),(30,22),(16,22),(16,-7),
                   (-16,-7),(-16,22),(-30,22)]
        n = len(outline)
        faces = [tuple(reversed(range(n))), tuple(range(n,2*n))]
        faces += [(i,(i+1)%n,(i+1)%n+n,i+n) for i in range(n)]
        return mesh_object(name, [(x,y,z) for z in (-16,17) for x,y in outline], faces, factor)
    if name in EXTRA_SHAPES:
        count, harmonics, amplitude, twist, wave = EXTRA_SHAPES[name]
        radius = lambda a: 1 + amplitude*math.cos(harmonics*a)
        levels = [(-27,27,21,-twist,0),(-8,24,18,0,wave),
                  (10,30,22,twist,-wave),(25,25,19,twist*1.25,0)]
        return rings(name, factor, count, levels, radius)
    shapes = {
        "box": (4,[(-17,37,37,math.pi/4,0),(18,37,37,math.pi/4,0)],smooth),
        "cone": (31,[(-19,31,25,0,0),(18,15,11,0,0)],smooth),
        "hourglass": (28,[(-22,31,24,0,0),(-3,15,12,0,0),(21,29,23,0,0)],smooth),
        "lobe": (35,[(-19,32,25,0,0),(19,29,22,.2,0)],star),
        "twisted": (20,[(-20,30,20,0,0),(-4,30,20,.3,0),(19,28,21,.7,0)],star),
        "stepped": (24,[(-20,32,22,0,0),(-5,32,22,0,0),(-5,24,17,0,0),(18,24,17,0,0)],smooth),
        "faceted": (7,[(-24,30,23,0,0),(19,26,18,.34,0)],smooth),
        "waisted": (19,[(-20,29,21,0,0),(9,31,22,0,0),(22,13,10,0,0)],smooth),
        "triangulated": (33,[(-17,29,22,0,0),(17,29,22,0,0)],star),
    }
    return rings(name, factor, *shapes[name], triangulate=name == "triangulated")


def target(obj, settings):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.context.view_layer.update()
    settings.target_object = obj


def mesh_metrics(obj, factor, *, audit_faces=False):
    bm = bmesh.new()
    try:
        bm.from_mesh(obj.data)
        bm.transform(obj.matrix_world)
        bm.normal_update()
        # Integrate the visible source tessellation independently of the add-on.
        mesh = obj.data
        mesh.calc_loop_triangles()
        anchor = mesh.vertices[0].co if mesh.vertices else Vector()
        transform = obj.matrix_world.to_3x3()
        xyz = [transform @ (vert.co - anchor) * factor for vert in mesh.vertices]
        visible = math.fsum(xyz[a].dot(xyz[b].cross(xyz[c])) / 6
                            for a,b,c in (tri.vertices for tri in mesh.loop_triangles))
        row = dict(vertices=len(bm.verts), faces=len(bm.faces),
                   nonmanifold=sum(not edge.is_manifold for edge in bm.edges),
                   noncontiguous=sum(edge.is_manifold and not edge.is_contiguous for edge in bm.edges),
                   loose_vertices=sum(not vertex.link_edges for vertex in bm.verts),
                   volume_mm3=visible, legacy_bmesh_mm3=bm.calc_volume(signed=True)*factor**3)
        if audit_faces:
            row["degenerate_faces"] = sum(face.calc_area()*factor**2 < 1e-10 for face in bm.faces)
        return row, BVHTree.FromBMesh(bm)
    finally:
        bm.free()


def good_mesh(row):
    return (row["faces"] > 0 and row["volume_mm3"] > 0 and
            all(row.get(key, 0) == 0 for key in
                ("nonmanifold", "noncontiguous", "loose_vertices", "degenerate_faces")))


def narrow_metrics(parts, trees, spec, kind, cfg, result):
    positions = spec["positions"]
    require(len(positions) == cfg["count"], f"{len(positions)} pinos em vez de {cfg['count']}")
    male, female = cfg["male"], "B" if cfg["male"] == "A" else "A"
    require(spec["obj_male"].data == parts[male].data or
            spec["obj_male"].get("chest_role") == f"PREVIEW_{male}", "lado macho incorreto")
    normal = spec["plane_normal"].normalized()
    scale = spec["unit_scale"]
    length = cfg["length"]
    radius = cfg["diameter"] / 2
    side, end = cfg["side"], cfg["end"]
    chamfer = min(cfg["chamfer"], length*.4, radius*.7)
    half = (cfg["capsule"] - 2*radius)/2 if kind == "CAPSULE" else 0
    if kind == "CAPSULE":
        close(spec["capsule_length_mm"], cfg["capsule"], .001, "comprimento lateral configurado")
    measurements = result.setdefault("measured_pins", [])
    for i, pos in enumerate(positions):
        if spec["pin_rotations"]:
            rot = spec["pin_rotations"][i].to_matrix()
            u, v = rot.col[0], rot.col[1]
        else:
            v = spec["major_axis"]
            v = (v - normal*v.dot(normal)).normalized()
            u = v.cross(normal).normalized()
        def cast(which, origin, direction, distance_mm, label):
            hit = trees[which].ray_cast(origin, direction, distance_mm/scale)
            require(hit[0] is not None, f"pino {i+1}: raio sem superfície em {label}")
            return hit[3]*scale, hit[1]

        male_tip, nm = cast(male, pos+normal*(length+1)/scale, -normal, length+1, "ponta")
        cavity_floor, nf = cast(female, pos+normal*(length*.55)/scale, normal, length+end+1, "fundo")
        protrusion = length+1-male_tip
        depth = length*.55+cavity_floor
        pin = dict(index=i+1, center_mm=[round(c*scale,5) for c in pos],
                   projection_mm=protrusion, cavity_depth_mm=depth, axial_clearance_mm=depth-protrusion,
                   side_clearance_mm=[], shaft_deltas_mm=[], cavity_deltas_mm=[], chamfer_deltas_mm=[])
        measurements.append(pin)
        require(nm.dot(normal) > .98 and nf.dot(normal) < -.98, "normais da ponta ou do fundo invertidas")
        # Rim clearance is measured along rays normal to the straight sides and
        # radial to each semicircular end. The faceted walls can reduce the
        # nominal radius by the sagitta of a 32-sided polygon.
        directions = []
        for j in range(16):
            angle = math.tau*j/16
            ax, ay = math.cos(angle), math.sin(angle)
            offset = math.copysign(half, ay) if abs(ay) > 1e-8 else 0
            directions.append((offset, u*ax+v*ay))
        if half:
            directions += [(offset, u*sign) for offset in (-half*.8, half*.8) for sign in (-1,1)]
        for fraction in (.35,.6):
            for offset, direction in directions:
                point = pos + (normal*(length*fraction) + v*offset)/scale
                shaft, sm = cast(male,point,direction,3*radius+side,"parede do pino")
                cavity, sf = cast(female,point,direction,3*radius+side,"parede da cavidade")
                require(sm.dot(direction) > .9 and sf.dot(direction) < -.9, "normais laterais invertidas")
                pin["side_clearance_mm"].append(cavity-shaft)
                pin["shaft_deltas_mm"].append(shaft-radius)
                pin["cavity_deltas_mm"].append(cavity-(radius+side))
        if chamfer:
            at_bevel = pos + normal*(length-chamfer/2)/scale
            shaft, _ = cast(male,at_bevel,u,3*radius,"chanfro")
            pin["chamfer_deltas_mm"].append(shaft-(radius-chamfer/2))
        close(protrusion,length,TOL,"projeção do pino")
        close(depth,length+end,TOL,"fundo da cavidade")
        close(depth-protrusion,end,TOL,"folga axial")
        for key, tolerance, value in (
            ("side_clearance_mm", TOL, side), ("shaft_deltas_mm", radius*.005+TOL, 0),
            ("cavity_deltas_mm", (radius+side)*.005+TOL, 0), ("chamfer_deltas_mm", TOL, 0)
        ):
            for sample in pin[key]:
                close(sample,value,tolerance,key)


def preview(obj, settings, factor, result, cfg=None, reject=None, save=False, allow_weld=False):
    original = mesh_signature(obj.data)
    initial, _ = mesh_metrics(obj,factor)
    result["source"] = initial
    if not good_mesh(initial) and reject is None:
        result["outcome"] = "invalid_input"
        result["detail"] = "malha de origem aberta, incoerente ou com volume inválido"
        return
    apply = operators.apply_connectors_boolean
    delivered = []
    def record(**kwargs):
        delivered.append(kwargs)
        return apply(**kwargs)

    with patch.object(operators,"apply_connectors_boolean",side_effect=record):
        try:
            event = bpy.ops.chest.splitter_generate_preview()
        except RuntimeError as exc:
            event = {"ERROR"}
            result["operator_error"] = str(exc)
    result["message"] = settings.get_localized_status()
    result["session_status"] = settings.session_status
    result["detected_loop_mode"] = settings.loop_detected_mode
    parts = {o["chest_role"][-1]:o for o in bpy.context.scene.objects
             if o.get("chest_role") in {"PREVIEW_A","PREVIEW_B"}}
    if reject:
        require(event != {"FINISHED"}, "configuração inválida gerou prévia")
        require(reject.lower() in (result["message"] + result.get("operator_error","")).lower(),
                f"recusa sem diagnóstico esperado: {reject}")
        require(not parts and mesh_signature(obj.data) == original, "recusa gerou peças ou alterou origem")
        result["outcome"] = "expected_rejection"
        return
    require(event == {"FINISHED"} and settings.session_status == "PREVIEW_VALID", result["message"])
    require(allow_weld or mesh_signature(obj.data) == original, "a geometria original foi alterada")
    require(set(parts) == {"A","B"}, "par de peças ausente")
    rows, trees = {}, {}
    for name, part in parts.items():
        rows[name], trees[name] = mesh_metrics(part,factor,audit_faces=True)
    result["parts"] = rows
    result["displayed_gap_percent"] = settings.volume_diff_pct
    result["legacy_difference_mm3"] = initial["legacy_bmesh_mm3"] - sum(
        row["legacy_bmesh_mm3"] for row in rows.values())
    errors = [f"peça {name} inadequada: {row}" for name,row in rows.items() if not good_mesh(row)]
    total = sum(row["volume_mm3"] for row in rows.values())
    loss = initial["volume_mm3"] - total
    result["volume_difference_mm3"] = loss
    result["volume_difference_percent"] = 100*loss/initial["volume_mm3"]
    # The connector may add material into the gap between the two bodies.
    if not cfg and loss < -max(.03,initial["volume_mm3"]*.00005):
        errors.append(f"volume das peças excede o original em {-loss:.6g} mm³")
    if not cfg and result["gap_mm"] == 0 and abs(loss) > max(.03,initial["volume_mm3"]*.00005):
        errors.append(f"corte sem folga perdeu {loss:.6g} mm³")
    if cfg:
        require(len(delivered) == 1, "prévia gerada sem operação de encaixe")
        narrow_metrics(parts,trees,delivered[0],cfg["kind"],cfg,result)
    elif result.get("measure_planar_gap"):
        origin = Vector(settings.plane_origin)
        normal = Vector(settings.plane_normal).normalized()
        start = origin + normal*10/factor
        hits = [tree.ray_cast(start,-normal,20/factor)[0] for tree in trees.values()]
        # One mesh is hit on its exterior if the origin is outside it. At
        # 10 mm on the analytical fixtures both rays start inside the upper half.
        require(all(p is not None for p in hits), "interface planar não localizada")
        measured = abs((hits[0]-hits[1]).dot(normal))*factor
        result["interface_gap_measured_mm"] = measured
        close(measured,result["gap_mm"],TOL,"folga plana entre peças")
    if result.get("check_bore"):
        for tree in trees.values():
            require(tree.ray_cast(Vector((0,0,100/factor)),-Z)[0] is None,
                    "o corte preencheu o vazio do modelo")
    require(not errors, "; ".join(errors))
    if save:
        require(bpy.ops.chest.splitter_commit_parts() == {"FINISHED"}, "falha na confirmação")
        bpy.ops.wm.save_as_mainfile(filepath=str(OUTPUT/f"{result['id']}.blend"))
        result["fixture"] = f"{result['id']}.blend"
    result["outcome"] = "passed"


def configure(settings, cfg):
    settings.connector_distribution = cfg.get("distribution","CENTER")
    settings.connector_type = cfg["kind"]
    settings.connector_male_part = cfg["male"]
    settings.connector_diameter_mm = cfg["diameter"]
    settings.connector_capsule_length_mm = cfg["capsule"]
    settings.connector_length_mm = cfg["length"]
    settings.connector_chamfer_mm = cfg["chamfer"]
    settings.clearance_preset = "CUSTOM"
    settings.clearance_per_side_mm = cfg["side"]
    settings.end_clearance_mm = cfg["end"]
    settings.adjust_to_valid_area = cfg.get("adjust",False)
    settings.connector_enabled = True


def spec(kind, male, side, end, **kwargs):
    return dict(dict(kind=kind,male=male,side=side,end=end,count=1,
                     diameter=4.,length=3.5,capsule=7.,chamfer=.35), **kwargs)


def plane_cases():
    shapes = ("box","sphere","ellipsoid","cone","hourglass","lobe","twisted",
              "stepped","faceted","waisted","triangulated","torus","U_profile")
    cut_axes = ((0,0,1),(.24,-.18,1),(1,.1,.05))
    for name, axis_idx, gap in itertools.product(shapes, range(3), (0,.12,.3)):
        yield dict(id=f"plane-{name}-{axis_idx}-{gap}",model=name, gap_mm=gap,
                   axis=cut_axes[axis_idx], offset_mm=1.6,
                   check_bore=name=="torus", measure_planar_gap=name=="box")
    for name, (kind,male), (side,end) in itertools.product(
        shapes[:11], itertools.product(("CYLINDER","CAPSULE"),"AB"),
        ((0,0),(.05,.25),(.15,0),(.3,.55))
    ):
        i = shapes.index(name)
        yield dict(id=f"fit-{name}-{kind}-{male}-{side}-{end}",model=name,
                   axis=cut_axes[i%3], offset_mm=1.2, gap_mm=.16 if end else 0,
                   unit=.001 if i%4==1 else .01 if i%4==2 else 1,
                   transformed=i%3==1, cfg=spec(kind,male,side,end),
                   save=name=="box" and kind=="CAPSULE" and male=="A" and side==.3)
    for name, distribution, kind, male in itertools.product(
        ("box","ellipsoid","lobe"),("LINEAR_2","LINEAR_3","GRID_4"),("CYLINDER","CAPSULE"),"AB"
    ):
        yield dict(id=f"multi-{name}-{distribution}-{kind}-{male}",model=name,
                   axis=(.16,.1,1), offset_mm=1.6, gap_mm=.1,
                   cfg=spec(kind,male,.18,.4,count=int(distribution[-1]),
                            distribution=distribution,diameter=3.,capsule=5.))
    for name in ("box","ellipsoid","lobe","torus"):
        for kind, male, yaw in itertools.product(("CYLINDER","CAPSULE"),"AB",(0,31,77)):
            yield dict(id=f"manual-{name}-{kind}-{male}-{yaw}",model=name,
                       axis=(0,0,1), offset_mm=1.6, gap_mm=.1, yaw=yaw,
                       cfg=spec(kind,male,.12,.3,distribution="MANUAL",
                                diameter=3.,capsule=5.,length=2.5))
    yield dict(id="reject-thin-receiver", model="box", axis=(0,0,1),
               offset_mm=0,gap_mm=0,cfg=spec("CYLINDER","B",.15,.25,length=48.),
               reject="wall")


def contour_cases():
    for shape, route, gap in itertools.product(
        ("flat","low_relief","oblique","wave","tapered","lobed"),
        ("AUTO","DETACH","EXTRUDE","MATERIAL_BASE","MATERIAL_DEPTH","WHOLE"),
        (0,.1,.25)
    ):
        if shape in {"wave","oblique"} and route=="WHOLE":
            continue
        yield dict(id=f"contour-{shape}-{route}-{gap}",model=shape,route=route,gap_mm=gap)
    for route, kind, male, (side,end) in itertools.product(
        ("AUTO","EXTRUDE","MATERIAL_BASE","MATERIAL_DEPTH","WHOLE"),
        ("CYLINDER","CAPSULE"),"AB",((0,0),(.12,.3),(.28,.48))
    ):
        yield dict(id=f"fit-{route}-{kind}-{male}-{side}", model="flat" if route!="SOLID_BOX" else "box",
                   route=route,gap_mm=0,cfg=spec(kind,male,side,end,length=2.5))
    for kind in ("CYLINDER","CAPSULE"):
        yield dict(id=f"solid-reject-{kind}",model="box",route="SOLID_BOX",
                   gap_mm=0.,cfg=spec(kind,"A",.12,.3),reject="only splits")
    for shape,route in itertools.product(("torus","cone","sphere"),("SOLID_BOX","SOLID_CAPSULE")):
        for gap in (0,.15,.3):
            yield dict(id=f"solid-{shape}-{route}-{gap}",model=shape,route=route,gap_mm=gap)


def set_contour(settings, obj, route, count):
    if route in {"AUTO","DETACH","EXTRUDE"}:
        settings.split_mode = "LOOP"
        bpy.context.tool_settings.mesh_select_mode = (False,False,True)
        bpy.ops.object.mode_set(mode="EDIT")
        bm = bmesh.from_edit_mesh(obj.data)
        for face in bm.faces:
            face.select_set(face.material_index==1)
        bm.select_flush_mode()
        bm.faces.active = next(f for f in bm.faces if f.material_index==1)
        bmesh.update_edit_mesh(obj.data)
        require(bpy.ops.chest.splitter_capture_face_boundary() == {"FINISHED"},
                settings.get_localized_status())
        bpy.ops.object.mode_set(mode="OBJECT")
        require(settings.loop_vertex_count == count, "contorno capturado tem contagem incorreta")
        settings.loop_behavior = route
        settings.loop_extrude_depth_mm = 5
    else:
        settings.split_mode = "MATERIAL"
        settings.material_split_index = 1
        settings.material_region_index = 0
        settings.material_extraction_mode = {"MATERIAL_BASE":"BASE","MATERIAL_DEPTH":"EXTRUDE","WHOLE":"WHOLE"}[route]
        settings.material_extrude_depth_mm = 5
        if route=="WHOLE":
            settings.region_target = obj
            settings.region_face_indices = ",".join(str(f.index) for f in obj.data.polygons if f.material_index==1)
            settings.region_mesh_signature = mesh_signature(obj.data)


def contour_shape(name, factor):
    count = 31 if name=="lobed" else 24
    height = 9 if name!="low_relief" else .25
    z0 = 2 if name in {"wave","oblique"} else 0
    wave = 2.7 if name=="wave" else 0
    fx = 24 if name!="tapered" else 13
    profile = (lambda angle: 1+.16*math.cos(5*angle)) if name=="lobed" else (lambda angle:1)
    obj = rings(name,factor,count,[(-22,29,23,0,0),(z0,29,23,0,wave),
                                   (z0+height,fx,fx*.76,.12,0)],profile)
    if name=="oblique":
        for vertex in obj.data.vertices:
            vertex.co.z += vertex.co.x*.24 - vertex.co.y*.14
    for key in ("Corpo","Detalhe"):
        obj.data.materials.append(bpy.data.materials.new(key))
    for face in obj.data.polygons:
        face.material_index = int(face.index >= count+1)
    return obj,count


STLS = ("Placa_Cavalete_Chest_Inteira.stl","Placa_QR_Inclinada_Chest_V2_Inteira.stl",
        "Placa_Chest_Inteira.stl","Placa_Numero_Chest_Inteira.stl",
        "Placa_Arco_Chest_Inteira.stl","Placa_Osso_Chest_V2_Inteira.stl",
        "Sapo STL.stl","Gato Cinza Retopology.stl","Pose04_leve_fiel.stl")
OBJS = ("spot_triangulated.obj","spot_quadrangulated.obj")


def real_cases():
    for name, fraction, axis in itertools.product(STLS+OBJS,(.37,.62),(0,2)):
        for gap in (0,.15):
            yield dict(id=f"real-{Path(name).stem}-{axis}-{fraction}-{gap}", model=name,
                       real=True, axis_index=axis, fraction=fraction,gap_mm=gap)
    for name, kind, male in itertools.product(STLS[:8]+OBJS[:1],("CYLINDER","CAPSULE"),"AB"):
        yield dict(id=f"real-fit-{Path(name).stem}-{kind}-{male}", model=name, real=True,
                   axis_index=0,fraction=.58,gap_mm=0,
                   cfg=spec(kind,male,.12,.25,diameter=2.,length=2.,capsule=3.4,adjust=True))


def import_model(name, factor, model_dir, row):
    paths = sorted(model_dir.rglob(name))
    require(bool(paths), f"arquivo ausente: {name}")
    path = paths[0]
    row["file"] = str(path.relative_to(model_dir))
    row["file_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    if path.suffix == ".obj":
        bpy.ops.wm.obj_import(filepath=str(path))
    else:
        bpy.ops.wm.stl_import(filepath=str(path))
    obj = max((o for o in bpy.context.selected_objects if o.type=="MESH"), key=lambda o:len(o.data.polygons))
    obj.data.transform(obj.matrix_world)
    obj.matrix_world = Matrix.Identity(4)
    coords = [vertex.co for vertex in obj.data.vertices]
    lo = Vector(tuple(min(p[i] for p in coords) for i in range(3)))
    hi = Vector(tuple(max(p[i] for p in coords) for i in range(3)))
    scale = 100/(factor*max(hi-lo))
    obj.data.transform(Matrix.Scale(scale,4) @ Matrix.Translation(-(lo+hi)/2))
    obj.data.update()
    return obj, (hi-lo)*scale


def setup_solid(settings, obj, route, factor, use_fit):
    settings.split_mode = "SOLID"
    if route == "SOLID_BOX":
        size, location = (90, (0,0,45)) if use_fit else (37,(10,1,16))
        bpy.ops.mesh.primitive_cube_add(size=size/factor,location=Vector(location)/factor)
        cutter = bpy.context.object
    else:
        bm = bmesh.new()
        geometry_solid.create_bmesh_capsule(bm,9/factor,36/factor)
        data = bpy.data.meshes.new("Capsule cutter")
        bm.to_mesh(data)
        bm.free()
        cutter = bpy.data.objects.new("Capsule cutter",data)
        bpy.context.scene.collection.objects.link(cutter)
        cutter.location = Vector((15,0,11))/factor
        cutter.rotation_euler = (.24,.82,0)
    settings.solid_source = "EXISTING"
    settings.solid_cutter_object = cutter
    bpy.context.view_layer.objects.active = obj
    bpy.context.view_layer.update()


def execute(case, row):
    settings, factor = reset(case.get("unit",1.0))
    name, gap = case["model"], case["gap_mm"]
    route = case.get("route","PLANE")
    cfg = case.get("cfg")
    if case.get("real"):
        obj, dims = import_model(name,factor,Path(extras[0]),row)
    elif route not in {"PLANE","SOLID_BOX","SOLID_CAPSULE"}:
        obj, count = contour_shape(name,factor)
    else:
        obj = primitive(name,factor)
    if case.get("transformed"):
        obj.location = Vector((80,-63,47))/factor
        obj.rotation_euler = (.22,-.35,.43)
        obj.scale = (1.2,.78,1.1)
    target(obj,settings)
    settings.part_clearance_mm = gap
    if route=="PLANE":
        settings.split_mode = "PLANE"
        if case.get("real"):
            idx = case["axis_index"]
            normal, origin = Vector(tuple(int(i==idx) for i in range(3))), Vector()
            origin[idx] = dims[idx]*(case["fraction"]-.5)
        else:
            frame = obj.matrix_world.to_quaternion()
            normal = frame @ Vector(case["axis"]).normalized()
            origin = obj.matrix_world.translation + normal*case["offset_mm"]/factor
        settings.plane_origin = origin
        settings.plane_normal = normal
    elif route.startswith("SOLID"):
        setup_solid(settings,obj,route,factor,bool(cfg))
    else:
        set_contour(settings,obj,route,count)
        if "depth" in case:
            if route=="EXTRUDE":
                settings.loop_extrude_depth_mm = case["depth"]
            else:
                settings.material_extrude_depth_mm = case["depth"]
    if cfg:
        if route=="WHOLE":
            require(bpy.ops.chest.splitter_generate_preview() == {"FINISHED"},
                    settings.get_localized_status())
            choices = json.loads(settings.contact_choices)
            require(bool(choices),"região inteira sem contatos para selecionar")
            contact = max(choices,key=lambda choice: abs(choice["normal"][2]))
            require(bpy.ops.chest.splitter_choose_contact(index=contact["index"]) == {"FINISHED"},
                    settings.get_localized_status())
        configure(settings,cfg)
        if "yaw" in case:
            item = settings.manual_connectors.add()
            # Use the product's prepared frame only to express a known contact
            # point in editor coordinates. Rays still read the final output.
            from chest_part_splitter.src.connector_surface import prepare_split_candidates
            prep = prepare_split_candidates(bpy.context)
            world = Vector((25 if name=="torus" else 4.,2.,case["offset_mm"]))/factor
            uv = prep.world_to_uv_mm(world)
            item.u_mm, item.v_mm, item.yaw_deg = uv[0],uv[1],case["yaw"]
    preview(obj,settings,factor,row,cfg,case.get("reject"),case.get("save",False))


def capsule_cases():
    for radius, length_factor, segments, detail in itertools.product(
        (2,5,12),(2,2.1,3,5),(12,32),(4,8)
    ):
        yield dict(id=f"capsule-r{radius}-x{length_factor}-s{segments}-n{detail}",
                   radius=radius,length_factor=length_factor,segments=segments,detail=detail)


def verify_solid_capsule(case, row):
    bm = bmesh.new()
    r, n = case["radius"], case["segments"]
    length = r*case["length_factor"]
    try:
        geometry_solid.create_bmesh_capsule(bm,r,length,n,case["detail"])
        require(all(e.is_manifold and e.is_contiguous for e in bm.edges),"cápsula aberta ou invertida")
        half_cylinder = (length-2*r)/2
        cylinders = []
        max_residual = 0
        for v in bm.verts:
            x,y,z = v.co
            radial = math.hypot(x,y)
            cap_distance = math.hypot(radial,max(0,abs(z)-half_cylinder))
            max_residual = max(max_residual,abs(cap_distance-r))
            if abs(radial-r) < .0001:
                cylinders.append(z)
        close(max(v.co.z for v in bm.verts)-min(v.co.z for v in bm.verts),length,.0001,"comprimento")
        close(max_residual,0,.0001,"erro de perfil em relação a um segmento com raio")
        close(max(cylinders)-min(cylinders),2*half_cylinder,.0001,"trecho cilíndrico")
        require(len(cylinders)==n*(2 if half_cylinder else 1),"contagem de anéis no equador incorreta")
        row["radius_error_max_mm"] = max_residual
        row["outcome"] = "passed"
    finally:
        bm.free()


EXTRA_SHAPES = {
    "trevo": (36,3,.22,.15,1),
    "onda7": (42,7,.08,-.1,3),
    "vaso": (32,2,.04,.32,0),
    "pentagonal": (5,1,0,.18,0),
    "flor8": (48,8,.13,.08,1.7),
    "helice": (27,3,.16,-.41,0),
    "concha": (39,1,.19,.29,2.1),
    "coroa": (40,10,.09,0,3.2),
}


def extra_cases():
    for name, a, gap in itertools.product(EXTRA_SHAPES,range(3),(0,.07,.35)):
        yield dict(id=f"extra-{name}-{a}-{gap}", model=name, gap_mm=gap,
                   axis=((0,0,1),(.27,.23,1),(1,.32,-.18))[a],offset_mm=1.73,
                   transformed=a==1,unit=(1,.01,.001)[a])
    for name, kind, male, (side,end) in itertools.product(
        EXTRA_SHAPES, ("CYLINDER","CAPSULE"), "AB", ((0,.17),(.08,.2),(.24,.46))
    ):
        yield dict(id=f"extra-fit-{name}-{kind}-{male}-{side}", model=name,gap_mm=.09,
                   axis=(.12,-.19,1),offset_mm=-1.13,cfg=spec(kind,male,side,end))


def limits():
    for route, gap in itertools.product(("EXTRUDE","MATERIAL_DEPTH"),(0,.1,.25)):
        for depth in (1.5,5):
            yield dict(id=f"limite-oblique-{route}-{gap}-{depth}",model="oblique",
                       route=route, gap_mm=gap,depth=depth,
                       reject="exceeds the available thickness" if depth==5 else None)
    for route, gap in itertools.product(("DETACH","WHOLE","MATERIAL_BASE"),(.1,.25)):
        yield dict(id=f"limite-low_relief-{route}-{gap}",model="low_relief",route=route,
                   gap_mm=gap,reject="clearance" if gap==.25 else None)


def main():
    cases = {"extra":extra_cases,"limites":limits,"plane":plane_cases,"contour":contour_cases,"real":real_cases,"capsule":capsule_cases}
    results = []
    selected = set(extras[1:] if GROUP=="real" else extras)
    verify_limits = "--validar-limites" in selected
    selected.discard("--validar-limites")
    path = OUTPUT/f"{GROUP}.jsonl"
    with path.open("w",encoding="utf-8") as stream:
        for case in cases[GROUP]():
            if selected and case["id"] not in selected:
                continue
            if GROUP == "contour" and verify_limits:
                if case["model"] == "oblique" and case["route"] in ("EXTRUDE", "MATERIAL_DEPTH"):
                    case["reject"] = "exceeds the available thickness"
                elif (case["model"] == "low_relief" and case["gap_mm"] == .25
                      and case["route"] in ("DETACH", "MATERIAL_BASE", "WHOLE")):
                    case["reject"] = "clearance is too large"
            row = dict(case)
            started = time.monotonic()
            try:
                (verify_solid_capsule if GROUP=="capsule" else execute)(case,row)
            except Exception as exc:
                row.update(outcome="failed",detail=str(exc),traceback=traceback.format_exc())
            row["seconds"] = round(time.monotonic()-started,3)
            results.append(row)
            stream.write(json.dumps(row,ensure_ascii=False)+"\n")
            stream.flush()
            print("CASE",row["id"],row["outcome"],row["seconds"],flush=True)
    counts = Counter(row["outcome"] for row in results)
    print("RESULT", GROUP, bpy.app.version_string, str(addon.__file__), dict(counts),flush=True)
    require(bool(results),"nenhum caso selecionado")
    if counts["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
