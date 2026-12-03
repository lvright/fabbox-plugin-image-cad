"""
图片 OCR 工具（fabbox-image-cad 插件）。

macOS 用系统 Vision（PyObjC），其它平台回退 pytesseract；都不可用时明确返回
ocr_available=false，不伪造任何文字或尺寸。

协议：argv[1] 是 JSON 请求 {"image": "...", "outputDir": "...", "name": "..."}，
stdout 最后一行打印 `IMAGE_CAD_OCR_RESULT {json}`。

输出：
* items：文字 + 像素包围盒（x/y/w/h，左上角原点）+ 置信度 + 来源引擎；
* dimensions：尺寸候选（长度/直径/半径/角度/螺纹，带 bbox）；
* ocr_available / engines：可用性与实际使用的后端；
* ocrJsonPath：写入 <outputDir>/<name>.ocr.json（可选）。
像素坐标不是毫米；OCR 只给尺寸候选，毫米校准必须由 image_cad_to_3d 的显式校准完成
"""
import json
import os
import sys
import traceback

MARKER = 'IMAGE_CAD_OCR_RESULT '


def emit(payload):
    print(MARKER + json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        emit({'ok': False, 'error': 'usage: ocr_tool.py <json-request>'})
        return 2
    try:
        request = json.loads(argv[0])
    except json.JSONDecodeError as error:
        emit({'ok': False, 'error': '请求 JSON 解析失败：' + str(error)})
        return 2
    image = str(request.get('image') or '').strip()
    if not image or not os.path.isfile(image):
        emit({'ok': False, 'error': '图片不存在：' + image})
        return 1
    output_dir = str(request.get('outputDir') or '').strip()
    name = str(request.get('name') or os.path.splitext(os.path.basename(image))[0]).strip() or 'ocr'
    try:
        from ocr_utils import parse_dimension, run_ocr  # 同目录复用插件既有 OCR 实现
    except Exception as error:  # noqa: BLE001 - 依赖缺失要给出明确指引
        emit({
            'ok': False, 'ocr_available': False,
            'error': '无法加载插件 OCR 模块：' + str(error),
            'hint': '确认 host/ocr_utils.py 与 native/ocr_macos.py 存在；macOS 需 pip install pyobjc-framework-Vision pyobjc-framework-Quartz，其它平台需 pytesseract + tesseract。',
        })
        return 1
    try:
        items, available = run_ocr(image)
    except Exception as error:  # noqa: BLE001
        emit({'ok': False, 'ocr_available': False, 'error': 'OCR 执行异常：' + str(error), 'trace': traceback.format_exc(limit=3)})
        return 1
    engines = sorted({str(item.get('source') or 'ocr') for item in items})
    dimensions = []
    for item in items:
        parsed = parse_dimension(item)
        if parsed is not None:
            dimensions.append(parsed)
    payload = {
        'ok': bool(available),
        'ocr_available': bool(available),
        'engines': engines,
        'image': image,
        'items': items,
        'textCount': len(items),
        'dimensions': dimensions,
        'dimensionCount': len(dimensions),
    }
    if not available:
        payload['error'] = 'OCR 后端不可用（macOS Vision / pytesseract 都未安装）'
        payload['hint'] = 'macOS：python3 -m pip install pyobjc-framework-Vision pyobjc-framework-Quartz；其它平台：pip install pytesseract 并安装 tesseract。OCR 不可用时禁止编造图上尺寸。'
        emit(payload)
        return 0
    if output_dir:
        try:
            os.makedirs(output_dir, exist_ok=True)
            ocr_path = os.path.join(output_dir, name + '.ocr.json')
            with open(ocr_path, 'w', encoding='utf-8') as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=1)
                handle.write('\n')
            payload['ocrJsonPath'] = ocr_path
        except Exception as error:  # noqa: BLE001 - 写盘失败不伪造成功
            payload['ok'] = False
            payload['error'] = 'OCR 结果写盘失败：' + str(error)
            emit(payload)
            return 1
    emit(payload)
    return 0


if __name__ == '__main__':
    sys.exit(main())
