"""
图片（截图/扫描图纸）→ 3D 的最小确定性链路（fabbox-image-cad 插件）。

定位：单视图板件/线稿的「栅格 → 轮廓 + 孔 → 板厚拉伸」，以及可选的双视图厚度融合。
与 LLM 直接写 CadQuery 不同，几何来自像素轮廓检测，毫米尺寸只来自**显式校准**：

explicit  : mmPerPixel
dpi       : 扫描/截图 DPI → mmPerPixel = 25.4 / dpi
user      : knownMm + knownPx（用户量得的已知长度 / 对应像素长度）
ocr       : OCR 尺寸文字（knownMm 或 dimensionText）+ 对应线长 knownPx

没有校准或没有板厚 → 直接返回 needsReview / 明确错误，**不生成假的毫米几何**，
也不允许声称可制造。照片（无标注、无比例尺）只能走「说明无法保证尺寸」的路线。

协议：argv[1] 是 JSON 请求，stdout 最后一行 `IMAGE_CAD_TO_3D_RESULT {json}`
"""
import json
import math
import os
import sys
import traceback

MARKER = 'IMAGE_CAD_TO_3D_RESULT '
CALIBRATION_SOURCES = ('explicit', 'dpi', 'user', 'ocr')


def emit(payload):
    print(MARKER + json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()


def write_json(path, payload):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=1)
        handle.write('\n')


