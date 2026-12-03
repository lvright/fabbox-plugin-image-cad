"""
把线框分析转换成保守的参数化特征图。

只转换闭合轮廓与被包含的圆，不臆造尺寸：未提供 mm/像素标定时结果标记为未标定，
不得用作制造模型。

在原始转换之上补了两类真实缺陷修复：

* 圆校验：``cv2.HoughCircles`` 会对长尺寸线/引线起反应，箭头与线段交点会投票出不存在的圆，
落在零件轮廓内就形成假孔。因此每个候选圆都要通过几何与像素证据校验：半径界限为
``2 px <= r <= 0.45 * min(轮廓 bbox 宽, 高)``；在 analyze.py 写出的同坐标 Canny 边缘图上
采样圆周并要求最低命中率，由少量交叉线拼出的圆会被拒绝；同心圆默认保留通孔径（小半径），
去掉更大的沉孔轮廓，而不是输出两个孔。
* 多视图厚度：单张俯视图无法恢复厚度。可选的侧视图（同一 analysis.json 的另一个视图，
或通过 ``sideAnalysis`` 指定的另一份 analysis.json）用自身轮廓像素宽度对已知 mm 宽度标定，
其像素高度即拉伸厚度；显式的 ``thickness``/``thicknessMm`` 始终优先。

向后兼容：所有新增请求字段都是可选的；不传时保持原行为（拉伸 + 孔，默认厚度 3 mm）
"""
import json
import math
import os
import sys

RESULT = 'IMAGE_CAD_SKETCH_FEATURES_RESULT '

# 圆校验阈值（像素单位；可用 request 里的 circleValidation 覆盖）
MIN_RADIUS_PX = 2.0
MAX_RADIUS_FRACTION = 0.45          # 半径上限 = 轮廓短边 * 0.45
MIN_EDGE_SUPPORT = 0.6              # 圆周采样命中率下限
EDGE_SUPPORT_TOLERANCE_PX = 2       # 边缘搜索半径（容忍 Hough 圆心/半径取整误差）
EDGE_SUPPORT_SAMPLES = 72           # 圆周采样点数
CONCENTRIC_TOL_FRACTION = 0.25      # 同心判定：圆心距 <= max(4 px, 0.25 * 大半径)
CONCENTRIC_TOL_MIN_PX = 4.0
DEFAULT_THICKNESS_MM = 3.0


def emit(payload):
    print(RESULT + json.dumps(payload, ensure_ascii=False))


def polygon_area(points):
    area = 0.0
    for index, point in enumerate(points):
        nxt = points[(index + 1) % len(points)]
        area += point[0] * nxt[1] - nxt[0] * point[1]
    return abs(area) / 2.0


def polygon_bbox(points):
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def point_in_polygon(x, y, points):
    inside = False
    j = len(points) - 1
    for i in range(len(points)):
        xi, yi = points[i]
        xj, yj = points[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi):
            inside = not inside
        j = i
    return inside


