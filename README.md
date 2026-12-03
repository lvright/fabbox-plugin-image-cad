# 图片转 3D / 2D 图纸

独立插件：把图片先变成结构化参数和完整 2D 图纸，再生成/校核 3D。

## 工作流

1. 视觉分析图片，生成 `spec`：尺寸、特征、未知项、置信度。
2. 为每个零件编写 CadQuery Python 脚本（最终赋值给 `result`）。
3. 调用 `image_cad_generate`：
   - 生成每个零件 STEP/STL；
   - 合并装配体；
   - 调用 fabbox-cad-convert 生成完整六视图和每个零件 2D 图纸；
   - 写出 `spec.json`、源图片、脚本和 `审查说明.md`。
4. 审核 2D 图纸，修正尺寸/孔深/隐藏结构，再重新构建。

## 工具

| 工具 | 用途 |
| --- | --- |
| `image_cad_ocr` | 图纸图片 OCR（macOS Vision，回退 pytesseract）：输出 `ocr.json`（文字 + 包围盒 + 尺寸候选）；不可用时明确 `ocr_available=false`，不伪造 |
| `image_cad_to_3d` | 图纸图片 → 3D：必须显式毫米校准（`mmPerPixel` / `dpi` / `knownMm+knownPx` / OCR 尺寸+线长）；无校准直接拒绝，不生成毫米几何 |
| `image_cad_generate` | 结构化 spec + CadQuery 脚本 → 零件/装配 STEP/STL + 完整 2D 图纸（原链路） |

`image_cad_generate`

参数：

- `image`：输入图片路径
- `name`：项目名称
- `spec`：结构化参数对象
- `parts`：`[{ name, script }]`
- `formats2d`：默认 pdf/dxf/svg/png
- `sheet`：combined / six / parts / views
- `paper`：auto / A4 / A3 / A2 / A1 / A0

## 输出

```text
image-cad/<name>/
  source/         原始图片
  spec.json       结构化参数
  scripts/        每个零件的 CadQuery 脚本
  3d/             零件与装配 STEP/STL
  2d/             完整六视图、总图、零件图
  审查说明.md
```

## 依赖

- Python 3 + cadquery / OCP / ezdxf / Pillow
- 可选 OCR：macOS 安装 `pyobjc-framework-Vision` 与 `pyobjc-framework-Quartz` 使用系统 Vision；其他平台安装 `pytesseract` + Tesseract
- 同目录或用户插件目录中的 `fabbox-cad-convert` 插件

图片推断不是测量。单张图片无法恢复隐藏特征，生成的 2D 图必须经过工程审核。

## 防止错误结构

- 先调用 `image_cad_catalog` 选择标准零件类型；
- `spec.part_type`、`spec.confidence`、`spec.dimensions` 必填；
- 非 `high` 置信度必须用户确认后设置 `spec.confirmed=true`；
- 合页/铰链还必须提供 `spec.hinge`：类型、叶片长宽厚、销径、节数、孔径、孔距、孔数。
- 不满足条件时工具会直接拒绝建模，而不是按猜测生成错误结构。

## 新增分析/校验工具

### image_cad_analyze

- 单张或多张图片；
- 反色 / CLAHE / 自适应阈值 / Canny；
- Hough 线段、Hough 圆、闭合轮廓；
- 端点图、平行/垂直约束；
- 输出 analysis.json、wireframe.svg、wireframe.dxf、edges.png；
- 每个视图额外输出 `view-N-canny.png`（与 analysis.json 坐标同尺度的 Canny 边缘图，供 `image_cad_sketch_features` 做圆周边缘支撑校验）。

线框坐标是像素，不是毫米；分析结果明确标记未知尺寸。

### image_cad_validate

校验结构化产品理解：

- product.family / confidence；
- part_specs 的 id、dimensions、features；
- assembly.parts / mates；
- mate 类型与引用；
- 多零件必须有装配；
- 合页特定参数；
- 非 high 置信度必须用户确认。

生成 3D 前会自动再校验一次，失败直接拒绝。

### 推荐 spec 结构

```json
{
  "product": {"family": "hinge", "subtype": "lift-off", "confidence": "medium"},
  "dimensions": {"length": 80, "width": 55, "thickness": 4},
  "part_specs": [
    {"id": "leaf_A", "type": "hinge_leaf", "dimensions": {"length": 80, "width": 55, "thickness": 4}, "features": []}
  ],
  "assembly": {"parts": ["leaf_A"], "mates": []},
  "hinge": {"hinge_type": "lift-off", "leaf_length": 80, "leaf_width": 55, "leaf_thickness": 4, "pin_diameter": 8, "knuckle_count": 2, "hole_diameter": 6, "hole_spacing": 55, "hole_count": 4},
  "unknowns": ["hidden edges"],
  "confirmed": true
}
```

## 多视图当前能力

`image_cad_analyze` 一次可分析多张图片，分别输出线框、圆、轮廓和约束（views 数组）。

`image_cad_sketch_features` 已支持最小侵入的“两视图厚度融合”：

