"""
image CAD 的 OCR、视图分割与约束草图辅助工具
"""
import json
import math
import os
import re
import sys

VIEW_LABELS = [
    ('主视图', 'front'), ('俯视图', 'top'), ('仰视图', 'bottom'),
    ('左视图', 'left'), ('右视图', 'right'), ('后视图', 'back'),
    ('轴测图', 'iso'), ('剖视图', 'section'), ('section', 'section'),
    ('front', 'front'), ('top', 'top'), ('right', 'right'), ('left', 'left'),
    ('bottom', 'bottom'), ('back', 'back'), ('iso', 'iso'),
]

DIM_RE = re.compile(r'(?P<prefix>Ø|Φ|φ|⌀|R|M)?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<degree>°)?')


def run_ocr(path):
    """
    按可用后端依次尝试 macOS Vision、OCR 引擎；都不可用时返回空结果
    """
    items = []
    if sys.platform == 'darwin':
        try:
            native_dir = os.path.join(os.path.dirname(__file__), '..', 'native')
            if native_dir not in sys.path:
                sys.path.insert(0, native_dir)
            from ocr_macos import recognize
            for item in recognize(path):
                items.append({**item, 'source': 'macos-vision'})
            if items:
                return items, True
        except Exception:
            pass
    try:
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
        image = Image.open(path)
        payload = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT, lang='eng')
        for index, text in enumerate(payload.get('text', [])):
            text = str(text or '').strip()
            if not text:
                continue
            items.append({
                'text': text,
                'confidence': float(payload['conf'][index]) / 100.0,
                'x': float(payload['left'][index]), 'y': float(payload['top'][index]),
                'w': float(payload['width'][index]), 'h': float(payload['height'][index]),
                'source': 'tesseract',
            })
        return items, True
    except Exception:
        return [], False


def parse_dimension(item):
    raw = str(item.get('text') or '').strip()
    if len(raw) > 18 or re.search(r'[\u4e00-\u9fff]', raw):
        return None
    if re.fullmatch(r'\d{4}[-/.]\d{1,2}[-/.]\d{1,2}', raw):
        return None
    if not re.fullmatch(r'[\s0-9ØΦφ⌀RrMmXx×.°+\-HhWwVv]+', raw):
        return None
    text = raw.replace(' ', '').replace('×', 'x').replace('X', 'x')
    text = text.replace('Φ', 'Ø').replace('φ', 'Ø').replace('⌀', 'Ø')
    match = DIM_RE.search(text)
    if not match:
        return None
    value = float(match.group('value'))
    if value <= 0 or value > 5000:
        return None
    prefix = (match.group('prefix') or '').upper()
    if match.group('degree') or '°' in text:
        kind = 'angle'
    elif prefix == 'Ø':
        kind = 'diameter'
    elif prefix == 'R':
        kind = 'radius'
    elif prefix == 'M':
        kind = 'thread'
    else:
        kind = 'length'
    return {
        'text': item.get('text'),
        'value': value,
        'type': kind,
        'bbox': [round(item.get('x', 0.0), 1), round(item.get('y', 0.0), 1),
                 round(item.get('w', 0.0), 1), round(item.get('h', 0.0), 1)],
        'confidence': round(float(item.get('confidence') or 0.0), 3),
        'source': item.get('source', 'ocr'),
    }


def classify_view(text):
    compact = str(text or '').lower().replace(' ', '')
    for label, kind in VIEW_LABELS:
        if label.lower().replace(' ', '') in compact:
            return kind
    return None