def numeric(value):
    """
    尽力转成有限浮点数；缺失或非法返回 None（不把 0 当作缺失）
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def rounding_options(request):
    """
    允许调用方在不破坏默认值的前提下调整圆校验参数
    """
    override = request.get('circleValidation') if isinstance(request.get('circleValidation'), dict) else {}
    min_radius = numeric(override.get('minRadiusPx'))
    max_fraction = numeric(override.get('maxRadiusFraction'))
    min_support = numeric(override.get('minEdgeSupport'))
    return {
        'min_radius_px': MIN_RADIUS_PX if min_radius is None else max(0.0, min_radius),
        'max_radius_fraction': MAX_RADIUS_FRACTION if max_fraction is None else max(0.0, min(max_fraction, 1.0)),
        'min_edge_support': MIN_EDGE_SUPPORT if min_support is None else max(0.0, min(min_support, 1.0)),
        'concentric_policy': str(request.get('concentricPolicy') or 'through'),
    }


# 圆周边缘支撑：用 analyze.py 的 view-*-canny.png（与坐标同尺度）做像素级验证
def load_edge_map(analysis_path, view, request):
    """
    读取视图的 Canny 边缘图；失败返回 None
    """
    candidates = []
    explicit = request.get('edgeMap')
    if explicit:
        candidates.append(explicit if os.path.isabs(explicit) else os.path.join(os.path.dirname(analysis_path), explicit))
    relative = view.get('canny')
    if relative:
        candidates.append(relative if os.path.isabs(relative) else os.path.join(os.path.dirname(analysis_path), relative))
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            import cv2
        except Exception:
            return None
        edge_map = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        if edge_map is not None:
            return edge_map
    return None


def circle_edge_support(edge_map, cx, cy, radius):
    """
    容差内命中边缘像素的圆周采样点占比
    """
    if edge_map is None:
        return None
    height, width = edge_map.shape[:2]
    tolerance = EDGE_SUPPORT_TOLERANCE_PX
    hits = 0
    total = 0
    for index in range(EDGE_SUPPORT_SAMPLES):
        angle = 2.0 * math.pi * index / EDGE_SUPPORT_SAMPLES
        x = int(round(cx + radius * math.cos(angle)))
        y = int(round(cy + radius * math.sin(angle)))
        if x < 0 or y < 0 or x >= width or y >= height:
            continue
        total += 1
        window = edge_map[max(0, y - tolerance):y + tolerance + 1, max(0, x - tolerance):x + tolerance + 1]
        if window.size and int(window.max()) > 0:
            hits += 1
    return round(hits / total, 4) if total else 0.0


# 圆校验：半径/边缘支撑/同心去重；返回保留的圆与完整过滤诊断
def validate_circles(view, analysis_path, points, bbox, request, warnings):
    x0, y0, x1, y1 = bbox
    px_width = max(1.0, x1 - x0)
    px_height = max(1.0, y1 - y0)
    options = rounding_options(request)
    max_radius_px = options['max_radius_fraction'] * min(px_width, px_height)
    edge_map = load_edge_map(analysis_path, view, request)
    if edge_map is None:
        warnings.append('未找到 Canny 边缘图（view-*-canny.png）：跳过圆周边缘支撑校验，假圆过滤能力下降；请用当前 analyze.py 重新分析。')

    raw_circles = view.get('circles') or []
    dropped = []
    candidates = []
    inside_profile = 0
    for circle in raw_circles:
        cx = numeric(circle.get('cx'))
        cy = numeric(circle.get('cy'))
        radius = numeric(circle.get('r'))
        if cx is None or cy is None or radius is None:
            continue
        item = {
            'cx': round(cx, 2), 'cy': round(cy, 2), 'r': round(radius, 2),
            'edgeSupport': circle_edge_support(edge_map, cx, cy, radius),
        }
        reason = None
        if not (x0 < cx < x1 and y0 < cy < y1):
            reason = 'outside_profile_bbox'
        elif not point_in_polygon(cx, cy, points):
            reason = 'outside_profile'
        if reason is None:
            inside_profile += 1
        if reason is None and radius < options['min_radius_px']:
            reason = 'radius_too_small'
        if reason is None and radius > max_radius_px:
            reason = 'radius_too_large'
        if reason is None and item['edgeSupport'] is not None and item['edgeSupport'] < options['min_edge_support']:
            reason = 'weak_edge_support'
        if reason is None:
            candidates.append(item)
        else:
            item['reason'] = reason
            dropped.append(item)

    # 同心去重：默认保留小半径（通孔径），丢弃更大的沉头/外圆轮廓。
    clusters = []
    for candidate in sorted(candidates, key=lambda entry: (entry['cx'], entry['cy'], entry['r'])):
        for cluster in clusters:
            reference = cluster[0]
            tolerance = max(CONCENTRIC_TOL_MIN_PX, CONCENTRIC_TOL_FRACTION * max(reference['r'], candidate['r']))
            if math.hypot(candidate['cx'] - reference['cx'], candidate['cy'] - reference['cy']) <= tolerance:
                cluster.append(candidate)
                break
        else:
            clusters.append([candidate])
    kept = []
    policy = options['concentric_policy']
    for cluster in clusters:
        by_radius = sorted(cluster, key=lambda entry: entry['r'])
        if policy == 'keep':
            kept.extend(by_radius)
            continue
        keeper = by_radius[-1] if policy == 'largest' else by_radius[0]
        kept.append(keeper)
        for other in cluster:
            if other is keeper:
                continue
            duplicate = dict(other)
            duplicate['reason'] = 'concentric_duplicate'
            duplicate['keptRadiusPx'] = keeper['r']
            dropped.append(duplicate)
    kept.sort(key=lambda entry: (entry['cx'], entry['cy']))

    diagnostics = {
        'inputCircles': len(raw_circles),
        'insideProfileCircles': inside_profile,
        'kept': len(kept),
        'keptCircles': [dict(entry) for entry in kept],
        'dropped': dropped,
        'edgeChecked': edge_map is not None,
        'thresholds': {
            'minRadiusPx': round(options['min_radius_px'], 3),
            'maxRadiusPx': round(max_radius_px, 2),
            'minEdgeSupport': round(options['min_edge_support'], 3),
            'edgeSupportSamples': EDGE_SUPPORT_SAMPLES,
            'edgeSupportTolerancePx': EDGE_SUPPORT_TOLERANCE_PX,
            'concentricTolFraction': CONCENTRIC_TOL_FRACTION,
            'concentricPolicy': policy,
        },
    }
    return kept, diagnostics


# 多视图厚度：侧视图轮廓像素高度 × 侧视图自身比例（由已知 mm 宽度校准）
def pick_side_contour(view, warnings):
    view_width = numeric(view.get('width')) or 0.0
    view_height = numeric(view.get('height')) or 0.0
    contours = [item for item in (view.get('contours') or []) if len(item.get('points') or []) >= 3]
    candidates = []
    for contour in contours:
        points = contour['points']
        try:
            x0, y0, x1, y1 = polygon_bbox(points)
        except (TypeError, ValueError):
            continue
        if x1 - x0 <= 1 or y1 - y0 <= 1:
            continue
        area = polygon_area(points)
        if area < view_width * view_height * 0.0002:
            continue
        candidates.append((area, points, (x0, y0, x1, y1)))
    if not candidates:
        warnings.append('侧视图中没有可用的闭合轮廓，无法推断厚度。')
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    area, points, bbox = candidates[0]
    x0, y0, x1, y1 = bbox
    return {
        'points': points,
        'bbox': [round(value, 2) for value in bbox],
        'pxWidth': round(max(1.0, x1 - x0), 2),
        'pxHeight': round(max(1.0, y1 - y0), 2),
        'area': round(area, 2),
    }


def infer_side_thickness(side_view, side_meta, main_px, main_calibration, request, warnings):
    """
    返回 (推断结果 dict 或 None, 失败原因)
    """
    calibrated, mm_per_px, width_mm, height_mm = main_calibration
    if not calibrated:
        warnings.append('主视图未做毫米校准，无法用侧视图推断厚度（需要 widthMm/heightMm/mmPerPixel）。')
        return None, 'main_view_uncalibrated'
    contour = pick_side_contour(side_view, warnings)
    if not contour:
        return None, 'side_view_has_no_contour'
    px_width = contour['pxWidth']
    px_height = contour['pxHeight']
    main_px_width, main_px_height = main_px
    side_mm_per_px = None
    basis = ''
    known_width = numeric(request.get('sideKnownWidthMm'))
    if known_width is not None and known_width > 0:
        side_mm_per_px = known_width / px_width
        basis = 'sideKnownWidthMm'
    if side_mm_per_px is None:
        tolerance_w = max(2.0, main_px_width * 0.02)
        tolerance_h = max(2.0, main_px_height * 0.02)
        if width_mm and abs(px_width - main_px_width) <= tolerance_w:
            side_mm_per_px = float(width_mm) / px_width
            basis = 'sideWidthMatchesProfileWidth'
        elif height_mm and abs(px_width - main_px_height) <= tolerance_h:
            side_mm_per_px = float(height_mm) / px_width
            basis = 'sideWidthMatchesProfileHeight'
        else:
            # 同一张图纸上两个视图同比例是工程图惯例，作为最后兜底。
            side_mm_per_px = mm_per_px
            basis = 'sameDrawingScale'
    thickness = px_height * side_mm_per_px
    if thickness <= 0:
        warnings.append('侧视图推断出的厚度 <= 0，已忽略。')
        return None, 'invalid_side_thickness'
    if width_mm and height_mm and thickness > min(float(width_mm), float(height_mm)):
        warnings.append('侧视图推断厚度 ' + str(round(thickness, 3)) + ' mm 大于零件短边，疑似视图比例/轮廓错误，已忽略。')
        return None, 'side_thickness_larger_than_profile'
    inference = {
        'value': round(thickness, 3),
        'basis': basis,
        'sideMmPerPixel': round(side_mm_per_px, 6),
        'thicknessPx': contour['pxHeight'],
        'sidePxWidth': contour['pxWidth'],
        'sidePxHeight': contour['pxHeight'],
        'sideContourBBoxPx': contour['bbox'],
        'sideViewIndex': side_meta.get('viewIndex'),
        'sideViewImage': side_meta.get('image'),
        'sideAnalysis': side_meta.get('analysis'),
    }
    return inference, None


def resolve_side_view(data, analysis_path, request, warnings, main_view_index=0):
    """
    解析可选侧视图：可来自当前 analysis.json 的另一个视图，或另一份 analysis.json
    """
    side_analysis = request.get('sideAnalysis')
    side_view_index = numeric(request.get('sideViewIndex'))
    same_analysis = side_analysis and os.path.abspath(side_analysis if os.path.isabs(side_analysis) else os.path.join(os.path.dirname(analysis_path), side_analysis)) == os.path.abspath(analysis_path)
    if same_analysis and (side_view_index is None or int(side_view_index) == int(main_view_index)):
        warnings.append('sideAnalysis 与主分析指向同一份 analysis.json 的同一个视图，无法作为侧视图；需要另一个视图或另一份 analysis.json。')
        return None, None
    if side_analysis:
        if not os.path.isabs(side_analysis):
            side_analysis = os.path.join(os.path.dirname(analysis_path), side_analysis)
        if not os.path.isfile(side_analysis):
            warnings.append('sideAnalysis 指定的 analysis.json 不存在：' + str(side_analysis))
            return None, None
        try:
            side_data = json.load(open(side_analysis, 'r', encoding='utf-8'))
        except Exception as error:
            warnings.append('sideAnalysis 读取失败：' + str(error))
            return None, None
        side_views = side_data.get('views') or []
        index = int(side_view_index) if side_view_index is not None else 0
        if not side_views or index < 0 or index >= len(side_views):
            warnings.append('sideAnalysis 中没有 sideViewIndex=' + str(index) + ' 的视图。')
            return None, None
        view = side_views[index]
        view['view_index'] = index
        return view, {'viewIndex': index, 'image': view.get('image'), 'analysis': os.path.basename(side_analysis), 'analysisPath': side_analysis}
    if side_view_index is not None:
        views = data.get('views') or []
        index = int(side_view_index)
        if index < 0 or index >= len(views):
            warnings.append('sideViewIndex=' + str(index) + ' 超出 views 范围（共 ' + str(len(views)) + ' 个）。')
            return None, None
        if index == int(main_view_index):
            warnings.append('sideViewIndex 不能等于主视图 viewIndex=' + str(index) + '；多视图厚度需要另一个视图。')
            return None, None
        view = views[index]
        view['view_index'] = index
        return view, {'viewIndex': index, 'image': view.get('image'), 'analysis': os.path.basename(analysis_path), 'analysisPath': analysis_path}
    return None, None


def main():
    request = json.load(open(sys.argv[1], 'r', encoding='utf-8'))
    analysis_path = request['analysis']
    out_dir = request.get('outDir') or os.path.dirname(analysis_path)
    os.makedirs(out_dir, exist_ok=True)
    data = json.load(open(analysis_path, 'r', encoding='utf-8'))
    views = data.get('views') or []
    if not views:
        emit({'ok': False, 'error': 'analysis.json 没有 views'})
        return
    view_index = int(request.get('viewIndex', 0) or 0)
    if view_index < 0 or view_index >= len(views):
        emit({'ok': False, 'error': 'viewIndex=' + str(view_index) + ' 超出 views 范围（共 ' + str(len(views)) + ' 个）'})
        return
    image = views[view_index]
    warnings = []
    width, height = float(image.get('width') or 0), float(image.get('height') or 0)
    contours = [item for item in (image.get('contours') or []) if len(item.get('points') or []) >= 3]
    candidates = []
    for contour in contours:
        points = contour['points']
        x0, y0, x1, y1 = polygon_bbox(points)
        if (x1 - x0) * (y1 - y0) > width * height * 0.8 and len(contours) > 1:
            continue
        area = polygon_area(points)
        if area < width * height * 0.0005:
            continue
        candidates.append((area, contour, (x0, y0, x1, y1)))
    if not candidates:
        emit({'ok': False, 'error': '没有可用的闭合轮廓'})
        return
    candidates.sort(key=lambda item: item[0], reverse=True)
    area, contour, bbox = candidates[0]
    points = contour['points']
    x0, y0, x1, y1 = bbox
    px_width, px_height = max(1.0, x1 - x0), max(1.0, y1 - y0)

    # 毫米校准（与原逻辑一致，仅把 widthMm/heightMm 保留给厚度推断）
    width_mm = numeric(request.get('widthMm'))
    height_mm = numeric(request.get('heightMm'))
    calibrated = False
    mm_per_px = None
    request_mm_per_px = numeric(request.get('mmPerPixel'))
    if request_mm_per_px and request_mm_per_px > 0:
        mm_per_px = request_mm_per_px
        calibrated = True
    elif width_mm and width_mm > 0:
        mm_per_px = width_mm / px_width
        calibrated = True
    elif height_mm and height_mm > 0:
        mm_per_px = height_mm / px_height
        calibrated = True
    else:
        mm_per_px = 1.0
    width_mm = width_mm if width_mm and width_mm > 0 else None
    height_mm = height_mm if height_mm and height_mm > 0 else None

    # 厚度：显式 > 侧视图推断 > 默认 3 mm
    explicit_thickness = numeric(request.get('thicknessMm'))
    explicit_key = 'thicknessMm'
    if explicit_thickness is None:
        explicit_thickness = numeric(request.get('thickness'))
        explicit_key = 'thickness'
    thickness = DEFAULT_THICKNESS_MM
    thickness_source = 'default'
    side_inference = None
    if explicit_thickness is not None and explicit_thickness > 0:
        thickness = explicit_thickness
        thickness_source = 'explicit'
    else:
        side_view, side_meta = resolve_side_view(data, analysis_path, request, warnings, view_index)
        if side_view is not None:
            side_inference, failure = infer_side_thickness(
                side_view, side_meta, (px_width, px_height), (calibrated, mm_per_px, width_mm, height_mm), request, warnings)
            if side_inference is not None:
                thickness = side_inference['value']
                thickness_source = 'side_view'
            elif failure:
                warnings.append('无法从侧视图推断厚度（' + failure + '），改用默认 ' + str(DEFAULT_THICKNESS_MM) + ' mm。')
        elif request.get('sideViewIndex') is not None or request.get('sideAnalysis'):
            warnings.append('侧视图参数无效，改用默认 ' + str(DEFAULT_THICKNESS_MM) + ' mm。')
        if thickness_source == 'default':
            warnings.append('未提供厚度且没有可用的侧视图：厚度按默认 ' + str(DEFAULT_THICKNESS_MM) + ' mm，必须人工确认。')
    if thickness <= 0:
        warnings.append('thickness=' + str(thickness) + ' 无效，改用默认 ' + str(DEFAULT_THICKNESS_MM) + ' mm。')
        thickness = DEFAULT_THICKNESS_MM
        thickness_source = 'default'

    # 圆校验 → 孔特征
    kept_circles, circle_filter = validate_circles(image, analysis_path, points, bbox, request, warnings)
    holes = []
    for circle in kept_circles:
        cx, cy, radius = float(circle['cx']), float(circle['cy']), float(circle['r'])
        holes.append({
            'op': 'hole', 'diameter': round(radius * 2.0 * mm_per_px, 3),
            'center': [round((cx - x0) * mm_per_px, 3), round((y1 - cy) * mm_per_px, 3)],
            'depth': 0,
        })
    if circle_filter['kept'] != len(holes):
        warnings.append('圆校验诊断与孔数量不一致：kept=' + str(circle_filter['kept']) + '，holes=' + str(len(holes)))

    # 局部坐标：bbox 左下角为原点，Y 向上，单位 mm（未标定时为像素）。
    profile = []
    for point in points:
        profile.append([round((point[0] - x0) * mm_per_px, 3), round((y1 - point[1]) * mm_per_px, 3)])
    part = {
        'id': request.get('partName') or 'part',
        'type': 'extruded_profile',
        'dimensions': {
            'x': round(px_width * mm_per_px, 3),
            'y': round(px_height * mm_per_px, 3),
            'z': round(thickness, 3),
        },
        'features': [{
            'op': 'extrude',
            'profile': profile,
            'height': round(thickness, 3),
            'origin': [0, 0, 0],
        }] + holes,
        'source': {
            'analysis': os.path.basename(analysis_path),
            'image': image.get('image'),
            'contour_area_px': round(area, 2),
            'circle_input': circle_filter['inputCircles'],
            'circle_kept': circle_filter['kept'],
        },
    }
    result = {
        'ok': True,
        'calibrated': calibrated,
        'mmPerPixel': mm_per_px,
        'part': part,
        'thickness': {
            'value': round(thickness, 3),
            'source': thickness_source,
            'explicitKey': explicit_key if thickness_source == 'explicit' else None,
            'sideView': side_inference,
        },
        'circleFilter': circle_filter,
        'warnings': warnings if calibrated else [
            '没有 mmPerPixel/widthMm/heightMm：当前坐标按 1 像素 = 1 mm，禁止用于制造'
        ] + warnings,
        'note': '只把最大闭合轮廓和其内部通过圆校验的圆转换为拉伸体+孔。轮廓语义、隐藏边和尺寸仍需人工审核。',
    }
    open(os.path.join(out_dir, 'features.json'), 'w', encoding='utf-8').write(json.dumps(result, ensure_ascii=False, indent=2))
    emit(result)


if __name__ == '__main__':
    main()
