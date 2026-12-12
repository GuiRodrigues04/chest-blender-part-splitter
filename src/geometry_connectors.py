"""Módulo de modelagem geométrica e posicionamento de encaixes (Fase 2).

Gera corpos sólidos de pinos macho (com chanfro de entrada) e cavidades fêmea
(com folga radial por lado e folga de fundo), executando uniões e diferenças
booleanas transacionais e robustas.
"""
from .translations import localized_format

import math
from typing import List, Tuple, Dict, Any, Optional
import bpy
import bmesh
from mathutils import Vector, Matrix, Quaternion, Euler
from mathutils.bvhtree import BVHTree

from .constants import (
    CLEARANCE_PRESETS,
)


class ConnectorValidationError(Exception):
    """Exceção para violações de limites geométricos de encaixes."""
    pass


def point_in_polygon_2d(x: float, y: float, poly: List[Tuple[float, float]]) -> bool:
    """Teste de inclusão de ponto 2D em polígono via Ray Casting (Teorema de Jordan)."""
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def point_to_segment_dist_sq(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """Calcula o quadrado da distância euclidiana de um ponto 2D a um segmento de reta."""
    dx = x2 - x1
    dy = y2 - y1
    l2 = dx * dx + dy * dy
    if l2 < 1e-12:
        return (px - x1) ** 2 + (py - y1) ** 2
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return (px - proj_x) ** 2 + (py - proj_y) ** 2


def min_distance_to_polygon_boundaries(
    px: float,
    py: float,
    outer_polys: List[List[Tuple[float, float]]],
    hole_polys: List[List[Tuple[float, float]]],
) -> float:
    """Calcula a menor distância euclidiana de um ponto até as bordas da interface (B06 / D2)."""
    min_d_sq = 1e18
    for poly in outer_polys:
        m = len(poly)
        for i in range(m):
            p1 = poly[i]
            p2 = poly[(i + 1) % m]
            d_sq = point_to_segment_dist_sq(px, py, p1[0], p1[1], p2[0], p2[1])
            if d_sq < min_d_sq:
                min_d_sq = d_sq
    for h_poly in hole_polys:
        m = len(h_poly)
        for i in range(m):
            p1 = h_poly[i]
            p2 = h_poly[(i + 1) % m]
            d_sq = point_to_segment_dist_sq(px, py, p1[0], p1[1], p2[0], p2[1])
            if d_sq < min_d_sq:
                min_d_sq = d_sq
    return math.sqrt(min_d_sq) if min_d_sq < 1e17 else 0.0


def find_optimal_grid_axes(
    outer_poly: List[Tuple[float, float]],
    u_axis: Vector,
    v_axis: Vector,
) -> Tuple[Vector, Vector, float, float, float, float]:
    """Determina os eixos alinhados à orientação natural do contorno para grade 2x2 (C05).
    
    Analisa os ângulos das arestas do polígono para encontrar a caixa envolvente mínima (OMBB).
    Para retângulos e quadrados com qualquer rotação (ex: 45°), alinha perfeitamente a grade às arestas.
    """
    n_pts = len(outer_poly)
    if n_pts < 3:
        return u_axis, v_axis, 0.0, 0.0, 0.0, 0.0

    best_area = 1e18
    best_angle = 0.0
    best_min_u, best_max_u = 0.0, 0.0
    best_min_v, best_max_v = 0.0, 0.0

    # Testa os ângulos de cada aresta do polígono
    tested_angles = [0.0]
    for i in range(n_pts):
        p1 = outer_poly[i]
        p2 = outer_poly[(i + 1) % n_pts]
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        length = math.hypot(dx, dy)
        if length > 1e-6:
            ang = math.atan2(dy, dx) % (math.pi / 2.0)
            tested_angles.append(ang)

    for ang in tested_angles:
        cos_a = math.cos(ang)
        sin_a = math.sin(ang)
        proj_u = [x * cos_a + y * sin_a for x, y in outer_poly]
        proj_v = [-x * sin_a + y * cos_a for x, y in outer_poly]
        w = max(proj_u) - min(proj_u)
        h = max(proj_v) - min(proj_v)
        area = w * h
        if area < best_area - 1e-6:
            best_area = area
            best_angle = ang
            best_min_u, best_max_u = min(proj_u), max(proj_u)
            best_min_v, best_max_v = min(proj_v), max(proj_v)

    cos_b = math.cos(best_angle)
    sin_b = math.sin(best_angle)
    grid_u_axis = (u_axis * cos_b + v_axis * sin_b).normalized()
    grid_v_axis = (-u_axis * sin_b + v_axis * cos_b).normalized()

    span_u = best_max_u - best_min_u
    span_v = best_max_v - best_min_v
    center_u = (best_min_u + best_max_u) * 0.5
    center_v = (best_min_v + best_max_v) * 0.5

    return grid_u_axis, grid_v_axis, span_u, span_v, center_u, center_v


def create_capsule_2d_profile(w: float, half_len: float, segments: int = 32, offset: float = 0.0) -> List[Tuple[float, float]]:
    """Gera pontos 2D fechados e ordenados para o perfil de estádio/cápsula com suporte a offset uniforme.
    
    Inclui os pontos finais de tangência para que os lados retos sejam estritamente paralelos,
    garantindo folga perimetral uniforme sem segmentos diagonais indevidos.
    """
    half_segs = max(8, segments // 2)
    r = max(1e-5, w - offset)
    if half_len < 1e-6:
        # Círculo perfeito
        return [(r * math.cos(2.0 * math.pi * i / segments), r * math.sin(2.0 * math.pi * i / segments)) for i in range(segments)]

    pts = []
    # Arco superior: centro (0, half_len), ângulo de 0 a pi (incluindo extremos tangentes)
    for i in range(half_segs + 1):
        ang = math.pi * (i / half_segs)
        pts.append((r * math.cos(ang), half_len + r * math.sin(ang)))
    # Arco inferior: centro (0, -half_len), ângulo de pi a 2*pi (incluindo extremos tangentes)
    for i in range(half_segs + 1):
        ang = math.pi + math.pi * (i / half_segs)
        pts.append((r * math.cos(ang), -half_len + r * math.sin(ang)))
    return pts


def create_pin_mesh_data(
    name: str,
    connector_type: str,
    diameter: float,
    length: float,
    chamfer: float = 0.8,
    is_cavity: bool = False,
    clearance_side: float = 0.0,
    clearance_end: float = 0.0,
    segments: int = 32,
    capsule_length: float = 0.0,
) -> bpy.types.Mesh:
    """Cria uma malha sólida para o pino macho ou cavidade fêmea.
    
    Convenção Dimensional Estrita:
    - Macho (is_cavity=False): diâmetro D, comprimento lateral L, projeção útil length, chanfro na ponta.
    - Cavidade (is_cavity=True): diâmetro D + 2*clearance_side, comprimento L + 2*clearance_side,
      profundidade útil length + clearance_end, sem chanfro automático.
    - Separação entre centros dos semicírculos da cápsula: exatamente L - D em macho e cavidade.
    """
    bm = bmesh.new()

    eff_radius = (diameter / 2.0) + (clearance_side if is_cavity else 0.0)
    eff_length = length + (clearance_end if is_cavity else 0.0)
    eff_chamfer = 0.0 if is_cavity else min(chamfer, eff_length * 0.4, eff_radius * 0.7)

    # Tolerância proporcional de sobreposição na base para garantir operação booleana não coplanar
    base_offset = min(eff_length * 0.05, eff_radius * 0.1)
    z_min = -base_offset
    z_max = eff_length
    z_shoulder = z_max - eff_chamfer

    base_verts = []
    shoulder_verts = []
    tip_verts = []

    if connector_type == 'CAPSULE':
        # Chave tipo cápsula / estádio
        w = eff_radius
        eff_cap_len = max(diameter, capsule_length) if capsule_length > 0.0 else (diameter * 2.4)
        # Centros dos semicírculos ficam separados por L - D
        half_len = (eff_cap_len - diameter) / 2.0

        prof = create_capsule_2d_profile(w, half_len, segments=segments)
        prof_tip = create_capsule_2d_profile(w, half_len, segments=segments, offset=eff_chamfer) if eff_chamfer > 0.0 else []

        for idx, (x, y) in enumerate(prof):
            base_verts.append(bm.verts.new((x, y, z_min)))
            shoulder_verts.append(bm.verts.new((x, y, z_shoulder)))
            if eff_chamfer > 0.0:
                tx, ty = prof_tip[idx]
                tip_verts.append(bm.verts.new((tx, ty, z_max)))

    else:
        # Padrão: Pino Cilíndrico
        tip_r = max(eff_radius * 0.2, eff_radius - eff_chamfer)

        for i in range(segments):
            ang = 2.0 * math.pi * i / segments
            cos_a = math.cos(ang)
            sin_a = math.sin(ang)

            base_verts.append(bm.verts.new((eff_radius * cos_a, eff_radius * sin_a, z_min)))
            shoulder_verts.append(bm.verts.new((eff_radius * cos_a, eff_radius * sin_a, z_shoulder)))
            if eff_chamfer > 0.0:
                tip_verts.append(bm.verts.new((tip_r * cos_a, tip_r * sin_a, z_max)))

    # Face inferior (aponta para -Z)
    bm.faces.new(reversed(base_verts))

    # Paredes laterais
    num_v = len(base_verts)
    for i in range(num_v):
        i_next = (i + 1) % num_v
        bm.faces.new((base_verts[i], base_verts[i_next], shoulder_verts[i_next], shoulder_verts[i]))
        if eff_chamfer > 0.0:
            bm.faces.new((shoulder_verts[i], shoulder_verts[i_next], tip_verts[i_next], tip_verts[i]))

    # Topo (fechamento superior)
    bm.faces.new(tip_verts if eff_chamfer > 0.0 else shoulder_verts)

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])

    mesh_data = bpy.data.meshes.new(name)
    bm.to_mesh(mesh_data)
    bm.free()
    return mesh_data


