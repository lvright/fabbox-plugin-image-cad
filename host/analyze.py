"""
图片 → 线框/草图图分析，供 image-CAD 插件使用。

这是纯几何提取阶段，不做 CAD 猜测：输出线段、圆、闭合轮廓、端点图与简单的几何约束
（水平/垂直/平行/垂直）。没有 OCR 时，尺寸与视图标签仍作为显式未知量保留
"""
import json
import math
import os
import sys

import cv2
import numpy as np

from ocr_utils import build_sketch, build_view_regions, parse_dimension, run_ocr

RESULT = 'IMAGE_CAD_ANALYZE_RESULT '


def emit(payload):
    print(RESULT + json.dumps(payload, ensure_ascii=False))


def read_image(path):
    image = cv2.imread(path, cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError('cannot read image: ' + path)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if float(gray.mean()) < 118.0:
        gray = cv2.bitwise_not(gray)
    height, width = gray.shape[:2]
    scale = min(1.0, 2200.0 / max(width, height))
    if scale < 1.0:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return image, gray


def merge_lines(lines, angle_tol=3.5, offset_tol=5.0):
    groups = []
    for line in lines:
        x1, y1, x2, y2 = [float(value) for value in line]
        angle = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180.0
        length = math.hypot(x2 - x1, y2 - y1)
        if length < 8.0:
            continue
        placed = False
        for group in groups:
            if abs(angle - group['angle']) <= angle_tol or abs(abs(angle - group['angle']) - 180.0) <= angle_tol:
                # 新线段中点到组内无限长直线的距离。
                gx1, gy1, gx2, gy2 = group['line']
                dx, dy = gx2 - gx1, gy2 - gy1
                norm = math.hypot(dx, dy) or 1.0
                mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
                distance = abs(dx * (my - gy1) - dy * (mx - gx1)) / norm
                if distance <= offset_tol:
                    group['lines'].append((x1, y1, x2, y2))
                    placed = True
                    break
        if not placed:
            groups.append({'angle': angle, 'line': (x1, y1, x2, y2), 'lines': [(x1, y1, x2, y2)]})
    merged = []
    for group in groups:
        points = []
        for line in group['lines']:
            points.append((line[0], line[1]))
            points.append((line[2], line[3]))
        # 主轴方向与端点投影极值。
        angle = math.radians(group['angle'])
        ux, uy = math.cos(angle), math.sin(angle)
        projections = [point[0] * ux + point[1] * uy for point in points]
        start = points[int(np.argmin(projections))]
        end = points[int(np.argmax(projections))]
        length = math.hypot(end[0] - start[0], end[1] - start[1])
        if length < 10.0:
            continue
        merged.append({
            'x1': round(start[0], 2), 'y1': round(start[1], 2),
            'x2': round(end[0], 2), 'y2': round(end[1], 2),
            'length': round(length, 2), 'angle': round(group['angle'], 2),
        })
    return merged


def line_constraints(lines):
    for line in lines:
        angle = line['angle']
        if min(angle, abs(angle - 180.0)) <= 3.0:
            line['orientation'] = 'horizontal'
        elif abs(angle - 90.0) <= 3.0:
            line['orientation'] = 'vertical'
        else:
            line['orientation'] = 'diagonal'
    parallel = []
    perpendicular = []
    for i in range(len(lines)):
        for j in range(i + 1, len(lines)):
            delta = abs(lines[i]['angle'] - lines[j]['angle'])
            delta = min(delta, 180.0 - delta)
            if delta <= 3.0:
                parallel.append([i, j])
            elif abs(delta - 90.0) <= 3.0:
                perpendicular.append([i, j])
    return parallel, perpendicular


def graph_from_lines(lines, tolerance=5.0):
    nodes = []
    edges = []

    def node_id(x, y):
        for index, node in enumerate(nodes):
            if math.hypot(node['x'] - x, node['y'] - y) <= tolerance:
                node['degree'] += 1
                return index
        nodes.append({'id': len(nodes), 'x': round(x, 2), 'y': round(y, 2), 'degree': 1})
        return len(nodes) - 1

    for line in lines:
        a = node_id(line['x1'], line['y1'])
        b = node_id(line['x2'], line['y2'])
        edges.append({'a': a, 'b': b, 'length': line['length'], 'angle': line['angle']})
    return {'nodes': nodes, 'edges': edges}


def analyze(path, remove_text=False):
    image, gray = read_image(path)
    height, width = gray.shape[:2]
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    blurred = cv2.bilateralFilter(enhanced, 7, 45, 45)
    binary = cv2.adaptiveThreshold(blurred, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 11)
    edges = cv2.Canny(blurred, 40, 120)
    min_length = max(20, int(width * 0.025))
    raw_lines = cv2.HoughLinesP(edges, 1, np.pi / 180.0, threshold=38, minLineLength=min_length, maxLineGap=6)
    lines = merge_lines([] if raw_lines is None else [list(item[0]) for item in raw_lines])
    circles = []
    raw_circles = cv2.HoughCircles(blurred, cv2.HOUGH_GRADIENT, dp=1.2, minDist=max(18, int(width * 0.03)),
                                   param1=90, param2=28, minRadius=5, maxRadius=max(8, int(width * 0.18)))
    if raw_circles is not None:
        for circle in np.round(raw_circles[0]).astype(int)[:80]:
            circles.append({'cx': int(circle[0]), 'cy': int(circle[1]), 'r': int(circle[2])})
    contours = []
    raw_contours = cv2.findContours(binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]
    for contour in raw_contours:
        area = float(cv2.contourArea(contour))
        if area < max(20.0, width * height * 0.00002):
            continue
        perimeter = cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, max(1.0, 0.012 * perimeter), True)
        if len(approx) < 3:
            continue
        contours.append({
            'area': round(area, 2),
            'closed': True,
            'points': [[int(point[0][0]), int(point[0][1])] for point in approx[:120]],
        })
        if len(contours) >= 120:
            break
    parallel, perpendicular = line_constraints(lines)
    graph = graph_from_lines(lines)
    ocr_items, ocr_available = ([], False) if remove_text else run_ocr(path)
    dimensions = [dim for dim in (parse_dimension(item) for item in ocr_items) if dim is not None][:160]
    view_regions = build_view_regions(ocr_items, width, height, lines, circles, contours)
    sketch = build_sketch(lines, circles, dimensions, parallel, perpendicular)
    for region in view_regions:
        region['dimensions'] = [dim for dim in dimensions
                                if region['bbox'][0] <= dim['bbox'][0] <= region['bbox'][2]
                                and region['bbox'][1] <= dim['bbox'][1] <= region['bbox'][3]]
        region.pop('lines', None)
        region.pop('circles', None)
        region.pop('contours', None)
    view_type = view_regions[0]['type'] if len(view_regions) == 1 else 'multi'
    return {
        'image': os.path.basename(path),
        'width': width,
        'height': height,
        'scale': {'known': False, 'unit': 'px', 'note': 'pixel coordinates; calibration required for mm'},
        'lines': lines,
        'circles': circles,
        'contours': contours,
        'graph': graph,
        'constraints': {'parallel': parallel, 'perpendicular': perpendicular},
        'dimensions': dimensions,
        'views': view_regions,
        'view_type': view_type,
        'sketch': sketch,
        'ocr_available': ocr_available,
        'unknowns': ['real dimensions', 'hidden edges', 'view labels', 'part boundaries'] if not dimensions else ['hidden edges', 'view labels', 'part boundaries'],
        'confidence': 'medium' if len(lines) >= 8 else 'low',
    }, image, edges