# 轮廓检测
def detect_contours(image_path, threshold=None):
    """
    线稿轮廓检测：外轮廓取最大闭合轮廓；孔取「近圆」内轮廓，并按圆心/半径去重。

    线条图是描边而不是填充面：一个圆会同时产生外沿和内沿两个轮廓，板件外框也会
    产生外沿/内沿两个矩形轮廓。这里只把「近圆 + 填充率高 + 长宽比接近 1」的内轮廓
    当孔，圆环的两个轮廓合并成一个孔，矩形内沿不会被误当孔
    """
    import cv2
    import numpy as np
    image = cv2.imread(image_path, cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise RuntimeError('图片无法读取（格式不支持或文件损坏）：' + image_path)
    if threshold is not None:
        _, binary = cv2.threshold(image, int(threshold), 255, cv2.THRESH_BINARY_INV)
    else:
        # 线稿图 99% 是白底，Otsu 会把抗锯齿灰边全部判成背景、细线断裂；阈值下限抬到 200。
        otsu_value, _ = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        _, binary = cv2.threshold(image, max(200, int(otsu_value)), 255, cv2.THRESH_BINARY_INV)
    # 闭运算补 1px 抗锯齿断点；噪点交给后面的面积过滤，不用开运算（开运算会蚀掉细线）。
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, hierarchy = cv2.findContours(binary, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    candidates = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < 30:
            continue
        x, y, width, height = cv2.boundingRect(contour)
        perimeter = cv2.arcLength(contour, True)
        circularity = 4.0 * math.pi * area / (perimeter * perimeter) if perimeter > 0 else 0.0
        (cx, cy), radius = cv2.minEnclosingCircle(contour)
        fill_ratio = area / (math.pi * radius * radius) if radius > 0 else 0.0
        candidates.append({
            'contour': contour, 'area': area, 'bbox': (x, y, width, height),
            'cx': float(cx), 'cy': float(cy), 'r': float(radius),
            'circularity': circularity, 'fillRatio': fill_ratio,
        })
    if not candidates:
        return None
    outer = max(candidates, key=lambda item: item['bbox'][2] * item['bbox'][3])
    outer_x, outer_y, outer_w, outer_h = outer['bbox']
    perimeter = cv2.arcLength(outer['contour'], True)
    approx = cv2.approxPolyDP(outer['contour'], max(0.0015 * perimeter, 1.0), True)
    outer_points = [(float(point[0][0]), float(point[0][1])) for point in approx]
    holes_raw = []
    for candidate in candidates:
        if candidate is outer:
            continue
        x, y, width, height = candidate['bbox']
        # 只收外框内部、近圆、填充率高、长宽比接近 1 的轮廓。
        if not (outer_x + 2 <= x and outer_y + 2 <= y and x + width <= outer_x + outer_w - 2 and y + height <= outer_y + outer_h - 2):
            continue
        aspect = max(width, height) / max(1.0, min(width, height))
        if aspect > 1.25 or candidate['circularity'] < 0.6 or candidate['fillRatio'] < 0.8:
            continue
        if width * height > outer_w * outer_h * 0.5:
            continue
        holes_raw.append(candidate)
    # 同一个圆环的内外轮廓合并：圆心接近、半径接近时取平均半径。
    merged = []
    for candidate in sorted(holes_raw, key=lambda item: item['r'], reverse=True):
        owner = None
        for existing in merged:
            distance = math.hypot(candidate['cx'] - existing['cx'], candidate['cy'] - existing['cy'])
            if distance <= max(3.0, existing['r'] * 0.15) and abs(candidate['r'] - existing['r']) <= max(2.0, existing['r'] * 0.2):
                owner = existing
                break
        if owner is None:
            merged.append({'cx': candidate['cx'], 'cy': candidate['cy'], 'r': candidate['r'],
                           'circularity': candidate['circularity']})
        else:
            owner['cx'] = (owner['cx'] + candidate['cx']) / 2.0
            owner['cy'] = (owner['cy'] + candidate['cy']) / 2.0
            owner['r'] = (owner['r'] + candidate['r']) / 2.0
    return {
        'widthPx': int(image.shape[1]),
        'heightPx': int(image.shape[0]),
        'outerPx': outer_points,
        'holes': merged,
    }


# 校准
def resolve_calibration(request, detection, ocr_texts):
    """
    返回 (mm_per_px, source, confidence, notes)；不合法时返回 (None, ...)
    """
    calibration = request.get('calibration') if isinstance(request.get('calibration'), dict) else {}
    mode = str(calibration.get('mode') or '').strip().lower()
    notes = []
    if mode == 'explicit' or calibration.get('mmPerPixel'):
        try:
            value = float(calibration.get('mmPerPixel'))
        except (TypeError, ValueError):
            value = 0.0
        if value > 0:
            return value, 'explicit', 'high', notes
        return None, 'explicit', 'low', ['mmPerPixel 必须是正数']
    if mode == 'dpi' or calibration.get('dpi'):
        try:
            dpi = float(calibration.get('dpi'))
        except (TypeError, ValueError):
            dpi = 0.0
        if dpi > 0:
            return 25.4 / dpi, 'dpi', 'high', ['按 DPI ' + str(dpi) + ' 换算（1 in = 25.4 mm）']
        return None, 'dpi', 'low', ['dpi 必须是正数']
    if mode == 'user' or (calibration.get('knownMm') and calibration.get('knownPx')):
        try:
            known_mm = float(calibration.get('knownMm'))
            known_px = float(calibration.get('knownPx'))
        except (TypeError, ValueError):
            return None, 'user', 'low', ['knownMm / knownPx 必须是正数']
        if known_mm > 0 and known_px > 0:
            notes.append('用户已知长度 %.3f mm 对应 %.1f px' % (known_mm, known_px))
            return known_mm / known_px, 'user', 'high', notes
        return None, 'user', 'low', ['knownMm / knownPx 必须是正数']
    if mode == 'ocr' or calibration.get('dimensionText'):
        # OCR 校准：尺寸值来自 OCR 文字（或用户给出并从 OCR 中得到确认），线长来自像素轮廓/用户量取。
        known_mm = None
        try:
            known_mm = float(calibration.get('knownMm')) if calibration.get('knownMm') is not None else None
        except (TypeError, ValueError):
            known_mm = None
        dimension_text = str(calibration.get('dimensionText') or '').strip()
        if known_mm is None and dimension_text:
            import re
            match = re.fullmatch(r'[ØΦφRr]?\s*(\d+(?:\.\d+)?)', dimension_text)
            if match:
                known_mm = float(match.group(1))
        ocr_values = [item.get('value') for item in ocr_texts if isinstance(item, dict)]
        matched_ocr = known_mm is not None and any(abs(float(value) - known_mm) <= 0.01 for value in ocr_values if isinstance(value, (int, float)))
        if known_mm is None or known_mm <= 0:
            return None, 'ocr', 'low', ['OCR 校准需要 knownMm 或 dimensionText（尺寸值必须来自 OCR/用户确认，不能猜）']
        if not matched_ocr:
            notes.append('OCR 文字中未找到与 knownMm=%.2f 完全一致的值：校准需人工确认' % known_mm)
        long_side = max(
            abs(detection['outerPx'][0][0] - detection['outerPx'][-1][0]),
            max(abs(point[0] - min(p[0] for p in detection['outerPx'])) for point in detection['outerPx']),
        )
        try:
            known_px = float(calibration.get('knownPx')) if calibration.get('knownPx') is not None else 0.0
        except (TypeError, ValueError):
            known_px = 0.0
        import math as _math
        xs = [point[0] for point in detection['outerPx']]
        ys = [point[1] for point in detection['outerPx']]
        if known_px <= 0:
            known_px = max(max(xs) - min(xs), max(ys) - min(ys))
            notes.append('未提供 knownPx，按检测轮廓最长边 %.1f px 校准；请核对标注对应的边' % known_px)
        if known_px <= 0:
            return None, 'ocr', 'low', ['无法确定对应线长（knownPx）']
        confidence = 'medium' if matched_ocr else 'low'
        notes.append('OCR 尺寸 %.3f mm 对应轮廓长边 %.1f px' % (known_mm, known_px))
        return known_mm / known_px, 'ocr', confidence, notes
    return None, mode or 'none', 'low', ['未提供显式校准（mmPerPixel / dpi / knownMm+knownPx / OCR 尺寸）']


def resolve_thickness(request, mm_per_px):
    explicit = request.get('thickness')
    try:
        value = float(explicit) if explicit is not None else 0.0
    except (TypeError, ValueError):
        value = 0.0
    if value > 0:
        return value, 'explicit', 'high', []
    side = request.get('sideImage')
    if isinstance(side, str) and side.strip() != '' and os.path.isfile(side):
        side_mm_per_px = None
        try:
            if request.get('sideMmPerPixel') is not None:
                side_mm_per_px = float(request.get('sideMmPerPixel'))
        except (TypeError, ValueError):
            side_mm_per_px = None
        if side_mm_per_px is None:
            return None, 'side', 'low', ['sideImage 需要同时给出 sideMmPerPixel（侧视图自己的校准）']
        detection = detect_contours(side, request.get('threshold'))
        if detection is None:
            return None, 'side', 'low', ['侧视图没有检测到闭合轮廓']
        xs = [point[0] for point in detection['outerPx']]
        ys = [point[1] for point in detection['outerPx']]
        short_px = min(max(xs) - min(xs), max(ys) - min(ys))
        value = short_px * side_mm_per_px
        return value, 'side-view', 'medium', ['板厚取自侧视图短边 %.1f px × %.4f mm/px' % (short_px, side_mm_per_px)]
    return None, 'none', 'low', ['未提供 thickness（板厚必须显式给出或由校准后的侧视图推断）']


# 重建
def build_solid(outer_mm, holes_mm, thickness):
    import cadquery as cq
    workplane = cq.Workplane('XY').polyline(outer_mm).close().extrude(float(thickness))
    for hole in holes_mm:
        if hole['r'] <= 0:
            continue
        cutter = (
            cq.Workplane('XY').workplane(offset=-1.0).center(hole['cx'], hole['cy']).circle(hole['r'])
            .extrude(float(thickness) + 2.0)
        )
        workplane = workplane.cut(cutter)
    return workplane


def shape_stats(shape):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, False)
    if box.IsVoid():
        return None, None
    xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return (
        [round(float(xmax - xmin), 4), round(float(ymax - ymin), 4), round(float(zmax - zmin), 4)],
        round(float(props.Mass()), 3),
    )


def draw_overlay(image_path, detection, outer_mm, holes_mm, mm_per_px, out_path):
    from PIL import Image, ImageDraw
    image = Image.open(image_path).convert('RGB')
    draw = ImageDraw.Draw(image)
    outer_px = [(point[0] / mm_per_px, point[1] / mm_per_px) for point in outer_mm]
    draw.line(outer_px + [outer_px[0]], fill=(220, 30, 30), width=3)
    for hole in holes_mm:
        cx, cy, radius = hole['cx'] / mm_per_px, hole['cy'] / mm_per_px, hole['r'] / mm_per_px
        draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], outline=(30, 60, 220), width=3)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    image.save(out_path)
    return True


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        emit({'ok': False, 'error': 'usage: image_to_3d.py <json-request>'})
        return 2
    try:
        request = json.loads(argv[0])
    except json.JSONDecodeError as error:
        emit({'ok': False, 'error': '请求 JSON 解析失败：' + str(error)})
        return 2
    image = str(request.get('image') or '').strip()
    output_dir = str(request.get('outputDir') or '').strip()
    if not image or not os.path.isfile(image):
        emit({'ok': False, 'error': '图片不存在：' + image})
        return 1
    if not output_dir:
        emit({'ok': False, 'error': '缺少 outputDir'})
        return 2
    name = str(request.get('name') or os.path.splitext(os.path.basename(image))[0]).strip() or 'image-part'
    result = {
        'schema': 'cad-recon/v1',
        'strategy': 'image_plate_extrude',
        'image': image,
        'calibration': {},
        'files': {},
        'geometry': {},
        'checks': [],
        'assumptions': [],
        'reviewReasons': [],
        'needsReview': True,
        'ok': False,
    }
    recon_path = os.path.join(output_dir, 'recon.json')
    try:
        os.makedirs(output_dir, exist_ok=True)
        detection = detect_contours(image, request.get('threshold'))
        if detection is None:
            result['error'] = '没有检测到闭合外轮廓：图片可能是照片/低对比度/线条断开'
            result['reviewReasons'].append('未检测到闭合轮廓')
            result['assumptions'].append('照片无标注/比例尺时无法保证尺寸，只能作为参考')
            write_json(recon_path, result)
            emit({'ok': False, 'error': result['error'], 'needsReview': True, 'reconPath': recon_path,
                  'hint': '优先用 DXF/PDF 矢量图纸（drawing_reconstruct）；照片请说明无法保证尺寸并让用户提供关键尺寸。'})
            return 0
        # OCR 文字用于「尺寸值确认」，不用于自动猜比例。
        ocr_texts = []
        ocr_available = False
        try:
            from ocr_utils import parse_dimension, run_ocr
            items, ocr_available = run_ocr(image)
            ocr_texts = [parsed for parsed in (parse_dimension(item) for item in items) if parsed is not None]
        except Exception:
            ocr_available = False
        mm_per_px, source, confidence, calibration_notes = resolve_calibration(request, detection, ocr_texts)
        result['calibration'] = {
            'source': source, 'confidence': confidence,
            'mmPerPixel': round(mm_per_px, 8) if mm_per_px else None,
            'ocrAvailable': ocr_available,
            'notes': calibration_notes,
        }
        if mm_per_px is None:
            result['error'] = '缺少毫米校准：必须提供 mmPerPixel / dpi / knownMm+knownPx / OCR 尺寸之一'
            result['reviewReasons'].append('无校准：不生成毫米几何（禁止伪造尺寸）')
            result['assumptions'].extend(calibration_notes)
            write_json(recon_path, result)
            emit({'ok': False, 'error': result['error'], 'needsReview': True, 'reconPath': recon_path,
                  'hint': '请用户提供 DPI、已知长度或图上标注尺寸；没有校准的图片只能做参考模型，不能声称可制造。'})
            return 0
        thickness, thickness_source, thickness_confidence, thickness_notes = resolve_thickness(request, mm_per_px)
        result['assumptions'].extend(calibration_notes)
        result['assumptions'].extend(thickness_notes)
        if thickness is None:
            result['error'] = '无法确定板厚：需要显式 thickness，或校准后的侧视图'
            result['reviewReasons'].append('板厚未确定（禁止猜测）')
            write_json(recon_path, result)
            emit({'ok': False, 'error': result['error'], 'needsReview': True, 'reconPath': recon_path,
                  'hint': '补侧视图（sideImage + sideMmPerPixel）或直接给 thickness（mm）。'})
            return 0
        xs = [point[0] for point in detection['outerPx']]
        ys = [point[1] for point in detection['outerPx']]
        x_min, y_min = min(xs), min(ys)
        height_px = max(ys) - y_min
        # 图像坐标 y 向下，模型坐标 y 向上：翻正后再换算 mm。
        outer_mm = [
            [round((point[0] - x_min) * mm_per_px, 4), round((height_px - (point[1] - y_min)) * mm_per_px, 4)]
            for point in detection['outerPx']
        ]
        holes_mm = []
        for hole in detection['holes']:
            if hole.get('circularity', 1.0) < 0.55:
                result['reviewReasons'].append('内轮廓圆度不足 %.2f，可能是槽/文字，未按孔处理' % hole['circularity'])
                continue
            holes_mm.append({
                'cx': round((hole['cx'] - x_min) * mm_per_px, 4),
                'cy': round((height_px - (hole['cy'] - y_min)) * mm_per_px, 4),
                'r': round(hole['r'] * mm_per_px, 4),
            })
        workplane = build_solid(outer_mm, holes_mm, thickness)
        shape = workplane.val().wrapped
        bbox, volume = shape_stats(shape)
        if bbox is None or volume <= 0:
            raise RuntimeError('实体无效（bbox/体积为空）')
        step_path = os.path.join(output_dir, name + '.step')
        stl_path = os.path.join(output_dir, name + '.stl')
        overlay_path = os.path.join(output_dir, name + '-overlay.png')
        import cadquery as cq
        cq.exporters.export(workplane, step_path)
        cq.exporters.export(workplane, stl_path)
        draw_overlay(image, detection, outer_mm, holes_mm, mm_per_px, overlay_path)
        features = {
            'image': image,
            'calibration': result['calibration'],
            'mmPerPixel': mm_per_px,
            'thicknessMm': thickness,
            'outerMm': outer_mm,
            'holesMm': holes_mm,
            'bboxMm': bbox,
        }
        features_path = os.path.join(output_dir, 'features.json')
        write_json(features_path, features)
        result['files'] = {'step': step_path, 'stl': stl_path, 'png': overlay_path, 'features': features_path}
        result['geometry'] = {
            'bboxMm': bbox, 'volumeMm3': volume, 'holeCount': len(holes_mm),
            'holeDiameters': {str(round(2.0 * hole['r'], 3)): 1 for hole in holes_mm},
        }
        result['checks'] = [
            {'name': 'contour_detected', 'ok': True, 'detail': '外轮廓 %d 点；孔候选 %d 个' % (len(outer_mm), len(holes_mm))},
            {'name': 'calibration', 'ok': confidence == 'high', 'detail': '来源 %s，置信度 %s' % (source, confidence)},
            {'name': 'thickness', 'ok': thickness_confidence in ('high', 'medium'), 'detail': '板厚 %.3f mm 来源 %s' % (thickness, thickness_source)},
        ]
        needs_review = confidence != 'high' or thickness_confidence != 'high'
        if needs_review:
            result['reviewReasons'].append('校准/板厚置信度不是 high：交付前必须人工核对比例与板厚')
        result['needsReview'] = needs_review
        result['ok'] = True
        if needs_review:
            result['assumptions'].append('needsReview=true：禁止声称已通过自检或可直接制造')
        write_json(recon_path, result)
        emit({
            'ok': True,
            'image': image,
            'calibration': result['calibration'],
            'thicknessMm': thickness,
            'thicknessSource': thickness_source,
            'bboxMm': bbox,
            'volumeMm3': volume,
            'holeCount': len(holes_mm),
            'holesMm': holes_mm,
            'needsReview': needs_review,
            'reviewReasons': result['reviewReasons'],
            'assumptions': result['assumptions'],
            'files': result['files'],
            'reconPath': recon_path,
            'featuresPath': features_path,
        })
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI 必须结构化失败
        result['error'] = '图片重建失败：' + str(exc)
        result['trace'] = traceback.format_exc(limit=4)
        try:
            write_json(recon_path, result)
        except Exception:
            pass
        emit({
            'ok': False,
            'error': result['error'],
            'needsReview': True,
            'reconPath': recon_path,
            'hint': '确认图片是清晰线稿（非照片）、依赖含 opencv/Pillow/cadquery；照片请说明无法保证尺寸。',
        })
        return 1


if __name__ == '__main__':
    sys.exit(main())