def check_receiving_wall_thickness(
    obj_female: bpy.types.Object,
    positions: List[Vector],
    normal: Vector,
    required_depth_bu: float,
    min_wall_bu: float = 1e-4,
    cavity_radius_bu: float = 0.0,
) -> Tuple[bool, float]:
    """Verifica se a cavidade de inserção atravessaria a parede da peça receptora (Defeito C5).
    
    Amostra o centro e pontos perimétricos para detectar paredes inclinadas ou perfurações
    indesejadas em quinas e superfícies curvas.
    """
    depsgraph = bpy.context.evaluated_depsgraph_get()
    eval_obj = obj_female.evaluated_get(depsgraph)
    eval_mesh = eval_obj.to_mesh()
    try:
        bm = bmesh.new()
        bm.from_mesh(eval_mesh)
        bm.transform(obj_female.matrix_world)
        bm.normal_update()
        bvh = BVHTree.FromBMesh(bm)
        norm = normal.normalized()

        # Vetores perpendiculares no plano de corte para amostragem perimétrica
        ref = Vector((1.0, 0.0, 0.0))
        if abs(norm.dot(ref)) > 0.9:
            ref = Vector((0.0, 1.0, 0.0))
        u_dir = norm.cross(ref).normalized()
        v_dir = norm.cross(u_dir).normalized()

        sample_offsets = [Vector((0.0, 0.0, 0.0))]
        if cavity_radius_bu > 1e-5:
            r = cavity_radius_bu * 0.95
            sample_offsets.extend([
                u_dir * r,
                -u_dir * r,
                v_dir * r,
                -v_dir * r,
            ])

        min_found_depth = 1e9

        for pos in positions:
            for offset_idx, offset in enumerate(sample_offsets):
                sample_p = pos + offset
                ray_start = sample_p + norm * 1e-4
                hit_loc, hit_norm, hit_idx, hit_dist = bvh.ray_cast(ray_start, norm)
                if hit_loc is None:
                    if offset_idx == 0:
                        bm.free()
                        return False, 0.0
                    avail_depth = 0.0
                else:
                    if hit_norm.dot(norm) < -1e-6:
                        entry_depth = (hit_loc-sample_p).length
                        if entry_depth >= required_depth_bu:
                            bm.free()
                            return False, 0.0
                        eps = max(1e-5, required_depth_bu * 1e-3)
                        hit_loc, hit_norm, hit_idx, hit_dist = bvh.ray_cast(hit_loc+norm*eps, norm)
                        if hit_loc is None or hit_norm.dot(norm) <= 0:
                            bm.free()
                            return False, 0.0
                    avail_depth = (hit_loc - sample_p).length

                if avail_depth < min_found_depth:
                    min_found_depth = avail_depth

                if avail_depth < (required_depth_bu + min_wall_bu):
                    bm.free()
                    return False, avail_depth

        bm.free()
        return True, min_found_depth if min_found_depth < 1e8 else 0.0
    finally:
        eval_obj.to_mesh_clear()



def sample_domain_valid_points(
    outer_polys: List[List[Tuple[float, float]]],
    hole_polys: List[List[Tuple[float, float]]],
    min_u: float,
    max_u: float,
    min_v: float,
    max_v: float,
    check_r: float,
    steps: int = 35,
) -> List[Tuple[float, float, float]]:
    """Amostra pontos no interior do domínio sólido da interface que respeitam a margem de segurança.
    
    Retorna lista de tuplas (u, v, dist_to_boundary) ordenadas da maior para a menor distância.
    """
    valid = []
    if not outer_polys:
        return valid
    span_u = max_u - min_u
    span_v = max_v - min_v
    for si in range(1, steps):
        gu = min_u + (span_u * si / steps)
        for sj in range(1, steps):
            gv = min_v + (span_v * sj / steps)
            if any(point_in_polygon_2d(gu, gv, poly) for poly in outer_polys):
                if not any(point_in_polygon_2d(gu, gv, h_poly) for h_poly in hole_polys):
                    d = min_distance_to_polygon_boundaries(gu, gv, outer_polys, hole_polys)
                    if d >= check_r - 1e-6:
                        valid.append((gu, gv, d))
    valid.sort(key=lambda item: item[2], reverse=True)
    return valid


def segment_distance_sq(a, b, c, d):
    """Squared distance between closed 2D segments, including crossings/degeneracy."""
    def cross(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1]) - (q[1]-p[1])*(r[0]-p[0])
    if (max(min(a[0], b[0]), min(c[0], d[0])) <= min(max(a[0], b[0]), max(c[0], d[0]))
            and max(min(a[1], b[1]), min(c[1], d[1])) <= min(max(a[1], b[1]), max(c[1], d[1]))
            and cross(a, b, c)*cross(a, b, d) <= 0
            and cross(c, d, a)*cross(c, d, b) <= 0):
        return 0.0
    return min(point_to_segment_dist_sq(*a, *c, *d),
               point_to_segment_dist_sq(*b, *c, *d),
               point_to_segment_dist_sq(*c, *a, *b),
               point_to_segment_dist_sq(*d, *a, *b))