- 主视图（俯视/轮廓）提供外形尺寸和孔；
- 侧视图（前视/左视）提供厚度：传 `sideViewIndex`（同一 analysis.json 的另一个 view）或
  `sideAnalysis`（另一份 analysis.json），用侧视图轮廓像素高度 × 侧视图自身比例得到厚度；
- 侧视图比例优先用 `sideKnownWidthMm`（侧视图轮廓对应的已知 mm 宽度）校准，其次按与主视图
  像素宽/高匹配的 `widthMm`/`heightMm` 校准，最后才假设两视图同比例；
- 显式 `thickness` 永远优先于侧视图推断；推断结果写入 `features.json.thickness`（含
  `source`、`sideView.basis`、`sidePxHeight`、`sideMmPerPixel` 便于审核）。

当前还没有内置 SfM / 线段三角化；真正的多视图 3D 需要额外的 COLMAP/Line3D++/Open3D 阶段，避免在无相机位姿时伪造“多视图重建”。

## OCR / 视图 / 约束草图（当前实现）

- OCR 全部在 Python 内完成：macOS 用 `native/ocr_macos.py` 调 Vision（需 PyObjC），未安装时回退 `pytesseract`；都不可用则 `ocr_available=false`，不伪造尺寸。
- 尺寸候选解析：长度、直径、半径、角度、螺纹；日期和中文说明会被过滤。
- 按 OCR 视图标题归并视图：主视图、俯视图、左/右视图、轴测图、剖视图；中英文标题会合并。
- 输出 `*-sketch.json`：line/circle 实体、平行/垂直约束、尺寸候选及最近实体。
- 尺寸是 OCR 候选，必须人工确认；像素坐标不是毫米。

## image_cad_verify

生成后自动执行，也可单独调用：

- 装配 STEP 的 B-Rep 有效性；
- 实体数；
- 体积；
- 包围盒；
- spec.dimensions 与包围盒尺寸误差；
- 2D 图纸文件；
- 零件数一致性。

输出：

```text
verify/verification.json
verify/验收报告.md
```

验证不通过只报告错误，不隐藏已生成文件；修复后重新验证。

## 参数化特征图

如果 `parts` 没有显式 CadQuery 脚本，`image_cad_generate` 会从 `spec.part_specs[].features` 自动生成脚本。

支持：

- `box`：size, origin；
- `cylinder`：diameter, height, origin；
- `extrude`：profile 点集, height；
- `hole`：diameter, center, depth；
- `slot`：length, diameter, center；
- `fillet`：radius。

未知特征操作会直接拒绝，不会静默生成错误几何。

## image_cad_sketch_features

把 `image_cad_analyze` 的最大闭合轮廓和内部圆转换为参数化特征图：

- 最大闭合轮廓 → `extrude`；
- 轮廓内通过校验的圆 → `hole`；
- 需要 `mmPerPixel` 或 `widthMm`/`heightMm` 做毫米校准；
- 未校准结果标记禁止制造；
- 输出 `features.json`，可放入 `spec.part_specs` 后直接生成 3D/2D。

### 圆校验（过滤尺寸线/引线造成的假圆）

`HoughCircles` 对长直线/箭头敏感，会在板内生成假圆。`image_cad_sketch_features` 对轮廓内圆做：

- 半径下限（默认 2 px）与上限（默认 0.45 × 轮廓短边）；
- 圆周边缘支撑：用 analyze 输出的 `view-N-canny.png` 沿圆周采样（默认 72 点、±2 px 容差），
  命中率低于 0.6 的圆判为假圆；
- 同心去重：默认保留小半径（通孔径），丢弃更大的沉头/外圆轮廓（`concentricPolicy`
  可选 `through` / `largest` / `keep`）；
- 阈值可用请求里的 `circleValidation`（minRadiusPx / maxRadiusFraction / minEdgeSupport）覆盖。

过滤结果写入 `features.json.circleFilter`（`inputCircles`、`insideProfileCircles`、`kept`、
`dropped[].reason`、`keptCircles[].edgeSupport`），便于审核与回归测试。

### 多视图厚度

可选参数（全部向后兼容，不传时行为不变，厚度默认 3 mm 并告警）：

- `sideViewIndex`：侧视图在 analysis.json `views` 中的下标；
- `sideAnalysis`：侧视图所在的另一份 analysis.json 路径；
- `sideKnownWidthMm`：侧视图轮廓对应的已知实际宽度 mm；
- `thickness`：显式厚度，优先级最高。

推断过程与依据记录在 `features.json.thickness`。这一步仍只处理“闭合轮廓 + 孔”，不是完整特征识别。

## image_cad_repair

根据 correspondence/defects 生成保守参数修复：

- 匹配线段比例差 > 8% 时，按比例缩放尺寸和特征参数；
- 孔/轮廓/多余边缺陷写入 unresolved，不自动增删拓扑；
- 输出 verify/repair.json 和 verify/spec.repaired.json。

必须审核修复后的 spec 再重新调用 image_cad_generate。

## image_cad_optimize

自动闭环：

```text
generate
→ verify / HLR compare / correspondence / defects
→ repair
→ regenerate
```

最多 3 轮。只自动做参数缩放；遇到孔/轮廓/拓扑缺陷会停止并交给用户确认。

输出 `verify/optimize.json`。