def write_svg(path, data):
    width, height = data['width'], data['height']
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">' % (width, height, width, height),
             '<rect width="100%" height="100%" fill="white"/>']
    for line in data['lines']:
        parts.append('<line x1="%s" y1="%s" x2="%s" y2="%s" stroke="#111" stroke-width="1.2"/>' % (line['x1'], line['y1'], line['x2'], line['y2']))
    for circle in data['circles']:
        parts.append('<circle cx="%d" cy="%d" r="%d" fill="none" stroke="#111" stroke-width="1.2"/>' % (circle['cx'], circle['cy'], circle['r']))
    for contour in data['contours']:
        points = ' '.join('%d,%d' % (point[0], point[1]) for point in contour['points'])
        parts.append('<polygon points="%s" fill="none" stroke="#b44" stroke-width="0.8" opacity="0.6"/>' % points)
    parts.append('</svg>')
    open(path, 'w', encoding='utf-8').write('\n'.join(parts))


def write_dxf(path, data):
    import ezdxf
    doc = ezdxf.new('R2010')
    model = doc.modelspace()
    for line in data['lines']:
        model.add_line((line['x1'], -line['y1']), (line['x2'], -line['y2']), dxfattribs={'layer': 'WIREFRAME'})
    for circle in data['circles']:
        model.add_circle((circle['cx'], -circle['cy']), circle['r'], dxfattribs={'layer': 'CIRCLES'})
    for contour in data['contours']:
        model.add_lwpolyline([(point[0], -point[1]) for point in contour['points']], close=True, dxfattribs={'layer': 'CONTOURS'})
    doc.saveas(path)


