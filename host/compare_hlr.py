"""
比较生成 STEP 的 几何内核 HLR 投影与源线框
"""
import json
import math
import os
import sys

import cv2
import numpy as np

RESULT = 'IMAGE_CAD_HLR_COMPARE_RESULT '
VIEWS = {
    'front': ((0.0, -1.0, 0.0), (1.0, 0.0, 0.0)),
    'back': ((0.0, 1.0, 0.0), (-1.0, 0.0, 0.0)),
    'top': ((0.0, 0.0, -1.0), (1.0, 0.0, 0.0)),
    'bottom': ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
    'right': ((-1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
    'left': ((1.0, 0.0, 0.0), (0.0, -1.0, 0.0)),
}


def emit(payload):
    print(RESULT + json.dumps(payload, ensure_ascii=False))


def sample_edge(edge):
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Line
    curve = BRepAdaptor_Curve(edge)
    first, last = curve.FirstParameter(), curve.LastParameter()
    if not (math.isfinite(first) and math.isfinite(last)) or last <= first:
        return []
    count = 2 if curve.GetType() == GeomAbs_Line else 48
    points = []
    for index in range(count):
        value = curve.Value(first + (last - first) * (index / float(count - 1)))
        points.append((value.X(), value.Y()))
    return points


def compound_polylines(compound):
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    result = []
    if compound is None or compound.IsNull():
        return result
    explorer = TopExp_Explorer(compound, TopAbs_EDGE)
    while explorer.More():
        try:
            points = sample_edge(TopoDS.Edge_s(explorer.Current()))
            if len(points) >= 2:
                result.append(points)
        except Exception:
            pass
        explorer.Next()
    return result


def project(shape, direction, xdir):
    from OCP.HLRAlgo import HLRAlgo_Projector
    from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    algo = HLRBRep_Algo()
    algo.Add(shape)
    algo.Projector(HLRAlgo_Projector(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(*direction), gp_Dir(*xdir))))
    algo.Update()
    algo.Hide()
    hlr = HLRBRep_HLRToShape(algo)
    visible = []
    for part in (hlr.VCompound(), hlr.OutLineVCompound(), hlr.Rg1LineVCompound()):
        visible.extend(compound_polylines(part))
    return visible


def rasterize(polylines, size=320):
    xs = [point[0] for line in polylines for point in line]
    ys = [point[1] for line in polylines for point in line]
    if not xs:
        return None
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    width, height = max(1e-6, x1 - x0), max(1e-6, y1 - y0)
    scale = (size - 12) / max(width, height)
    image = np.zeros((size, size), dtype=np.uint8)
    for line in polylines:
        points = np.array([[(point[0] - x0) * scale + 6, size - 6 - (point[1] - y0) * scale] for point in line], dtype=np.int32)
        if len(points) >= 2:
            cv2.polylines(image, [points], False, 255, 1)
    return image


def crop_edges(path, size=320, bbox=None):
    image = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if image is None:
        return None
    if bbox:
        x0, y0, x1, y1 = [int(round(value)) for value in bbox]
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(image.shape[1], max(x0 + 1, x1)), min(image.shape[0], max(y0 + 1, y1))
        image = image[y0:y1, x0:x1]
    _, binary = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    ys, xs = np.where(binary > 0)
    if len(xs) == 0:
        return None
    crop = binary[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    return cv2.resize(crop, (size, size), interpolation=cv2.INTER_NEAREST)


def score(source, generated):
    source_mask = source > 0
    generated_mask = generated > 0
    if not source_mask.any() or not generated_mask.any():
        return {'chamfer': 1.0, 'iou': 0.0}
    source_distance = cv2.distanceTransform((~source_mask).astype(np.uint8), cv2.DIST_L2, 3)
    generated_distance = cv2.distanceTransform((~generated_mask).astype(np.uint8), cv2.DIST_L2, 3)
    forward = float(source_distance[generated_mask].mean()) if generated_mask.any() else 1.0
    backward = float(generated_distance[source_mask].mean()) if source_mask.any() else 1.0
    kernel = np.ones((5, 5), np.uint8)
    source_dilated = cv2.dilate(source, kernel) > 0
    generated_dilated = cv2.dilate(generated, kernel) > 0
    intersection = np.logical_and(source_dilated, generated_dilated).sum()
    union = np.logical_or(source_dilated, generated_dilated).sum() or 1
    return {'chamfer': round((forward + backward) / 2.0 / float(source.shape[0]), 4),
            'iou': round(float(intersection) / float(union), 4)}


def transform_variants(image):
    for rotation in (0, 90, 180, 270):
        rotated = image if rotation == 0 else cv2.rotate(image, {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}[rotation])
        yield rotation, False, rotated
        yield rotation, True, cv2.flip(rotated, 1)


def difference_regions(source, generated):
    kernel = np.ones((5, 5), np.uint8)
    source_dilated = cv2.dilate(source, kernel) > 0
    generated_dilated = cv2.dilate(generated, kernel) > 0
    missing = np.zeros_like(source)
    extra = np.zeros_like(source)
    missing[np.logical_and(source > 0, ~generated_dilated)] = 255
    extra[np.logical_and(generated > 0, ~source_dilated)] = 255

    def regions(mask, limit=8):
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        items = []
        for index in range(1, count):
            area = int(stats[index, cv2.CC_STAT_AREA])
            if area < 12:
                continue
            items.append({'x': int(stats[index, cv2.CC_STAT_LEFT]), 'y': int(stats[index, cv2.CC_STAT_TOP]),
                          'w': int(stats[index, cv2.CC_STAT_WIDTH]), 'h': int(stats[index, cv2.CC_STAT_HEIGHT]),
                          'area': area})
        items.sort(key=lambda item: item['area'], reverse=True)
        return items[:limit]
    return regions(missing), regions(extra)


def main():
    request = json.load(open(sys.argv[1], 'r', encoding='utf-8'))
    assembly = request['assembly']
    analysis_path = request.get('analysis')
    out_dir = request.get('outDir') or os.path.dirname(assembly)
    os.makedirs(out_dir, exist_ok=True)
    source_path = None
    if analysis_path:
        analysis_dir = os.path.dirname(analysis_path)
        candidate = os.path.join(analysis_dir, 'view-1-edges.png')
        if os.path.exists(candidate):
            source_path = candidate
    if not source_path:
        emit({'ok': False, 'error': '找不到源线框 edges.png'})
        return
    from OCP.STEPControl import STEPControl_Reader
    reader = STEPControl_Reader()
    if reader.ReadFile(assembly) != 1:
        emit({'ok': False, 'error': 'STEP read failed'})
        return
    reader.TransferRoots()
    shape = reader.OneShape()
    regions = []
    if analysis_path and os.path.exists(analysis_path):
        try:
            analysis_data = json.load(open(analysis_path, 'r', encoding='utf-8'))
            if analysis_data.get('views'):
                regions = analysis_data['views'][0].get('views') or []
        except Exception:
            regions = []
    source_views = []
    for region in regions:
        region_type = region.get('type')
        if region_type in VIEWS:
            source = crop_edges(source_path, bbox=region.get('bbox'))
            if source is not None:
                source_views.append((region_type, source))
    if not source_views:
        source_views = [('unknown', crop_edges(source_path))]
    if source_views[0][1] is None:
        emit({'ok': False, 'error': '源线框为空'})
        return
    rows = []
    best = None
    for source_type, source in source_views:
        views_to_test = [source_type] if source_type in VIEWS else list(VIEWS.keys())
        for view in views_to_test:
            direction, xdir = VIEWS[view]
            polylines = project(shape, direction, xdir)
            generated = rasterize(polylines)
            if generated is None:
                continue
            variant_best = None
            for rotation, mirror, variant in transform_variants(generated):
                metrics = score(source, variant)
                candidate = {'view': view, 'sourceView': source_type, 'rotation': rotation, 'mirror': mirror, **metrics, '_image': variant}
                if variant_best is None or (candidate['chamfer'], -candidate['iou']) < (variant_best['chamfer'], -variant_best['iou']):
                    variant_best = candidate
            row = {key: value for key, value in variant_best.items() if key != '_image'}
            missing, extra = difference_regions(source, variant_best['_image'])
            row['missingRegions'] = missing
            row['extraRegions'] = extra
            rows.append(row)
            if best is None or (row['chamfer'], -row['iou']) < (best['chamfer'], -best['iou']):
                best = row
    if best is None:
        emit({'ok': False, 'error': 'HLR 没有生成任何视图'})
        return
    threshold_chamfer = float(request.get('chamferThreshold') or 0.075)
    threshold_iou = float(request.get('iouThreshold') or 0.42)
    rollback = best['chamfer'] > threshold_chamfer * 2.2 or best['iou'] < threshold_iou * 0.45
    needs_review = best['chamfer'] > threshold_chamfer or best['iou'] < threshold_iou
    result = {
        'ok': True,
        'bestView': best['view'],
        'best': best,
        'views': rows,
        'thresholds': {'chamfer': threshold_chamfer, 'iou': threshold_iou},
        'rollback': rollback,
        'needsReview': needs_review,
        'repairHints': ([
            '最佳匹配需要旋转 %s°' % best.get('rotation') if best.get('rotation') else '视图方向与源图不一致',
            '缺少边缘区域 %d 个，建议检查隐藏边/圆角/孔' % len(best.get('missingRegions') or []),
            '多余边缘区域 %d 个，建议检查视图方向/多余特征' % len(best.get('extraRegions') or []),
        ] if needs_review else ['边缘匹配通过']),
        'note': '边缘比较基于源线框与 HLR 投影的归一化二值图；视图方向和遮挡仍需人工确认。',
    }
    open(os.path.join(out_dir, 'hlr-compare.json'), 'w', encoding='utf-8').write(json.dumps(result, ensure_ascii=False, indent=2))
    emit(result)


if __name__ == '__main__':
    main()
