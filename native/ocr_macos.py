"""
macOS Vision OCR：通过 PyObjC 调用系统 Vision，替代原 Swift 辅助
"""
from __future__ import annotations


def recognize(path: str) -> list[dict]:
    """
    识别图片文字，返回左上角原点的像素坐标；依赖不可用时返回空列表
    """
    try:
        import Quartz
        import Vision
        from Foundation import NSURL
    except Exception:
        return []
    try:
        url = NSURL.fileURLWithPath_(path)
        source = Quartz.CGImageSourceCreateWithURL(url, None)
        if source is None:
            return []
        image = Quartz.CGImageSourceCreateImageAtIndex(source, 0, None)
        if image is None:
            return []
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setUsesLanguageCorrection_(True)
        request.setRecognitionLanguages_(["zh-Hans", "en-US"])
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
        ok, _error = handler.performRequests_error_([request], None)
        if not ok:
            return []
        width = float(Quartz.CGImageGetWidth(image))
        height = float(Quartz.CGImageGetHeight(image))
        items: list[dict] = []
        for observation in request.results() or []:
            candidates = observation.topCandidates_(1)
            if not candidates:
                continue
            candidate = candidates[0]
            box = observation.boundingBox()
            items.append({
                "text": str(candidate.string()),
                "confidence": float(candidate.confidence()),
                "x": float(box.origin.x) * width,
                "y": (1.0 - float(box.origin.y) - float(box.size.height)) * height,
                "w": float(box.size.width) * width,
                "h": float(box.size.height) * height,
            })
        return items
    except Exception:
        return []