def connector_center_segment(u, v, half_len=0.0, yaw_rad=0.0):
    du, dv = half_len*math.cos(yaw_rad), half_len*math.sin(yaw_rad)
    return (u-du, v-dv), (u+du, v+dv)


def validate_connector_footprint(
    u_p: float,
    v_p: float,
    check_r: float,
    outer_polys: List[List[Tuple[float, float]]],
    hole_polys: List[List[Tuple[float, float]]],
    edge_margin_mm: float = 1.0,
    connector_type: str = 'CYLINDER',
    half_len: float = 0.0,
    yaw_rad: float = 0.0,
) -> Tuple[bool, str]:
    """Valida se o footprint completo de um encaixe cabe no domínio sólido sem cruzar furos ou bordas."""
    if not outer_polys:
        return False, "Interface de contato não preparada"
    a, b = connector_center_segment(u_p, v_p,
        half_len if connector_type == 'CAPSULE' else 0.0, yaw_rad)
    radius_sq = max(0.0, check_r - 1e-9)**2
    def distance_to_edges(poly):
        return min(segment_distance_sq(a, b, poly[i], poly[(i+1) % len(poly)])
                   for i in range(len(poly)))
    # An exact disk/capsule test also detects a tiny hole wholly inside the
    # footprint, which checking 16 perimeter samples misses.
    fits_outer = any(
        point_in_polygon_2d(*a, poly) and point_in_polygon_2d(*b, poly)
        and distance_to_edges(poly) >= radius_sq for poly in outer_polys if len(poly) >= 3)
    if not fits_outer:
        return False, f"Ultrapassa margem ({edge_margin_mm:.1f} mm) ou cai fora da peça"
    for poly in hole_polys:
        if (point_in_polygon_2d(*a, poly) or point_in_polygon_2d(*b, poly)
                or distance_to_edges(poly) < radius_sq):
            return False, "Invade furo ou vazio interno da interface"
    return True, "OK"

