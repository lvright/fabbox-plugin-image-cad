"""
源线框与 HLR 投影之间的线段级对应关系
"""
import json
import math
import os
import sys

import cv2
import numpy as np

import compare_hlr

RESULT = 'IMAGE_CAD_CORRESPOND_RESULT '


def emit(payload):
    print(RESULT + json.dumps(payload, ensure_ascii=False))


def line_geometry(line):
    dx = line['x2'] - line['x1']
    dy = line['y2'] - line['y1']
    length = math.hypot(dx, dy)
    angle = math.degrees(math.atan2(dy, dx)) % 180.0
    return {'x': (line['x1'] + line['x2']) / 2.0, 'y': (line['y1'] + line['y2']) / 2.0,
            'length': length, 'angle': angle}


def normalize_source(lines, bbox, size=320):
    xs = [value for line in lines for value in (line['x1'], line['x2'])]
    ys = [value for line in lines for value in (line['y1'], line['y2'])]
    if not xs:
        return []
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    width, height = max(1.0, x1 - x0), max(1.0, y1 - y0)
    result = []
    for line in lines:
        result.append({'x1': (line['x1'] - x0) / width * size, 'y1': size - (line['y1'] - y0) / height * size,
                       'x2': (line['x2'] - x0) / width * size, 'y2': size - (line['y2'] - y0) / height * size})
    return result


def normalize_generated(polylines, size=320):
    xs = [point[0] for line in polylines for point in line]
    ys = [point[1] for line in polylines for point in line]
    if not xs:
        return []
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    width, height = max(1e-6, x1 - x0), max(1e-6, y1 - y0)
    result = []
    for line in polylines:
        for first, second in zip(line, line[1:]):
            result.append({'x1': (first[0] - x0) / width * size, 'y1': size - (first[1] - y0) / height * size,
                           'x2': (second[0] - x0) / width * size, 'y2': size - (second[1] - y0) / height * size})
    return result


def angle_delta(a, b):
    delta = abs(a - b)
    return min(delta, 180.0 - delta)


def match_lines(source, generated, threshold=18.0):
    source_geom = [line_geometry(line) for line in source]
    generated_geom = [line_geometry(line) for line in generated]
    used = set()
    matches = []
    missing = []
    for index, item in enumerate(source_geom):
        best = None
        for other_index, other in enumerate(generated_geom):
            if other_index in used:
                continue
            distance = math.hypot(item['x'] - other['x'], item['y'] - other['y'])
            angle = angle_delta(item['angle'], other['angle'])
            length_ratio = abs(item['length'] - other['length']) / max(item['length'], other['length'], 1e-6)
            score = distance + angle * 0.8 + length_ratio * 20.0
            if distance <= threshold and angle <= 12.0 and length_ratio <= 0.35 and (best is None or score < best[0]):
                best = (score, other_index, other)
        if best is None:
            missing.append({'line': source[index], 'geometry': item})
        else:
            used.add(best[1])
            matches.append({'source': source[index], 'generated': generated[best[1]],
                            'sourceGeometry': item, 'generatedGeometry': best[2]})
    extra = [{'line': generated[index], 'geometry': generated_geom[index]} for index in range(len(generated)) if index not in used]
    return {'matches': matches, 'missing': missing, 'extra': extra}


def main():
    request = json.load(open(sys.argv[1], 'r', encoding='utf-8'))
    analysis_path = request['analysis']
    assembly = request['assembly']
    out_dir = request.get('outDir') or os.path.dirname(analysis_path)
    os.makedirs(out_dir, exist_ok=True)
    data = json.load(open(analysis_path, 'r', encoding='utf-8'))
    views = data.get('views') or []
    if not views:
        emit({'ok': False, 'error': 'analysis.json 没有 views'})
        return
    image = views[0]
    regions = image.get('views') or []
    chosen = next((region for region in regions if region.get('type') in compare_hlr.VIEWS), None)
    view = chosen.get('type') if chosen else 'front'
    bbox = chosen.get('bbox') if chosen else [0, 0, image.get('width', 1), image.get('height', 1)]
    all_lines = image.get('lines') or []
    source_lines = []
    for line in all_lines:
        if line.get('view') not in (None, view):
            continue
        mx = (line['x1'] + line['x2']) / 2.0
        my = (line['y1'] + line['y2']) / 2.0
        if bbox[0] - 4 <= mx <= bbox[2] + 4 and bbox[1] - 4 <= my <= bbox[3] + 4:
            source_lines.append(line)
    if not source_lines:
        source_lines = all_lines
    source = normalize_source(source_lines, bbox)
    from OCP.STEPControl import STEPControl_Reader
    reader = STEPControl_Reader()
    if reader.ReadFile(assembly) != 1:
        emit({'ok': False, 'error': 'STEP read failed'})
        return
    reader.TransferRoots()
    shape = reader.OneShape()
    direction, xdir = compare_hlr.VIEWS[view]
    generated = normalize_generated(compare_hlr.project(shape, direction, xdir))
    result = match_lines(source, generated)
    missing = result['missing']
    extra = result['extra']
    matches = result['matches']
    lengths = [(item['sourceGeometry']['length'], item['generatedGeometry']['length']) for item in matches]
    ratios = [src / max(gen, 1e-6) for src, gen in lengths if gen > 4.0 and src > 4.0]
    scale = float(np.median(ratios)) if ratios else 1.0
    hints = []
    if missing:
        hints.append('缺少 %d 条边：检查孔、圆角、隐藏边或视图方向' % len(missing))
    if extra:
        hints.append('多出 %d 条边：检查多余特征或视图方向' % len(extra))
    if abs(scale - 1.0) > 0.08:
        hints.append('匹配边存在约 %.2f 的比例差：检查比例尺/尺寸' % scale)
    if not hints:
        hints.append('边缘逐条匹配基本一致')
    report = {
        'ok': True,
        'view': view,
        'matched': len(matches),
        'missing': len(missing),
        'extra': len(extra),
        'scaleRatio': round(scale, 4),
        'matchedLines': matches[:80],
        'missingLines': missing[:80],
        'extraLines': extra[:80],
        'repairHints': hints,
        'needsReview': bool(missing or extra or abs(scale - 1.0) > 0.08),
        'note': '匹配基于归一化线段中点/角度/长度；孔和圆角仍需从圆弧/圆实体进一步分类。',
    }
    open(os.path.join(out_dir, 'correspondence.json'), 'w', encoding='utf-8').write(json.dumps(report, ensure_ascii=False, indent=2))
    emit(report)


if __name__ == '__main__':
    main()