def build_view_regions(ocr_items, width, height, lines, circles, contours):
    labels = []
    for item in ocr_items:
        kind = classify_view(item.get('text'))
        if kind:
            labels.append((item, kind))
    if len(labels) >= 2:
        merged = {}
        for item, kind in labels:
            x, y, w, h = item.get('x', 0), item.get('y', 0), item.get('w', 0), item.get('h', 0)
            x0 = max(-20.0, x - max(180.0, width * 0.18))
            y0 = max(-20.0, y - 40.0)
            x1 = min(width + 20.0, x + w + max(180.0, width * 0.18))
            y1 = min(height + 20.0, y + h + max(240.0, height * 0.3))
            if kind in merged:
                region = merged[kind]
                region['bbox'] = [min(region['bbox'][0], x0), min(region['bbox'][1], y0),
                                  max(region['bbox'][2], x1), max(region['bbox'][3], y1)]
            else:
                merged[kind] = {'type': kind, 'label': item.get('text'), 'bbox': [x0, y0, x1, y1],
                                'label_bbox': [x, y, w, h], 'lines': [], 'circles': [], 'contours': []}
        regions = list(merged.values())
    else:
        regions = [{'type': 'unknown', 'label': 'unknown', 'bbox': [0.0, 0.0, float(width), float(height)],
                    'label_bbox': None, 'lines': [], 'circles': [], 'contours': []}]

    def assign(region_list, cx, cy):
        candidates = [region for region in region_list if region['bbox'][0] <= cx <= region['bbox'][2] and region['bbox'][1] <= cy <= region['bbox'][3]]
        if candidates:
            return min(candidates, key=lambda item: abs(cx - (item['bbox'][0] + item['bbox'][2]) / 2.0) + abs(cy - (item['bbox'][1] + item['bbox'][3]) / 2.0))
        return region_list[0] if len(region_list) == 1 else None

    for line in lines:
        region = assign(regions, (line['x1'] + line['x2']) / 2.0, (line['y1'] + line['y2']) / 2.0)
        if region is not None:
            line['view'] = region['type']
            region['lines'].append(line)
    for circle in circles:
        region = assign(regions, circle['cx'], circle['cy'])
        if region is not None:
            circle['view'] = region['type']
            region['circles'].append(circle)
    for contour in contours:
        points = contour.get('points') or [[0, 0]]
        cx = sum(point[0] for point in points) / len(points)
        cy = sum(point[1] for point in points) / len(points)
        region = assign(regions, cx, cy)
        if region is not None:
            contour['view'] = region['type']
            region['contours'].append(contour)
    return regions


def build_sketch(lines, circles, dimensions, parallel, perpendicular):
    entities = []
    for index, line in enumerate(lines):
        entities.append({'id': 'L%d' % (index + 1), 'type': 'line', 'x1': line['x1'], 'y1': line['y1'],
                         'x2': line['x2'], 'y2': line['y2'], 'length': line['length'],
                         'angle': line['angle'], 'view': line.get('view', 'unknown'),
                         'orientation': line.get('orientation')})
    for index, circle in enumerate(circles):
        entities.append({'id': 'C%d' % (index + 1), 'type': 'circle', 'cx': circle['cx'], 'cy': circle['cy'],
                         'r': circle['r'], 'diameter': round(circle['r'] * 2.0, 2),
                         'view': circle.get('view', 'unknown')})
    constraints = []
    for pair in parallel[:120]:
        constraints.append({'type': 'parallel', 'a': 'L%d' % (pair[0] + 1), 'b': 'L%d' % (pair[1] + 1), 'source': 'geometry'})
    for pair in perpendicular[:120]:
        constraints.append({'type': 'perpendicular', 'a': 'L%d' % (pair[0] + 1), 'b': 'L%d' % (pair[1] + 1), 'source': 'geometry'})
    for dim in dimensions:
        dx = dim['bbox'][0] + dim['bbox'][2] / 2.0
        dy = dim['bbox'][1] + dim['bbox'][3] / 2.0
        nearest = None
        best = 1e18
        for entity in entities:
            if entity['type'] == 'line':
                ex, ey = (entity['x1'] + entity['x2']) / 2.0, (entity['y1'] + entity['y2']) / 2.0
            else:
                ex, ey = entity['cx'], entity['cy']
            distance = math.hypot(dx - ex, dy - ey)
            if distance < best:
                best = distance
                nearest = entity['id']
        dim['nearest_entity'] = nearest
    return {'entities': entities, 'constraints': constraints, 'dimensions': dimensions,
            'scale': {'known': False, 'unit': 'px'}, 'note': 'constraint graph from pixels; dimensions need confirmation'}