def compute_connector_layout(
    target_mesh: bpy.types.Mesh,
    matrix_world: Matrix,
    plane_origin: Vector,
    plane_normal: Vector,
    distribution: str = 'CENTER',
    edge_margin_mm: float = 3.0,
    unit_scale: float = 1000.0,
    diameter_mm: float = 6.0,
    clearance_per_side_mm: float = 0.15,
    interface: Optional[Any] = None,
    connector_type: str = 'CYLINDER',
    capsule_length_mm: float = 0.0,
    adjust_to_valid_area: bool = False,
    manual_specs: Optional[List[Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """Calcula posições, eixos de alinhamento e limites seguros para encaixes na interface de corte."""
    outer_polys = []
    hole_polys = []

    if interface is not None and getattr(interface, "outer_contours_uv", None) and interface.outer_contours_uv:
        plane_origin = interface.origin_world
        norm = plane_normal.normalized()
        u_axis = interface.axis_u_world
        v_axis = interface.axis_v_world
        outer_polys = interface.outer_contours_uv
        hole_polys = getattr(interface, "hole_contours_uv", []) or []
        u_coords = [pt[0] for poly in outer_polys for pt in poly]
        v_coords = [pt[1] for poly in outer_polys for pt in poly]
        cut_pts = [interface.uv_to_world(pt[0], pt[1]) for poly in outer_polys for pt in poly]
    else:
        bm = bmesh.new()
        bm.from_mesh(target_mesh)
        bm.transform(matrix_world)
        bm.normal_update()

        norm = plane_normal.normalized()

        res = bmesh.ops.bisect_plane(
            bm,
            geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
            plane_co=plane_origin,
            plane_no=norm,
            clear_outer=False,
            clear_inner=False,
        )

        cut_edges = [e for e in res.get("geom_cut", []) if isinstance(e, bmesh.types.BMEdge)]
        cut_pts = [v.co.copy() for e in cut_edges for v in e.verts]
        from .geometry_plane import reconstruct_boundary_loops
        boundary_loops = reconstruct_boundary_loops(cut_edges)
        bm.free()
        if not boundary_loops:
            raise ConnectorValidationError("Nenhuma interface de corte válida encontrada para posicionamento de encaixes.")
        from .geometry_contract import build_cut_interface
        section = build_cut_interface(
            plane_origin, norm, cut_pts, unit_scale=unit_scale,
            boundary_loops_world=boundary_loops)
        u_axis, v_axis = section.axis_u_world, section.axis_v_world
        outer_polys, hole_polys = section.outer_contours_uv, section.hole_contours_uv
        u_coords = [pt[0] for poly in outer_polys for pt in poly]
        v_coords = [pt[1] for poly in outer_polys for pt in poly]

    min_u, max_u = min(u_coords), max(u_coords)
    min_v, max_v = min(v_coords), max(v_coords)

    center_u = (min_u + max_u) / 2.0
    center_v = (min_v + max_v) / 2.0
    span_u = max_u - min_u
    span_v = max_v - min_v

    if span_u >= span_v:
        major_axis = u_axis
        minor_axis = v_axis
        span_major = span_u
        span_minor = span_v
        center_major = center_u
        center_minor = center_v
    else:
        major_axis = v_axis
        minor_axis = u_axis
        span_major = span_v
        span_minor = span_u
        center_major = center_v
        center_minor = center_u

    span_major_mm = span_major * unit_scale
    span_minor_mm = span_minor * unit_scale

    # Validação de espaço mínimo admissível para o perfil base (Critério C1)
    cavity_diam_mm = diameter_mm + 2.0 * clearance_per_side_mm
    req_min_span_mm = cavity_diam_mm + 2.0 * edge_margin_mm

    if not (distribution == 'MANUAL' and not manual_specs) and (
            span_minor_mm < req_min_span_mm - 1e-3 or span_major_mm < req_min_span_mm - 1e-3):
        raise ConnectorValidationError(
            localized_format('audit.dynamic.0', v0=span_major_mm, v1=span_minor_mm, v2=edge_margin_mm, v3=req_min_span_mm, v4=req_min_span_mm)
        )

    margin_bu = edge_margin_mm / unit_scale
    avail_major = max(0.0, (span_major / 2.0) - margin_bu)
    avail_minor = max(0.0, (span_minor / 2.0) - margin_bu)

    positions = []

    check_r = (diameter_mm / 2.0 + clearance_per_side_mm + edge_margin_mm) / unit_scale
    valid_domain_points = sample_domain_valid_points(outer_polys, hole_polys, min_u, max_u, min_v, max_v, check_r, steps=35) if outer_polys and distribution != 'MANUAL' else []

    # Validação de distribuições múltiplas e Modo Manual (A05 / A07)
    manual_eval_results = []
    if distribution == 'MANUAL':
        if manual_specs and len(manual_specs) > 0:
            for m_idx, spec in enumerate(manual_specs):
                u_bu = spec.get("u_mm", 0.0) / unit_scale
                v_bu = spec.get("v_mm", 0.0) / unit_scale
                yaw_rad = math.radians(spec.get("yaw_deg", 0.0))
                p = plane_origin + (u_axis * u_bu) + (v_axis * v_bu)
                positions.append(p)
                eff_cap = max(diameter_mm, capsule_length_mm) if capsule_length_mm > 0.0 else (diameter_mm * 2.4)
                half_len = max(0.0, (eff_cap - diameter_mm) / 2.0) / unit_scale if connector_type == 'CAPSULE' else 0.0
                is_ok, reason = validate_connector_footprint(u_bu, v_bu, check_r, outer_polys, hole_polys, edge_margin_mm, connector_type, half_len, yaw_rad)
                manual_eval_results.append({"index": m_idx, "is_valid": is_ok, "reason": reason})
        else:
            # Lista manual vazia: nenhum pino é sintetizado (PM10)
            positions = []
            manual_eval_results = []

    elif distribution == 'CENTER':
        cand_u, cand_v = center_u, center_v
        if interface is not None and getattr(interface, 'complete_contact_domain', False):
            from .connector_domain import domain_centroid
            center = domain_centroid(outer_polys, hole_polys)
            if center is not None:
                cand_u, cand_v = center
        is_center_valid = False
        if outer_polys:
            in_outer = any(point_in_polygon_2d(cand_u, cand_v, poly) for poly in outer_polys)
            not_in_hole = not any(point_in_polygon_2d(cand_u, cand_v, h_poly) for h_poly in hole_polys)
            if in_outer and not_in_hole:
                dist_to_edges = min_distance_to_polygon_boundaries(cand_u, cand_v, outer_polys, hole_polys)
                if dist_to_edges >= check_r - 1e-6:
                    is_center_valid = True

        if not is_center_valid:
            if not adjust_to_valid_area:
                raise ConnectorValidationError(
                    "Centro da interface de corte está fora da peça ou dentro de um furo. "
                    "Ative 'Ajustar para Área Válida' ou use posicionamento manual."
                )
            if valid_domain_points:
                cand_u, cand_v = valid_domain_points[0][0], valid_domain_points[0][1]
            elif outer_polys:
                best_pt = (cand_u, cand_v)
                best_dist = -1.0
                steps = 25
                for si in range(1, steps):
                    gu = min_u + (span_u * si / steps)
                    for sj in range(1, steps):
                        gv = min_v + (span_v * sj / steps)
                        if any(point_in_polygon_2d(gu, gv, poly) for poly in outer_polys):
                            if not any(point_in_polygon_2d(gu, gv, h_poly) for h_poly in hole_polys):
                                d = min_distance_to_polygon_boundaries(gu, gv, outer_polys, hole_polys)
                                if d > best_dist:
                                    best_dist = d
                                    best_pt = (gu, gv)
                cand_u, cand_v = best_pt

        p = plane_origin + (u_axis * cand_u) + (v_axis * cand_v)
        positions.append(p)

    elif distribution == 'LINEAR_2':
        d_major = avail_major * 0.55
        p1 = plane_origin + major_axis*(center_major-d_major) + minor_axis*center_minor
        p2 = plane_origin + major_axis*(center_major+d_major) + minor_axis*center_minor
        half = max(0.0, capsule_length_mm-diameter_mm)/(2*unit_scale) if connector_type == 'CAPSULE' else 0.0
        yaw = math.atan2(major_axis.dot(v_axis), major_axis.dot(u_axis))
        def valid_position(p):
            uv = ((p-plane_origin).dot(u_axis), (p-plane_origin).dot(v_axis))
            return validate_connector_footprint(*uv, check_r, outer_polys, hole_polys,
                                                edge_margin_mm, connector_type, half, yaw)[0]
        min_sep = (diameter_mm+2*clearance_per_side_mm+1.0)/unit_scale
        def separated(a, b):
            ua, va = (a-plane_origin).dot(u_axis), (a-plane_origin).dot(v_axis)
            ub, vb = (b-plane_origin).dot(u_axis), (b-plane_origin).dot(v_axis)
            return segment_distance_sq(*connector_center_segment(ua,va,half,yaw),
                                       *connector_center_segment(ub,vb,half,yaw)) >= min_sep**2
        if not (valid_position(p1) and valid_position(p2) and separated(p1,p2)):
            candidates = [plane_origin+u_axis*u+v_axis*v for u,v,_ in valid_domain_points]
            candidates = [p for p in candidates if valid_position(p)]
            # Sample the whole domain, including both arms of a concavity.
            candidates = candidates[::max(1, len(candidates)//256)]
            best = None
            best_distance = -1.0
            for i, a in enumerate(candidates):
                for b in candidates[i+1:]:
                    distance = (a-b).length_squared
                    if distance > best_distance and separated(a,b):
                        best, best_distance = (a,b), distance
            if best is None:
                raise ConnectorValidationError("Não há espaço útil para dois pinos com essas dimensões e margem.")
            p1, p2 = best
        positions.extend([p1,p2])

    elif distribution == 'LINEAR_3':
        min_span_linear3 = 3.0 * cavity_diam_mm + 2.0 * edge_margin_mm + 4.0
        if span_major_mm < min_span_linear3:
            raise ConnectorValidationError(
                localized_format('audit.dynamic.5', v0=min_span_linear3, v1=span_major_mm)
            )
        p_mid = plane_origin + (major_axis * center_major) + (minor_axis * center_minor)
        d_major = avail_major * 0.7
        p1 = plane_origin + (major_axis * (center_major - d_major)) + (minor_axis * center_minor)
        p2 = plane_origin + (major_axis * (center_major + d_major)) + (minor_axis * center_minor)
        positions.extend([p_mid, p1, p2])

    elif distribution == 'AUTO_SHAPE':
        min_span_auto2 = 2.0 * cavity_diam_mm + 2.0 * edge_margin_mm + 2.0
        placed_2 = False
        if span_major_mm >= min_span_auto2 and (span_major / max(span_minor, 1e-4)) >= 1.6:
            d_major = avail_major * 0.55
            if outer_polys:
                best_d = d_major
                best_min_dist = -1.0
                for factor in [0.55, 0.45, 0.35, 0.65, 0.25]:
                    dt = avail_major * factor
                    test_p1 = plane_origin + (major_axis * (center_major - dt)) + (minor_axis * center_minor)
                    test_p2 = plane_origin + (major_axis * (center_major + dt)) + (minor_axis * center_minor)
                    rel1 = test_p1 - plane_origin
                    rel2 = test_p2 - plane_origin
                    u1, v1 = rel1.dot(u_axis), rel1.dot(v_axis)
                    u2, v2 = rel2.dot(u_axis), rel2.dot(v_axis)
                    if any(point_in_polygon_2d(u1, v1, poly) for poly in outer_polys) and not any(point_in_polygon_2d(u1, v1, h) for h in hole_polys):
                        if any(point_in_polygon_2d(u2, v2, poly) for poly in outer_polys) and not any(point_in_polygon_2d(u2, v2, h) for h in hole_polys):
                            dist1 = min_distance_to_polygon_boundaries(u1, v1, outer_polys, hole_polys)
                            dist2 = min_distance_to_polygon_boundaries(u2, v2, outer_polys, hole_polys)
                            min_d = min(dist1, dist2)
                            if min_d > best_min_dist:
                                best_min_dist = min_d
                                best_d = dt
                if best_min_dist >= check_r - 1e-6:
                    d_major = best_d
                    p1 = plane_origin + (major_axis * (center_major - d_major)) + (minor_axis * center_minor)
                    p2 = plane_origin + (major_axis * (center_major + d_major)) + (minor_axis * center_minor)
                    positions.extend([p1, p2])
                    placed_2 = True
            else:
                p1 = plane_origin + (major_axis * (center_major - d_major)) + (minor_axis * center_minor)
                p2 = plane_origin + (major_axis * (center_major + d_major)) + (minor_axis * center_minor)
                positions.extend([p1, p2])
                placed_2 = True

        if not placed_2:
            best_pt = (center_u, center_v)
            best_dist = -1.0
            if outer_polys:
                steps = 25
                for si in range(1, steps):
                    gu = min_u + (span_u * si / steps)
                    for sj in range(1, steps):
                        gv = min_v + (span_v * sj / steps)
                        if any(point_in_polygon_2d(gu, gv, poly) for poly in outer_polys):
                            if not any(point_in_polygon_2d(gu, gv, h_poly) for h_poly in hole_polys):
                                d = min_distance_to_polygon_boundaries(gu, gv, outer_polys, hole_polys)
                                if d > best_dist:
                                    best_dist = d
                                    best_pt = (gu, gv)
            p = plane_origin + (u_axis * best_pt[0]) + (v_axis * best_pt[1])
            positions.append(p)

    elif distribution == 'GRID_4':
        min_grid_major = 2.0 * cavity_diam_mm + 2.0 * edge_margin_mm + 2.0
        min_grid_minor = 2.0 * cavity_diam_mm + 2.0 * edge_margin_mm + 2.0

        grid_u_axis = u_axis
        grid_v_axis = v_axis
        grid_span_u = span_u
        grid_span_v = span_v
        grid_center_u = center_u
        grid_center_v = center_v

        # Se houver contorno poligonal definido, calcula os eixos ótimos alinhados às arestas (OMBB - C05)
        if outer_polys:
            g_u, g_v, s_u, s_v, c_u, c_v = find_optimal_grid_axes(outer_polys[0], u_axis, v_axis)
            if s_u > 1e-4 and s_v > 1e-4:
                grid_u_axis = g_u
                grid_v_axis = g_v
                grid_span_u = s_u
                grid_span_v = s_v
                grid_center_u = c_u
                grid_center_v = c_v

        grid_span_u_mm = grid_span_u * unit_scale
        grid_span_v_mm = grid_span_v * unit_scale

        if grid_span_u_mm < min_grid_minor - 1e-3 or grid_span_v_mm < min_grid_minor - 1e-3:
            raise ConnectorValidationError(
                localized_format('audit.dynamic.7', v0=min_grid_major, v1=min_grid_minor, v2=grid_span_u_mm, v3=grid_span_v_mm)
            )

        avail_grid_u = max(0.0, (grid_span_u / 2.0) - margin_bu)
        avail_grid_v = max(0.0, (grid_span_v / 2.0) - margin_bu)

        check_r = (diameter_mm / 2.0 + clearance_per_side_mm + edge_margin_mm) / unit_scale
        min_pitch_mm = cavity_diam_mm + 2.0

        def _generate_4_cand(scale_f: float) -> List[Vector]:
            du = avail_grid_u * scale_f
            dv = avail_grid_v * scale_f
            pts = []
            for su, sv in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                p = plane_origin + (grid_u_axis * (grid_center_u + su * du)) + (grid_v_axis * (grid_center_v + sv * dv))
                pts.append(p)
            return pts

        # Check the ends as well as the center before accepting a grid.
        grid_half_len = max(0., capsule_length_mm - diameter_mm) / (2.0 * unit_scale)
        grid_yaw = math.atan2(major_axis.dot(v_axis), major_axis.dot(u_axis))

        def _is_4_cand_valid(pts: List[Vector]) -> bool:
            if not outer_polys:
                return True
            for pos in pts:
                up = (pos - plane_origin).dot(u_axis)
                vp = (pos - plane_origin).dot(v_axis)
                if not validate_connector_footprint(
                        up, vp, check_r, outer_polys, hole_polys, edge_margin_mm,
                        connector_type, grid_half_len, grid_yaw)[0]:
                    return False
            return True

        selected_cand = None
        for test_scale in (0.55, 0.50, 0.45, 0.40, 0.35, 0.30, 0.25, 0.20, 0.15):
            cand = _generate_4_cand(test_scale)
            du_mm = 2.0 * avail_grid_u * test_scale * unit_scale
            dv_mm = 2.0 * avail_grid_v * test_scale * unit_scale
            if du_mm < min_pitch_mm or dv_mm < min_pitch_mm:
                continue
            if _is_4_cand_valid(cand):
                selected_cand = cand
                break

        if selected_cand is not None:
            positions.extend(selected_cand)
        else:
            cand_nom = _generate_4_cand(0.55)
            positions.extend(cand_nom)

    # Cálculo dos limites laterais seguros para cápsula
    min_pitch_mm = 1e9
    if len(positions) >= 2:
        for i in range(len(positions)):
            for j in range(i + 1, len(positions)):
                dist = (positions[i] - positions[j]).length * unit_scale
                if dist < min_pitch_mm:
                    min_pitch_mm = dist
        pitch_limit_mm = max(diameter_mm, min_pitch_mm - (2.0 * clearance_per_side_mm + 2.0))
    else:
        pitch_limit_mm = 1e9

    if len(positions) == 0:
        edge_limit_mm = max(diameter_mm, span_major_mm - (2.0 * edge_margin_mm + 2.0 * clearance_per_side_mm))
    elif len(positions) == 1:
        edge_limit_mm = max(diameter_mm, span_major_mm - (2.0 * edge_margin_mm + 2.0 * clearance_per_side_mm))
    else:
        center_pos = sum(positions, Vector()) / len(positions)
        max_dist_center_mm = max((p - center_pos).length * unit_scale for p in positions)
        avail_outer_mm = (span_major_mm / 2.0) - max_dist_center_mm
        edge_limit_mm = max(diameter_mm, 2.0 * max(diameter_mm / 2.0, avail_outer_mm - (edge_margin_mm + clearance_per_side_mm)))

    # Rounding to nearest can push an end back through the safety margin.
    limit = min(pitch_limit_mm, edge_limit_mm)
    max_safe_lateral_mm = max(diameter_mm, math.floor(limit * 10 + 1e-6) / 10)

    adjusted_cap_len_mm = capsule_length_mm
    capsule_was_adjusted = False
    if connector_type == 'CAPSULE' and len(positions) > 0 and distribution != 'MANUAL':
        if capsule_length_mm <= 0.0 or capsule_length_mm > max_safe_lateral_mm:
            adjusted_cap_len_mm = max_safe_lateral_mm
            capsule_was_adjusted = (capsule_length_mm > 0.0 and adjusted_cap_len_mm != capsule_length_mm)

        cavity_cap_len_mm = adjusted_cap_len_mm + 2.0 * clearance_per_side_mm
        req_major_mm = cavity_cap_len_mm + 2.0 * edge_margin_mm
        if span_major_mm < req_major_mm - 1e-3:
            raise ConnectorValidationError(
                localized_format('audit.dynamic.1', v0=span_major_mm, v1=edge_margin_mm, v2=req_major_mm)
            )

    capsule_axis = major_axis
    # The same exact footprint test is used in the editor and at generation.
    if outer_polys and distribution != 'MANUAL':
        check_r = (diameter_mm / 2.0 + clearance_per_side_mm + edge_margin_mm) / unit_scale
        yaw = math.atan2(major_axis.dot(v_axis), major_axis.dot(u_axis))
        half_len = max(0.0, (adjusted_cap_len_mm - diameter_mm) / 2.0) / unit_scale
        for idx, pos in enumerate(positions):
            uv = ((pos-plane_origin).dot(u_axis), (pos-plane_origin).dot(v_axis))
            valid, reason = validate_connector_footprint(
                *uv, check_r, outer_polys, hole_polys, edge_margin_mm,
                connector_type, half_len, yaw)
            if not valid and distribution == 'CENTER' and adjust_to_valid_area and connector_type == 'CAPSULE':
                # A disk can fit a narrow sloped strip while the capsule ends
                # cross its rim. Prefer sliding before aligning to a long edge.
                edges = [(b[0]-a[0], b[1]-a[1]) for poly in outer_polys
                         for a, b in zip(poly, poly[1:] + poly[:1])]
                edges.sort(key=lambda d: math.hypot(*d), reverse=True)
                angles = [yaw] + [math.atan2(dv, du) for du, dv in edges[:12]]
                for angle in angles:
                    for u, v, _ in valid_domain_points:
                        if validate_connector_footprint(
                                u, v, check_r, outer_polys, hole_polys, edge_margin_mm,
                                connector_type, half_len, angle)[0]:
                            positions[idx] = plane_origin + u_axis * u + v_axis * v
                            capsule_axis = math.cos(angle)*u_axis + math.sin(angle)*v_axis
                            valid = True
                            break
                    if valid:
                        break
            if not valid:
                raise ConnectorValidationError(localized_format('audit.dynamic.2', v0=idx + 1, v1=reason))

    if interface is not None:
        from .geometry_contract import interface_point
        positions = [interface_point(interface, *(interface.world_to_uv(p))) for p in positions]

    # Constrói rotações individuais precisas por pino (PM11)
    pin_rotations = []
    norm_z = norm.normalized()
    for idx, pos in enumerate(positions):
        if connector_type == 'CAPSULE':
            if distribution == 'MANUAL' and manual_specs and idx < len(manual_specs):
                yaw_rad = math.radians(manual_specs[idx].get("yaw_deg", 0.0))
                cap_dir = (math.cos(yaw_rad) * u_axis + math.sin(yaw_rad) * v_axis).normalized()
            else:
                cap_dir = capsule_axis
            loc_y = (cap_dir - norm_z * cap_dir.dot(norm_z)).normalized()
            loc_x = loc_y.cross(norm_z).normalized()
            rot_mat = Matrix((loc_x, loc_y, norm_z)).transposed()
            pin_rotations.append(rot_mat.to_euler())
        else:
            ref_up = Vector((0, 0, 1)) if abs(norm_z.z) < 0.9 else Vector((0, 1, 0))
            loc_y = norm_z.cross(ref_up).normalized()
            loc_x = loc_y.cross(norm_z).normalized()
            rot_mat = Matrix((loc_x, loc_y, norm_z)).transposed()
            pin_rotations.append(rot_mat.to_euler())

    return {
        "positions": positions,
        "major_axis": major_axis,
        "minor_axis": minor_axis,
        "span_major_mm": span_major_mm,
        "span_minor_mm": span_minor_mm,
        "min_pitch_mm": min_pitch_mm,
        "pitch_limit_mm": pitch_limit_mm,
        "edge_limit_mm": edge_limit_mm,
        "max_safe_lateral_mm": max_safe_lateral_mm,
        "adjusted_capsule_length_mm": adjusted_cap_len_mm,
        "capsule_was_adjusted": capsule_was_adjusted,
        "manual_eval_results": manual_eval_results,
        "pin_rotations": pin_rotations,
    }


def compute_connector_positions(
    target_mesh: bpy.types.Mesh,
    matrix_world: Matrix,
    plane_origin: Vector,
    plane_normal: Vector,
    distribution: str = 'CENTER',
    edge_margin_mm: float = 3.0,
    unit_scale: float = 1000.0,
) -> List[Vector]:
    """Calcula os pontos 3D na interface do corte para os encaixes (retrocompatibilidade)."""
    layout = compute_connector_layout(
        target_mesh=target_mesh,
        matrix_world=matrix_world,
        plane_origin=plane_origin,
        plane_normal=plane_normal,
        distribution=distribution,
        edge_margin_mm=edge_margin_mm,
        unit_scale=unit_scale,
    )
    return layout["positions"]


def validate_connectors(
    positions: List[Vector],
    diameter_mm: float,
    clearance_per_side_mm: float,
    unit_scale: float = 1000.0,
    connector_type: str = 'CYLINDER',
    capsule_length_mm: float = 0.0,
    obj_female: Optional[bpy.types.Object] = None,
    normal: Optional[Vector] = None,
    length_mm: float = 0.0,
    end_clearance_mm: float = 0.0,
    pin_rotations: Optional[List[Euler]] = None,
):
    """Valida distâncias entre encaixes e espessura de parede remanescente na peça receptora."""
    eff_length = capsule_length_mm if (connector_type == 'CAPSULE' and capsule_length_mm > diameter_mm) else diameter_mm
    min_dist_bu = (eff_length + 2.0 * clearance_per_side_mm) / unit_scale

    for i in range(len(positions)):
        for j in range(i + 1, len(positions)):
            if connector_type == 'CAPSULE' and pin_rotations:
                half = max(0.0, capsule_length_mm - diameter_mm) / (2.0 * unit_scale)
                yi = pin_rotations[i].to_matrix() @ Vector((0, 1, 0))
                yj = pin_rotations[j].to_matrix() @ Vector((0, 1, 0))
                # mathutils computes closest points on infinite lines; use a
                # shared 2D frame instead for closed line segment distance.
                z = pin_rotations[i].to_matrix() @ Vector((0, 0, 1))
                x = yi.cross(z).normalized()
                project = lambda p: (p.dot(x), p.dot(yi))
                dist_sq = segment_distance_sq(
                    project(positions[i]-yi*half), project(positions[i]+yi*half),
                    project(positions[j]-yj*half), project(positions[j]+yj*half))
                if dist_sq >= ((diameter_mm+2*clearance_per_side_mm)/unit_scale)**2:
                    continue
                raise ConnectorValidationError("Sobreposição entre encaixes detectada.")
            dist = (positions[i] - positions[j]).length
            if dist < min_dist_bu:
                dist_mm = dist * unit_scale
                req_mm = eff_length + 2.0 * clearance_per_side_mm
                raise ConnectorValidationError(
                    localized_format('audit.dynamic.3', v0=dist_mm, v1=req_mm)
                )

    # Validação de espessura de parede da peça receptora (Critério C5)
    if obj_female is not None and normal is not None and length_mm > 0.0:
        req_depth_bu = (length_mm + end_clearance_mm) / unit_scale
        cavity_r_bu = ((diameter_mm / 2.0) + clearance_per_side_mm) / unit_scale
        ok, avail = check_receiving_wall_thickness(
            obj_female,
            positions,
            normal,
            req_depth_bu,
            cavity_radius_bu=cavity_r_bu,
        )
        if not ok:
            avail_mm = avail * unit_scale
            tot_depth_mm = length_mm + end_clearance_mm
            if avail <= 1e-6:
                raise ConnectorValidationError(
                    "Parede receptora inválida ou ausente: a cavidade não encontra corpo sólido suficiente "
                    "na direção de inserção. Verifique a orientação ou integridade da peça receptora."
                )
            else:
                raise ConnectorValidationError(
                    localized_format('audit.dynamic.4', v0=tot_depth_mm, v1=avail_mm)
                )



def determine_connector_material(
    obj: bpy.types.Object,
    positions: List[Vector],
    connector_radius_bu: float,
    plane_normal: Vector,
) -> Optional[bpy.types.Material]:
    """Determina o material a ser atribuído aos pinos conforme a regra C06.
    
    1. Verifica o material na área real de ligação dos pinos no modelo (world space).
       Se todos os pontos de contato compartilham um único material, usa esse material.
    2. Se houver múltiplos materiais no contato ou ambiguidade, calcula o material
       predominante da peça por soma de área das faces em World Space.
    3. Em caso de empate, usa o menor índice de material estável.
    """
    if not obj or not obj.data or not getattr(obj.data, "materials", None):
        return None

    valid_mats = [m for m in obj.data.materials if m is not None]
    if not valid_mats:
        return None
    if len(valid_mats) == 1:
        return valid_mats[0]

    mw = obj.matrix_world
    mesh = obj.data

    # 1. Amostragem local nos pontos de ligação dos pinos
    local_mats = set()
    r_sq = (connector_radius_bu * 1.5) ** 2

    for poly in mesh.polygons:
        poly_center_world = mw @ poly.center
        if any((poly_center_world - pos).length_squared <= r_sq for pos in positions):
            mat_idx = poly.material_index
            if 0 <= mat_idx < len(mesh.materials):
                m = mesh.materials[mat_idx]
                if m:
                    local_mats.add(m)

    if len(local_mats) == 1:
        return next(iter(local_mats))

    # 2. Fallback C06: Material predominante por área total das faces em World Space
    mat_areas = {}
    for poly in mesh.polygons:
        mat_idx = poly.material_index
        if 0 <= mat_idx < len(mesh.materials):
            m = mesh.materials[mat_idx]
            if m:
                verts_w = [mw @ mesh.vertices[vi].co for vi in poly.vertices]
                poly_area = 0.0
                v0 = verts_w[0]
                for i in range(1, len(verts_w) - 1):
                    v1 = verts_w[i]
                    v2 = verts_w[i + 1]
                    poly_area += ((v1 - v0).cross(v2 - v0)).length * 0.5
                mat_areas[m] = mat_areas.get(m, 0.0) + poly_area

    if not mat_areas:
        return valid_mats[0]

    sorted_mats = sorted(
        mat_areas.keys(),
        key=lambda m: (-mat_areas[m], list(mesh.materials).index(m))
    )
    return sorted_mats[0]


def apply_connectors_boolean(
    obj_male: bpy.types.Object,
    obj_female: bpy.types.Object,
    plane_normal: Vector,
    positions: List[Vector],
    connector_type: str,
    diameter_mm: float,
    length_mm: float,
    chamfer_mm: float,
    clearance_side_mm: float,
    end_clearance_mm: float,
    unit_scale: float = 1000.0,
    capsule_length_mm: float = 0.0,
    major_axis: Optional[Vector] = None,
    pin_rotations: Optional[List[Euler]] = None,
    boolean_solver: str = 'EXACT',
):
    """Executa as operações booleanas para unir os machos e subtrair as cavidades de forma transacional."""
    norm = plane_normal.normalized()
    solvers={item.identifier for item in bpy.types.BooleanModifier.bl_rna.properties['solver'].enum_items}
    solver=boolean_solver if boolean_solver in solvers else 'EXACT'

    # Validação prévia de espessura de parede da peça receptora
    validate_connectors(
        positions=positions,
        diameter_mm=diameter_mm,
        clearance_per_side_mm=clearance_side_mm,
        unit_scale=unit_scale,
        connector_type=connector_type,
        capsule_length_mm=capsule_length_mm,
        obj_female=obj_female,
        normal=norm,
        length_mm=length_mm,
        end_clearance_mm=end_clearance_mm,
        pin_rotations=pin_rotations,
    )

    # Determina o eixo maior (direção de alinhamento das cápsulas no plano de corte)
    if major_axis is None:
        if len(positions) >= 2:
            delta = positions[1] - positions[0]
            delta_proj = delta - norm * delta.dot(norm)
            if delta_proj.length > 1e-6:
                major_axis = delta_proj.normalized()
        if major_axis is None:
            ref_up = Vector((0, 0, 1)) if abs(norm.z) < 0.9 else Vector((0, 1, 0))
            major_axis = norm.cross(ref_up).normalized()

    # Constrói sistema ortonormal estável: local_z = norm, local_y = major_axis, local_x = local_y x local_z
    local_z = norm.normalized()
    local_y = (major_axis - local_z * major_axis.dot(local_z)).normalized()
    local_x = local_y.cross(local_z).normalized()
    rot_mat = Matrix((local_x, local_y, local_z)).transposed()
    pin_rot = rot_mat.to_euler()

    cutters_to_clean = []
    modifiers_male_added = []
    modifiers_female_added = []

    temp_col = obj_male.users_collection[0] if obj_male.users_collection else bpy.context.scene.collection

    diam_bu = diameter_mm / unit_scale
    len_bu = length_mm / unit_scale
    chamf_bu = chamfer_mm / unit_scale
    clear_side_bu = clearance_side_mm / unit_scale
    clear_end_bu = end_clearance_mm / unit_scale
    cap_len_bu = (capsule_length_mm / unit_scale) if capsule_length_mm > 0 else 0.0

    try:
        # 1. Cria pinos para obj_male com material determinado individualmente por pino (C16 / C17 / V18)
        for idx, pos in enumerate(positions):
            chosen_mat_pin = determine_connector_material(
                obj_male,
                positions=[pos],
                connector_radius_bu=diam_bu / 2.0,
                plane_normal=norm,
            )
            pin_mesh = create_pin_mesh_data(
                name=f"temp_pin_{idx}",
                connector_type=connector_type,
                diameter=diam_bu,
                length=len_bu,
                chamfer=chamf_bu,
                is_cavity=False,
                capsule_length=cap_len_bu,
            )
            pin_mesh.materials.clear()
            if chosen_mat_pin:
                for mat in obj_male.data.materials:
                    pin_mesh.materials.append(mat)
                if chosen_mat_pin not in list(pin_mesh.materials):
                    pin_mesh.materials.append(chosen_mat_pin)
                slot_idx = list(pin_mesh.materials).index(chosen_mat_pin)
                for p in pin_mesh.polygons:
                    p.material_index = slot_idx
            else:
                for mat in obj_male.data.materials:
                    pin_mesh.materials.append(mat)

            pin_obj = bpy.data.objects.new(f"temp_pin_{idx}", pin_mesh)
            pin_obj.location = pos
            cur_rot = pin_rotations[idx] if (pin_rotations and idx < len(pin_rotations)) else pin_rot
            pin_obj.rotation_euler = cur_rot
            temp_col.objects.link(pin_obj)
            cutters_to_clean.append(pin_obj)

            mod_name = f"Pin_Union_{idx}"
            mod_union = obj_male.modifiers.new(name=mod_name, type='BOOLEAN')
            mod_union.operation = 'UNION'
            mod_union.solver = solver
            if hasattr(mod_union, "material_mode"):
                try:
                    mod_union.material_mode = 'TRANSFER'
                except Exception:
                    pass
            mod_union.object = pin_obj
            modifiers_male_added.append(mod_name)

        # 2. Cria cavidades para obj_female com material correspondente por cavidade
        for idx, pos in enumerate(positions):
            chosen_mat_cav = determine_connector_material(
                obj_female,
                positions=[pos],
                connector_radius_bu=(diam_bu / 2.0) + clear_side_bu,
                plane_normal=-norm,
            )
            cavity_mesh = create_pin_mesh_data(
                name=f"temp_cavity_{idx}",
                connector_type=connector_type,
                diameter=diam_bu,
                length=len_bu,
                chamfer=0.0,
                is_cavity=True,
                clearance_side=clear_side_bu,
                clearance_end=clear_end_bu,
                capsule_length=cap_len_bu,
            )
            cavity_mesh.materials.clear()
            if chosen_mat_cav:
                for mat in obj_female.data.materials:
                    cavity_mesh.materials.append(mat)
                if chosen_mat_cav not in list(cavity_mesh.materials):
                    cavity_mesh.materials.append(chosen_mat_cav)
                slot_idx = list(cavity_mesh.materials).index(chosen_mat_cav)
                for p in cavity_mesh.polygons:
                    p.material_index = slot_idx
            else:
                for mat in obj_female.data.materials:
                    cavity_mesh.materials.append(mat)

            cavity_obj = bpy.data.objects.new(f"temp_cavity_{idx}", cavity_mesh)
            cavity_obj.location = pos
            cur_rot = pin_rotations[idx] if (pin_rotations and idx < len(pin_rotations)) else pin_rot
            cavity_obj.rotation_euler = cur_rot
            temp_col.objects.link(cavity_obj)
            cutters_to_clean.append(cavity_obj)

            mod_name = f"Cavity_Diff_{idx}"
            mod_diff = obj_female.modifiers.new(name=mod_name, type='BOOLEAN')
            mod_diff.operation = 'DIFFERENCE'
            mod_diff.solver = solver
            if hasattr(mod_diff, "material_mode"):
                try:
                    mod_diff.material_mode = 'TRANSFER'
                except Exception:
                    pass
            mod_diff.object = cavity_obj
            modifiers_female_added.append(mod_name)

        def discard_mesh(mesh):
            if mesh and mesh.users == 0:
                bpy.data.meshes.remove(mesh, do_unlink=True)

        def evaluate_candidate(solver_id):
            """Evaluate both isolated Boolean results and accept only printable solids."""
            for name in modifiers_male_added:
                modifier = obj_male.modifiers.get(name)
                if modifier:
                    modifier.solver = solver_id
            for name in modifiers_female_added:
                modifier = obj_female.modifiers.get(name)
                if modifier:
                    modifier.solver = solver_id

            bpy.context.view_layer.update()
            depsgraph = bpy.context.evaluated_depsgraph_get()
            eval_male = obj_male.evaluated_get(depsgraph)
            eval_female = obj_female.evaluated_get(depsgraph)
            candidate_male = candidate_female = None
            try:
                mesh_male = eval_male.to_mesh()
                mesh_female = eval_female.to_mesh()
                if not mesh_male.polygons or not mesh_female.polygons:
                    raise RuntimeError("Connector Boolean generated an empty result.")
                candidate_male = mesh_male.copy()
                candidate_female = mesh_female.copy()

                # Remove only roundoff slivers when the existing bounded cleanup
                # proves that it preserves volume and bounds. A refused cleanup
                # leaves the candidate untouched for strict validation below.
                from .diagnostic import sanitize_mesh_micro_degeneracies, validate_bmesh_mesh_geometry
                for mesh in (candidate_male, candidate_female):
                    bm_san = bmesh.new()
                    try:
                        bm_san.from_mesh(mesh)
                        if sanitize_mesh_micro_degeneracies(bm_san, scale_to_mm=unit_scale):
                            bm_san.to_mesh(mesh)
                            mesh.update()
                    finally:
                        bm_san.free()

                failures = []
                for label, mesh in (("Part A", candidate_male), ("Part B", candidate_female)):
                    bm_check = bmesh.new()
                    try:
                        bm_check.from_mesh(mesh)
                        bm_check.normal_update()
                        report = validate_bmesh_mesh_geometry(bm_check, scale_to_mm=unit_scale)
                        volume = abs(bm_check.calc_volume(signed=True)) * (unit_scale ** 3)
                        if (not bm_check.faces or not report['is_valid'] or
                                not report['is_manifold'] or not math.isfinite(volume) or volume <= 1e-9):
                            failures.append(
                                f"{label}: valid={report['is_valid']}, manifold={report['is_manifold']}, "
                                f"degenerate_faces={len(report['degenerate_faces'])}, "
                                f"non_manifold_edges={len(report['non_manifold_edges'])}, volume_mm3={volume:.9g}"
                            )
                    finally:
                        bm_check.free()
                if failures:
                    raise RuntimeError("Invalid connector Boolean candidate: " + "; ".join(failures))
                result = (candidate_male, candidate_female)
                candidate_male = candidate_female = None
                return result
            finally:
                eval_male.to_mesh_clear()
                eval_female.to_mesh_clear()
                discard_mesh(candidate_male)
                discard_mesh(candidate_female)

        selected_solver = solver
        try:
            final_male, final_female = evaluate_candidate(solver)
        except Exception as exact_error:
            # Retry only the invalid, isolated Boolean result. The source meshes,
            # pin dimensions, and clearances remain unchanged. Publish nothing
            # unless both MANIFOLD outputs pass the same strict solid checks.
            if solver != 'EXACT' or 'MANIFOLD' not in solvers:
                raise
            try:
                final_male, final_female = evaluate_candidate('MANIFOLD')
                selected_solver = 'MANIFOLD'
            except Exception as retry_error:
                raise RuntimeError(
                    localized_format('audit.dynamic.6', v0=exact_error, v1=retry_error)
                ) from retry_error

        old_mesh_male = obj_male.data
        old_mesh_female = obj_female.data
        published = False
        try:
            obj_male.data = final_male
            obj_female.data = final_female
            published = True
        finally:
            if not published:
                discard_mesh(final_male)
                discard_mesh(final_female)

        # Remove slots de material vazios
        for obj in (obj_male, obj_female):
            empty_slots = [i for i, m in enumerate(obj.data.materials) if m is None]
            for i in reversed(empty_slots):
                obj.data.materials.pop(index=i)

        if old_mesh_male and old_mesh_male.users == 0:
            bpy.data.meshes.remove(old_mesh_male, do_unlink=True)
        if old_mesh_female and old_mesh_female.users == 0:
            bpy.data.meshes.remove(old_mesh_female, do_unlink=True)

        # Useful to callers and regression audits: indicates whether an EXACT
        # result required the validated fallback. Existing callers may ignore it.
        return selected_solver

    finally:
        # Garante remoção dos modificadores adicionados (sem tocar nos modificadores do usuário)
        for mod_name in modifiers_male_added:
            mod = obj_male.modifiers.get(mod_name)
            if mod:
                obj_male.modifiers.remove(mod)

        for mod_name in modifiers_female_added:
            mod = obj_female.modifiers.get(mod_name)
            if mod:
                obj_female.modifiers.remove(mod)

        # Limpa objetos e malhas auxiliares de corte
        for cutter in cutters_to_clean:
            c_mesh = cutter.data
            if cutter.name in temp_col.objects:
                temp_col.objects.unlink(cutter)
            if cutter.name in bpy.data.objects:
                bpy.data.objects.remove(cutter, do_unlink=True)
            if c_mesh and c_mesh.users == 0:
                bpy.data.meshes.remove(c_mesh, do_unlink=True)