def main():
    if len(sys.argv) < 2:
        emit({'ok': False, 'error': 'missing request path'})
        return
    request = json.load(open(sys.argv[1], 'r', encoding='utf-8'))
    out_dir = request['outDir']
    os.makedirs(out_dir, exist_ok=True)
    images = request.get('images') or [request.get('image')]
    views = []
    warnings = []
    for index, image_path in enumerate(images):
        try:
            data, image, edges = analyze(image_path, bool(request.get('removeText')))
            data['view_index'] = index
            views.append(data)
            prefix = 'view-%d' % (index + 1)
            # 保存与坐标同尺度的 Canny 边缘图，供 sketch_features.py 做圆周边缘支撑校验
            # （过滤尺寸线/引线造成的假圆）。像素坐标与该视图的 lines/circles/contours 完全一致。
            canny_name = prefix + '-canny.png'
            cv2.imwrite(os.path.join(out_dir, canny_name), edges)
            data['canny'] = canny_name
            write_svg(os.path.join(out_dir, prefix + '-wireframe.svg'), data)
            write_dxf(os.path.join(out_dir, prefix + '-wireframe.dxf'), data)
            open(os.path.join(out_dir, prefix + '-sketch.json'), 'w', encoding='utf-8').write(json.dumps(data['sketch'], ensure_ascii=False, indent=2))
            overlay = cv2.cvtColor(edges, cv2.COLOR_GRAY2BGR)
            for line in data['lines']:
                cv2.line(overlay, (int(line['x1']), int(line['y1'])), (int(line['x2']), int(line['y2'])), (40, 170, 255), 1)
            for circle in data['circles']:
                cv2.circle(overlay, (int(circle['cx']), int(circle['cy'])), int(circle['r']), (60, 80, 240), 1)
            cv2.imwrite(os.path.join(out_dir, prefix + '-edges.png'), overlay)
        except Exception as error:
            warnings.append(str(error))
    result = {
        'ok': bool(views),
        'views': views,
        'warnings': warnings,
        'multiView': len(views) > 1,
        'ocrAvailable': any(view.get('ocr_available') for view in views),
        'dimensionCount': sum(len(view.get('dimensions') or []) for view in views),
        'note': 'Wireframe + OCR analysis. Dimensions, hidden edges and part boundaries still require user/assembly review.',
    }
    open(os.path.join(out_dir, 'analysis.json'), 'w', encoding='utf-8').write(json.dumps(result, ensure_ascii=False, indent=2))
    emit(result)


if __name__ == '__main__':
    main()
