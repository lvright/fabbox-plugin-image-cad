"""
按结构化 spec 校验生成的 image-CAD 工程
"""
import json
import os
import sys

RESULT = 'IMAGE_CAD_VERIFY_RESULT '


def emit(payload):
    print(RESULT + json.dumps(payload, ensure_ascii=False))


def load_shape(path):
    from OCP.STEPControl import STEPControl_Reader
    reader = STEPControl_Reader()
    status = reader.ReadFile(path)
    if status != 1:
        raise RuntimeError('STEP read failed: ' + str(status))
    reader.TransferRoots()
    return reader.OneShape()


def shape_checks(shape):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    explorer = TopExp_Explorer(shape, TopAbs_SOLID)
    solids = 0
    while explorer.More():
        solids += 1
        explorer.Next()
    return {
        'bbox': {'x': round(xmax - xmin, 3), 'y': round(ymax - ymin, 3), 'z': round(zmax - zmin, 3)},
        'volume': round(float(props.Mass()), 3),
        'solids': solids,
        'valid': bool(BRepCheck_Analyzer(shape).IsValid()),
    }


def compare_dimensions(spec, bbox):
    dims = spec.get('dimensions') if isinstance(spec, dict) else None
    if not isinstance(dims, dict):
        return [], ['spec.dimensions 缺失，无法做尺寸对比']
    key_map = {'x': ['x', 'length'], 'y': ['y', 'width'], 'z': ['z', 'height', 'thickness']}
    comparisons = []
    warnings = []
    for axis, keys in key_map.items():
        expected = None
        for key in keys:
            if key in dims and isinstance(dims[key], (int, float)):
                expected = float(dims[key])
                break
        if expected is None:
            warnings.append('缺少 %s 方向尺寸' % axis)
            continue
        actual = float(bbox.get(axis, 0.0))
        error = abs(actual - expected)
        tolerance = max(0.5, abs(expected) * 0.01)
        comparisons.append({'axis': axis, 'expected': expected, 'actual': actual,
                            'error': round(error, 3), 'tolerance': round(tolerance, 3),
                            'pass': error <= tolerance})
    return comparisons, warnings


def main():
    request = json.load(open(sys.argv[1], 'r', encoding='utf-8'))
    assembly = request['assembly']
    spec = request.get('spec') or {}
    drawing_dir = request.get('drawingDir')
    out_dir = request.get('outDir') or os.path.dirname(assembly)
    os.makedirs(out_dir, exist_ok=True)
    errors = []
    warnings = []
    checks = {}
    try:
        shape = load_shape(assembly)
        checks = shape_checks(shape)
        if not checks['valid']:
            errors.append('B-Rep 无效')
        if checks['volume'] <= 0:
            errors.append('体积为 0')
    except Exception as error:
        errors.append('STEP 读取/几何检查失败：' + str(error))
    comparisons, dim_warnings = compare_dimensions(spec, checks.get('bbox', {}))
    warnings.extend(dim_warnings)
    for item in comparisons:
        if not item['pass']:
            errors.append('%s 方向尺寸不符：期望 %s，实际 %s' % (item['axis'], item['expected'], item['actual']))
    drawing_files = []
    if drawing_dir and os.path.isdir(drawing_dir):
        for name in sorted(os.listdir(drawing_dir)):
            if os.path.splitext(name)[1].lower() in ('.png', '.pdf', '.dxf', '.svg', '.dwg'):
                drawing_files.append(os.path.join(drawing_dir, name))
    if not drawing_files:
        warnings.append('没有找到 2D 图纸文件')
    part_specs = spec.get('part_specs') if isinstance(spec, dict) else None
    if isinstance(part_specs, list) and checks.get('solids') and len(part_specs) != checks['solids']:
        warnings.append('零件数不一致：spec %d，STEP 实体 %d' % (len(part_specs), checks['solids']))
    report = {
        'ok': not errors,
        'passed': not errors,
        'checks': checks,
        'dimensions': comparisons,
        'drawingFiles': drawing_files,
        'errors': errors,
        'warnings': warnings,
        'note': '尺寸对比基于 spec.dimensions 与装配包围盒；隐藏特征和多视图一致性仍需人工审核。',
    }
    open(os.path.join(out_dir, 'verification.json'), 'w', encoding='utf-8').write(json.dumps(report, ensure_ascii=False, indent=2))
    lines = ['# 图片转 CAD 验证报告', '', '## 结果', '通过' if report['ok'] else '未通过', '',
             '## 几何检查', json.dumps(checks, ensure_ascii=False, indent=2), '',
             '## 尺寸对比']
    for item in comparisons:
        lines.append('- %s: 期望 %s / 实际 %s / 误差 %s / %s' % (item['axis'], item['expected'], item['actual'], item['error'], 'PASS' if item['pass'] else 'FAIL'))
    lines.extend(['', '## 错误', *(['- ' + item for item in errors] or ['- 无']), '', '## 警告', *(['- ' + item for item in warnings] or ['- 无'])])
    open(os.path.join(out_dir, '验收报告.md'), 'w', encoding='utf-8').write('\n'.join(lines))
    emit(report)


if __name__ == '__main__':
    main()
