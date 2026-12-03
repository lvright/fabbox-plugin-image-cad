"""
把线段级差异归因到特征级缺陷，并给出修复计划。

本阶段只做诊断：提出修复建议，但不静默改变拓扑。缺孔/多孔需要用户确认后才能改图
"""
import json
import math
import os
import sys

RESULT = 'IMAGE_CAD_DEFECTS_RESULT '


def emit(payload):
    print(RESULT + json.dumps(payload, ensure_ascii=False))


def main():
    request = json.load(open(sys.argv[1], 'r', encoding='utf-8'))
    analysis_path = request['analysis']
    correspondence_path = request['correspondence']
    out_dir = request.get('outDir') or os.path.dirname(correspondence_path)
    os.makedirs(out_dir, exist_ok=True)
    analysis = json.load(open(analysis_path, 'r', encoding='utf-8'))
    correspondence = json.load(open(correspondence_path, 'r', encoding='utf-8'))
    view = correspondence.get('view') or 'front'
    image = (analysis.get('views') or [{}])[0]
    lines = image.get('lines') or []
    circles = image.get('circles') or []
    # 使用源线段 bbox，保持与 correspond.py 相同的归一化口径。
    xs = [value for line in lines for value in (line['x1'], line['x2'])]
    ys = [value for line in lines for value in (line['y1'], line['y2'])]
    if xs:
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    else:
        x0, y0, x1, y1 = 0, 0, 1, 1
    width, height = max(1.0, x1 - x0), max(1.0, y1 - y0)

    def norm(x, y):
        return ((x - x0) / width * 320.0, 320.0 - (y - y0) / height * 320.0)

    normalized_circles = []
    for circle in circles:
        nx, ny = norm(circle['cx'], circle['cy'])
        normalized_circles.append({**circle, 'nx': nx, 'ny': ny, 'nr': circle['r'] / max(width, height) * 320.0})

    defects = []
    for item in correspondence.get('missingLines') or []:
        geometry = item.get('geometry') or {}
        mx, my = geometry.get('x', 0.0), geometry.get('y', 0.0)
        nearest = None
        best = 1e18
        for circle in normalized_circles:
            distance = math.hypot(mx - circle['nx'], my - circle['ny'])
            if distance < best:
                best = distance
                nearest = circle
        if nearest is not None and best <= max(16.0, nearest['nr'] * 1.6):
            defects.append({'kind': 'hole_or_circle_missing', 'confidence': 'medium',
                            'view': view, 'line': item.get('line'),
                            'circle': {'cx': nearest['cx'], 'cy': nearest['cy'], 'r': nearest['r']},
                            'distance': round(best, 2),
                            'suggestion': '检查该位置是否有缺失孔/圆角，并核对孔径'})
        else:
            defects.append({'kind': 'profile_edge_missing', 'confidence': 'low',
                            'view': view, 'line': item.get('line'),
                            'suggestion': '检查外轮廓、隐藏边或视图方向'})
    for item in correspondence.get('extraLines') or []:
        defects.append({'kind': 'extra_edge', 'confidence': 'low', 'view': view,
                        'line': item.get('line'), 'suggestion': '检查多余特征、尺寸线或视图方向'})
    scale = float(correspondence.get('scaleRatio') or 1.0)
    plan = []
    if abs(scale - 1.0) > 0.08:
        plan.append({'op': 'review_scale', 'factor': round(scale, 4),
                     'suggestion': '匹配线段存在比例差，先确认比例尺或总体尺寸，不要直接缩放制造模型'})
    if any(item['kind'] == 'hole_or_circle_missing' for item in defects):
        plan.append({'op': 'review_holes', 'suggestion': '确认缺失孔的数量、直径和位置后修改 part_specs.features'})
    if any(item['kind'] == 'profile_edge_missing' for item in defects):
        plan.append({'op': 'review_profile', 'suggestion': '检查轮廓点、隐藏边和视图方向'})
    if any(item['kind'] == 'extra_edge' for item in defects):
        plan.append({'op': 'review_extra', 'suggestion': '检查多余特征或源图中的尺寸/标注线'})
    result = {
        'ok': True,
        'view': view,
        'defects': defects,
        'counts': {
            'hole_or_circle_missing': sum(1 for item in defects if item['kind'] == 'hole_or_circle_missing'),
            'profile_edge_missing': sum(1 for item in defects if item['kind'] == 'profile_edge_missing'),
            'extra_edge': sum(1 for item in defects if item['kind'] == 'extra_edge'),
        },
        'repairPlan': plan,
        'autoApplicable': False,
        'note': '当前只生成缺陷分类和修复计划；拓扑修改必须用户确认，不会自动增删孔。',
    }
    open(os.path.join(out_dir, 'defects.json'), 'w', encoding='utf-8').write(json.dumps(result, ensure_ascii=False, indent=2))
    emit(result)


if __name__ == '__main__':
    main()
