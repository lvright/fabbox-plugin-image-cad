import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import fsp from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import { FEATURE_OPS, featureScript } from './features.js'
import { repairSpec } from './repair.js'

const TOOL = 'image_cad_generate'
const TOOL_ANALYZE = 'image_cad_analyze'
const TOOL_VERIFY = 'image_cad_verify'
const TOOL_SKETCH_FEATURES = 'image_cad_sketch_features'
const TOOL_COMPARE = 'image_cad_compare'
const TOOL_CORRESPOND = 'image_cad_correspond'
const TOOL_DEFECTS = 'image_cad_defects'
const TOOL_REPAIR = 'image_cad_repair'
const TOOL_OPTIMIZE = 'image_cad_optimize'
const TOOL_OCR = 'image_cad_ocr'
const TOOL_TO_3D = 'image_cad_to_3d'
const OCR_RESULT = 'IMAGE_CAD_OCR_RESULT '
const TO_3D_RESULT = 'IMAGE_CAD_TO_3D_RESULT '
const ANALYZE_RESULT = 'IMAGE_CAD_ANALYZE_RESULT '
const BUILD_RESULT = 'IMAGE_CAD_BUILD_RESULT '
const CONVERT_RESULT = 'FABBOX_CAD_CONVERT_RESULT '
const MAX_SCRIPT = 200000
const DEFAULT_TIMEOUT = 300
const PYTHON_CANDIDATES = [
  process.env.FABBOX_IMAGE_CAD_PYTHON,
  '/opt/anaconda3/bin/python3',
  'python3',
  '/opt/homebrew/bin/python3',
  '/usr/local/bin/python3',
  '/usr/bin/python3',
].filter(Boolean)
let cachedPython = null

function loggerOf(ctx) { return ctx && ctx.logger ? ctx.logger : { info: console.info, warn: console.warn, error: console.error } }
function childEnv() {
  return {
    PATH: process.env.PATH || '/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin',
    HOME: process.env.HOME || os.homedir(),
    LANG: process.env.LANG || 'en_US.UTF-8',
    PYTHONIOENCODING: 'utf-8',
    PYTHONDONTWRITEBYTECODE: '1',
  }
}
function probePython(python) {
  try {
    const probe = spawnSync(python, ['-c', 'import importlib.util as u, sys; mods=["cadquery","OCP","ezdxf"]; sys.exit(0 if all(u.find_spec(m) for m in mods) else 1)'], { timeout: 30000, env: childEnv(), encoding: 'utf8', windowsHide: true })
    return probe.status === 0
  } catch { return false }
}
function resolvePython(config, logger) {
  if (cachedPython !== null) return cachedPython
  const configured = config && typeof config.pythonPath === 'string' ? config.pythonPath.trim() : ''
  const candidates = configured ? [configured, ...PYTHON_CANDIDATES.filter((item) => item !== configured)] : PYTHON_CANDIDATES
  for (const candidate of candidates) {
    if (probePython(candidate)) { cachedPython = candidate; logger.info('image-cad python ready', { python: candidate }); return candidate }
  }
  return null
}
function safeName(input) {
  const value = String(input || 'image-cad').trim().replace(/[^\w\u4e00-\u9fa5.-]+/g, '_').replace(/^[._]+/, '').slice(0, 64)
  return value || 'image-cad'
}
function resolveInput(input, workspace) {
  const value = String(input || '').trim()
  if (!value) return null
  const absolute = path.isAbsolute(value) ? value : path.join(workspace, value)
  if (!fs.existsSync(absolute) || !fs.statSync(absolute).isFile()) return null
  return absolute
}
function resolveCadConvertRunner(ctx, config) {
  const configured = config && typeof config.cadConvertRunner === 'string' ? config.cadConvertRunner.trim() : ''
  if (configured && fs.existsSync(configured)) return configured
  const candidates = [
    path.join(ctx && ctx.dir ? ctx.dir : '', '..', 'fabbox-cad-convert', 'host', 'runner.py'),
    path.join(os.homedir(), '.fabbox-dsh', 'plugins', 'fabbox-cad-convert', 'host', 'runner.py'),
    path.join(os.homedir(), '.fabbox-dsh-runtime', 'home', 'plugins', 'fabbox-cad-convert', 'host', 'runner.py'),
  ]
  if (ctx && typeof ctx.workspacePath === 'string') candidates.push(path.join(ctx.workspacePath, '.fabbox-dsh-runtime', 'home', 'plugins', 'fabbox-cad-convert', 'host', 'runner.py'))
  return candidates.find((candidate) => candidate && fs.existsSync(candidate)) || null
}
function runProcess(python, args, timeoutMs, stdinText) {
  return new Promise((resolve) => {
    const child = spawn(python, args, { env: childEnv(), windowsHide: true })
    let stdout = ''
    let stderr = ''
    const timer = setTimeout(() => { try { child.kill('SIGKILL') } catch {} }, timeoutMs)
    child.stdout.on('data', (chunk) => { stdout += chunk })
    child.stderr.on('data', (chunk) => { stderr += chunk })
    child.on('error', (error) => { clearTimeout(timer); resolve({ code: -1, stdout, stderr: String(error) }) })
    child.on('close', (code) => { clearTimeout(timer); resolve({ code, stdout, stderr }) })
    if (stdinText !== undefined) { child.stdin.write(stdinText); child.stdin.end() }
  })
}
function parseResult(stdout, prefix) {
  const lines = String(stdout || '').split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    if (!lines[index].startsWith(prefix)) continue
    try { return JSON.parse(lines[index].slice(prefix.length)) } catch { return null }
  }
  return null
}
function deliverable(file) {
  try {
    const stat = fs.statSync(file)
    return { id: 'imagecad-' + Math.random().toString(36).slice(2), name: path.basename(file), path: file, kind: /\.(step|stp|iges|igs|stl)$/i.test(file) ? 'drawing' : /\.(png|jpe?g|webp)$/i.test(file) ? 'image' : 'document', size: stat.size, createdAt: Date.now(), description: '图片重建交付物' }
  } catch { return null }
}

/**
 * 图片 OCR：macOS Vision 优先，回退 pytesseract；输出文字+包围盒+尺寸候选+ocr_available。
 * OCR 只给尺寸候选，不建立毫米关系；校准由 image_cad_to_3d 的显式校准完成。
 */
async function runOcrTool(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, output: '', error: '缺少会话工作区', durationMs: Date.now() - started }
  if (ctx && ctx.permission === 'readonly') return { ok: false, output: '', error: '当前为只读权限，无法写入 OCR 结果', durationMs: Date.now() - started }
  const image = resolveInput(args.image, workspace)
  if (!image) return { ok: false, output: '', error: '找不到输入图片：' + String(args.image || '（未提供 image）'), durationMs: Date.now() - started }
  const python = resolvePython(config, loggerOf(ctx))
  if (!python) {
    return { ok: false, output: '', error: '未找到可用的 Python 环境；请安装 cadquery/OCP/ezdxf，或设置 FABBOX_IMAGE_CAD_PYTHON。', durationMs: Date.now() - started }
  }
  const name = safeName(args.name || path.basename(image, path.extname(image)))
  const outDir = path.join(workspace, 'image-cad', 'ocr', name)
  const script = path.join(pluginDir, 'host', 'ocr_tool.py')
  if (!fs.existsSync(script)) return { ok: false, output: '', error: '插件缺少 host/ocr_tool.py', durationMs: Date.now() - started }
  const run = await runProcess(python, [script, JSON.stringify({ image, outputDir: outDir, name })], 180000)
  const payload = parseResult(run.stdout, OCR_RESULT)
  if (!payload) {
    return { ok: false, output: '', error: 'OCR 脚本没有返回结果（退出码 ' + run.code + '）。STDERR：' + String(run.stderr || '').slice(-800), durationMs: Date.now() - started }
  }
  if (payload.ok !== true) {
    const hint = payload.hint ? '\n下一步：' + String(payload.hint) : ''
    return { ok: false, output: '', error: String(payload.error || 'OCR 失败') + hint, durationMs: Date.now() - started }
  }
  const items = Array.isArray(payload.items) ? payload.items : []
  const dimensions = Array.isArray(payload.dimensions) ? payload.dimensions : []
  const lines = [
    '图片 OCR 完成（引擎：' + (payload.engines || []).join(' / ') + '）：' + items.length + ' 段文字，尺寸候选 ' + dimensions.length + ' 个。',
    '· ocr_available：' + (payload.ocr_available ? 'true' : 'false') + '（false 时禁止编造图上尺寸）',
    '· 像素坐标不是毫米：尺寸候选只用于核对与后续显式校准，不能直接当图纸尺寸。',
  ]
  for (const item of dimensions.slice(0, 20)) {
    lines.push('  - ' + String(item.text || '').trim() + ' → ' + item.type + ' ' + item.value + '（置信度 ' + item.confidence + '，bbox ' + JSON.stringify(item.bbox) + '）')
  }
  if (dimensions.length === 0) lines.push('  - 未识别到尺寸文字：让用户补充关键尺寸，或提供带标注的图纸/DPI 信息。')
  if (payload.ocrJsonPath) lines.push('· OCR 结果：' + path.relative(workspace, payload.ocrJsonPath))
  return { ok: true, output: lines.join('\n'), durationMs: Date.now() - started }
}

/**
 * 图片 → 3D 最小确定性链路：轮廓/孔检测 + 显式毫米校准 + 板厚拉伸。
 * 无校准或板厚未知时返回 needsReview / 明确错误，不伪造毫米，不声称可制造。
 */
async function imageTo3d(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, output: '', error: '缺少会话工作区', durationMs: Date.now() - started }
  if (ctx && ctx.permission === 'readonly') return { ok: false, output: '', error: '当前为只读权限，无法写入重建结果', durationMs: Date.now() - started }
  const image = resolveInput(args.image, workspace)
  if (!image) return { ok: false, output: '', error: '找不到输入图片：' + String(args.image || '（未提供 image）'), durationMs: Date.now() - started }
  const calibration = args.calibration && typeof args.calibration === 'object' ? args.calibration : {}
  const mode = String(calibration.mode || '').toLowerCase()
  const hasCalibration = ['explicit', 'dpi', 'user', 'ocr'].includes(mode)
    || calibration.mmPerPixel !== undefined || calibration.dpi !== undefined
    || (calibration.knownMm !== undefined && calibration.knownPx !== undefined) || calibration.dimensionText !== undefined
  if (!hasCalibration) {
    return {
      ok: false, output: '', durationMs: Date.now() - started,
      error: '缺少毫米校准：image_cad_to_3d 必须显式给 calibration（mmPerPixel / dpi / knownMm+knownPx / OCR 尺寸）。'
        + '\n无校准不生成毫米几何，也不允许声称可制造；请让用户提供 DPI、已知长度或图上标注尺寸（可先 image_cad_ocr）。',
    }
  }
  const name = safeName(args.name || path.basename(image, path.extname(image)))
  const outDir = path.join(workspace, 'image-cad', name)
  const script = path.join(pluginDir, 'host', 'image_to_3d.py')
  if (!fs.existsSync(script)) return { ok: false, output: '', error: '插件缺少 host/image_to_3d.py', durationMs: Date.now() - started }
  const python = resolvePython(config, loggerOf(ctx))
  if (!python) return { ok: false, output: '', error: '未找到可导入 cadquery/OCP/ezdxf/cv2 的 Python', durationMs: Date.now() - started }
  const sideImage = args.sideImage ? resolveInput(args.sideImage, workspace) : ''
  const request = {
    image,
    outputDir: outDir,
    name,
    calibration,
    ...(args.thickness !== undefined ? { thickness: args.thickness } : {}),
    ...(sideImage ? { sideImage } : {}),
    ...(args.sideMmPerPixel !== undefined ? { sideMmPerPixel: args.sideMmPerPixel } : {}),
    ...(args.threshold !== undefined ? { threshold: args.threshold } : {}),
  }
  const run = await runProcess(python, [script, JSON.stringify(request)], 300000)
  const payload = parseResult(run.stdout, TO_3D_RESULT)
  if (!payload) {
    return { ok: false, output: '', error: '图片重建脚本没有返回结果（退出码 ' + run.code + '）。STDERR：' + String(run.stderr || '').slice(-800) + '\n下一步：确认图片是清晰线稿、依赖含 opencv/cadquery；照片请说明无法保证尺寸。', durationMs: Date.now() - started }
  }
  if (payload.ok !== true) {
    return {
      ok: false, output: '',
      error: String(payload.error || '图片重建失败') + (payload.hint ? '\n下一步：' + String(payload.hint) : ''),
      durationMs: Date.now() - started,
    }
  }
  const calibrationInfo = payload.calibration || {}
  const lines = [
    '图片 → 3D 完成（单视图板件拉伸，几何来自像素轮廓，不靠 LLM 猜）。',
    '· 校准来源：' + String(calibrationInfo.source || '-') + '（置信度 ' + String(calibrationInfo.confidence || '-') + '，mm/px ' + String(calibrationInfo.mmPerPixel) + '）',
    '· 板厚：' + String(payload.thicknessMm) + ' mm（来源 ' + String(payload.thicknessSource || 'explicit') + '）',
    '· bbox：' + (payload.bboxMm || []).join(' × ') + ' mm；体积 ' + payload.volumeMm3 + ' mm³；孔 ' + payload.holeCount + ' 个',
    '· needsReview：' + (payload.needsReview ? '是（必须人工确认，禁止声称已通过自检或可制造）' : '否'),
  ]
  for (const assumption of payload.assumptions || []) lines.push('  - 假设：' + assumption)
  for (const reason of payload.reviewReasons || []) lines.push('  - 待确认：' + reason)
  const files = payload.files && typeof payload.files === 'object' ? payload.files : {}
  const deliverables = []
  for (const key of ['step', 'png', 'features']) {
    const file = files[key]
    if (typeof file !== 'string' || !fs.existsSync(file)) continue
    const item = deliverable(file)
    if (item) { item.description = '图片重建 · ' + name; deliverables.push(item) }
  }
  if (files.reconPath) lines.push('· 报告：' + path.relative(workspace, files.reconPath))
  if (payload.reconPath) lines.push('· 数据：' + path.relative(workspace, payload.reconPath))
  return {
    ok: true, output: lines.join('\n'), durationMs: Date.now() - started,
    ...(deliverables.length > 0 ? { deliverable: deliverables[0], deliverables } : {}),
  }
}

async function analyzeImages(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, error: '缺少会话工作区', output: '', durationMs: Date.now() - started }
  if (ctx && ctx.permission === 'readonly') return { ok: false, error: '当前为只读权限，无法写入分析结果', output: '', durationMs: Date.now() - started }
  const rawImages = Array.isArray(args.images) && args.images.length ? args.images : [args.image]
  const images = rawImages.map((value) => resolveInput(value, workspace)).filter(Boolean)
  if (!images.length) return { ok: false, error: '找不到输入图片', output: '', durationMs: Date.now() - started }
  const python = resolvePython(config, loggerOf(ctx))
  if (!python) return { ok: false, error: '未找到可导入 cadquery/OCP/ezdxf/cv2 的 Python', output: '', durationMs: Date.now() - started }
  const name = safeName(args.name || 'image-analysis')
  const project = path.join(workspace, 'image-cad', name)
  const outDir = path.join(project, 'analysis')
  await fsp.mkdir(path.join(project, 'source'), { recursive: true })
  const copied = []
  for (const image of images) {
    const target = path.join(project, 'source', path.basename(image))
    await fsp.copyFile(image, target)
    copied.push(target)
  }
  const requestPath = path.join(project, 'analysis-request.json')
  await fsp.writeFile(requestPath, JSON.stringify({ outDir, images: copied, removeText: args.removeText === true }, null, 2))
  ctx?.onPhase?.('running', '提取线框与 2D 结构…')
  const timeout = Math.max(30, Math.min(300, Number(args.timeoutSeconds || (config && config.timeoutSeconds) || 120) || 120)) * 1000
  const run = await runProcess(python, [path.join(pluginDir, 'host', 'analyze.py'), requestPath], timeout)
  const result = parseResult(run.stdout, ANALYZE_RESULT)
  if (!result || !result.ok) return { ok: false, error: '线框分析失败：' + (run.stderr.slice(-600) || 'unknown error'), output: run.stderr.slice(-1200), durationMs: Date.now() - started }
  const files = []
  try { for (const entry of await fsp.readdir(outDir)) files.push(path.join(outDir, entry)) } catch {}
  const first = result.views && result.views[0] ? result.views[0] : {}
  const output = [
    '线框分析完成：' + copied.map((item) => path.basename(item)).join(', '),
    '图片数量：' + String((result.views || []).length),
    '线段：' + String(first.lines?.length || 0) + '，圆：' + String(first.circles?.length || 0) + '，闭合轮廓：' + String(first.contours?.length || 0),
    '方向约束：平行 ' + String(first.constraints?.parallel?.length || 0) + '，垂直 ' + String(first.constraints?.perpendicular?.length || 0),
    '视图：' + String(first.views?.length || 0) + '，尺寸候选：' + String(first.dimensions?.length || 0) + '，约束草图实体：' + String(first.sketch?.entities?.length || 0),
    '尺寸 OCR：' + (first.ocr_available ? '可用（需人工确认）' : '不可用，需要用户提供尺寸'),
    '分析结果：' + path.relative(workspace, path.join(outDir, 'analysis.json')),
    '注意：像素线框不是毫米尺寸；下一步必须结合 OCR/用户尺寸和多视图约束。',
  ].join('\n')
  return { ok: true, output, durationMs: Date.now() - started, deliverables: files.map(deliverable).filter(Boolean) }
}

const MATE_TYPES = new Set(['coaxial', 'planar', 'revolute', 'prismatic', 'fixed', 'screw', 'gear', 'hinge'])

function validateImageSpec(spec) {
  const errors = []
  const warnings = []
  const product = spec && spec.product && typeof spec.product === 'object' ? spec.product : null
  const partType = String((product && (product.family || product.type)) || (spec && spec.part_type) || '').trim()
  if (!product) errors.push('缺少 product：必须先说明产品整体是什么，而不是直接写零件脚本')
  if (!partType) errors.push('缺少 product.family / part_type')
  const confidence = String((product && product.confidence) || (spec && spec.confidence) || '').toLowerCase()
  if (!['high', 'medium', 'low'].includes(confidence)) errors.push('confidence 必须是 high / medium / low')
  if (confidence !== 'high' && (!spec || spec.confirmed !== true)) errors.push('非 high 置信度必须由用户确认后设置 spec.confirmed=true')
  if (!spec || !spec.dimensions || typeof spec.dimensions !== 'object' || Array.isArray(spec.dimensions) || Object.keys(spec.dimensions).length === 0) errors.push('缺少 dimensions：必须先取得/估算并确认关键尺寸')
  const partSpecs = spec && Array.isArray(spec.part_specs) ? spec.part_specs : []
  const ids = new Set()
  for (const [index, part] of partSpecs.entries()) {
    const id = String((part && (part.id || part.name)) || '').trim()
    if (!id) errors.push('part_specs[' + index + '] 缺少 id/name')
    else if (ids.has(id)) errors.push('part_specs 中存在重复零件：' + id)
    else ids.add(id)
    if (!part || !part.dimensions || typeof part.dimensions !== 'object' || Object.keys(part.dimensions).length === 0) errors.push((id || ('part_specs[' + index + ']')) + ' 缺少 dimensions')
    if (part && part.features !== undefined && !Array.isArray(part.features)) errors.push((id || ('part_specs[' + index + ']')) + ' features 必须是数组')
    for (const feature of (part && Array.isArray(part.features) ? part.features : [])) {
      if (!FEATURE_OPS.has(String(feature && feature.op || ''))) errors.push((id || ('part_specs[' + index + ']')) + ' 不支持的特征操作：' + String(feature && feature.op))
    }
  }
  if (partSpecs.length > 1 && !(spec && spec.assembly)) errors.push('多零件必须提供 assembly（装配树 + mates）')
  const assembly = spec && spec.assembly && typeof spec.assembly === 'object' ? spec.assembly : null
  if (assembly) {
    const mateParts = new Set(Array.isArray(assembly.parts) ? assembly.parts.map(String) : Array.from(ids))
    for (const [index, mate] of (Array.isArray(assembly.mates) ? assembly.mates : []).entries()) {
      const a = String(mate && mate.a || '')
      const b = String(mate && mate.b || '')
      if (!a || !b) errors.push('assembly.mates[' + index + '] 缺少 a/b')
      else if (a === b) errors.push('assembly.mates[' + index + '] 不能连接同一个零件')
      else {
        if (mateParts.size && !mateParts.has(a)) errors.push('mate 引用了不存在的零件：' + a)
        if (mateParts.size && !mateParts.has(b)) errors.push('mate 引用了不存在的零件：' + b)
      }
      if (!MATE_TYPES.has(String(mate && mate.type || ''))) errors.push('不支持的 mate 类型：' + String(mate && mate.type || ''))
    }
  }
  if (/hinge|合页|铰链/i.test(partType)) {
    const hinge = spec && spec.hinge && typeof spec.hinge === 'object' ? spec.hinge : {}
    const required = ['hinge_type', 'leaf_length', 'leaf_width', 'leaf_thickness', 'pin_diameter', 'knuckle_count', 'hole_diameter', 'hole_spacing', 'hole_count']
    const missing = required.filter((key) => hinge[key] === undefined || hinge[key] === null || hinge[key] === '')
    if (missing.length) errors.push('合页/铰链缺少 spec.hinge 参数：' + missing.join('、'))
  }
  if (!partSpecs.length) warnings.push('未提供 part_specs：描述只有 overall，没有逐零件理解')
  return { ok: errors.length === 0, errors, warnings, productType: partType, confidence, partCount: partSpecs.length }
}

async function verifyProject(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, error: '缺少会话工作区', output: '', durationMs: Date.now() - started }
  const python = resolvePython(config, loggerOf(ctx))
  if (!python) return { ok: false, error: '未找到可导入 cadquery/OCP/ezdxf 的 Python', output: '', durationMs: Date.now() - started }
  const project = args.project ? (path.isAbsolute(args.project) ? args.project : path.join(workspace, args.project)) : ''
  const assembly = args.assembly ? resolveInput(args.assembly, workspace) : (project ? path.join(project, '3d', 'assembly.step') : null)
  if (!assembly || !fs.existsSync(assembly)) return { ok: false, error: '找不到装配体 STEP：' + String(args.assembly || assembly || ''), output: '', durationMs: Date.now() - started }
  const drawingDir = args.drawingDir ? (path.isAbsolute(args.drawingDir) ? args.drawingDir : path.join(workspace, args.drawingDir)) : (project ? path.join(project, '2d') : '')
  const outDir = args.outDir ? (path.isAbsolute(args.outDir) ? args.outDir : path.join(workspace, args.outDir)) : path.join(project || path.dirname(assembly), 'verify')
  await fsp.mkdir(outDir, { recursive: true })
  const requestPath = path.join(outDir, 'verify-request.json')
  await fsp.writeFile(requestPath, JSON.stringify({ assembly, spec: args.spec || {}, drawingDir, outDir }, null, 2))
  const run = await runProcess(python, [path.join(pluginDir, 'host', 'verify.py'), requestPath], 120000)
  const report = parseResult(run.stdout, 'IMAGE_CAD_VERIFY_RESULT ')
  if (!report) return { ok: false, error: '验证脚本失败：' + run.stderr.slice(-600), output: run.stderr.slice(-1200), durationMs: Date.now() - started }
  const files = [path.join(outDir, 'verification.json'), path.join(outDir, '验收报告.md')].filter((file) => fs.existsSync(file))
  const output = [
    report.passed ? '验证通过。' : '验证未通过。',
    'B-Rep：' + String(report.checks?.valid) + '，实体数：' + String(report.checks?.solids || 0),
    '包围盒：' + JSON.stringify(report.checks?.bbox || {}),
    '尺寸：' + (report.dimensions || []).map((item) => item.axis + ' ' + item.actual + '/' + item.expected + (item.pass ? ' PASS' : ' FAIL')).join('；'),
    '图纸文件：' + String(report.drawingFiles?.length || 0),
    '错误：' + ((report.errors || []).join('；') || '无'),
    '警告：' + ((report.warnings || []).join('；') || '无'),
    '报告：' + path.relative(workspace, path.join(outDir, 'verification.json')),
  ].join('\n')
  return { ok: report.passed === true, report, output, durationMs: Date.now() - started, deliverables: files.map(deliverable).filter(Boolean) }
}

async function sketchFeatures(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, error: '缺少会话工作区', output: '', durationMs: Date.now() - started }
  const project = args.project ? (path.isAbsolute(args.project) ? args.project : path.join(workspace, args.project)) : ''
  const analysis = args.analysis ? (path.isAbsolute(args.analysis) ? args.analysis : path.join(workspace, args.analysis)) : (project ? path.join(project, 'analysis', 'analysis.json') : '')
  if (!analysis || !fs.existsSync(analysis)) return { ok: false, error: '找不到 analysis.json：' + String(analysis || ''), output: '', durationMs: Date.now() - started }
  const outDir = args.outDir ? (path.isAbsolute(args.outDir) ? args.outDir : path.join(workspace, args.outDir)) : path.dirname(analysis)
  const python = resolvePython(config, loggerOf(ctx))
  if (!python) return { ok: false, error: '未找到可导入 cadquery/OCP/ezdxf/cv2 的 Python', output: '', durationMs: Date.now() - started }
  // 多视图厚度：sideAnalysis 允许直接传第二个 analysis.json；不传时用同一 analysis.json 的 sideViewIndex。
  let sideAnalysis = ''
  if (args.sideAnalysis) {
    sideAnalysis = path.isAbsolute(args.sideAnalysis) ? args.sideAnalysis : path.join(workspace, args.sideAnalysis)
    if (!fs.existsSync(sideAnalysis)) return { ok: false, error: '找不到 sideAnalysis 指定的 analysis.json：' + sideAnalysis, output: '', durationMs: Date.now() - started }
  }
  const request = {
    analysis, outDir, partName: args.partName || 'part', widthMm: args.widthMm, heightMm: args.heightMm,
    mmPerPixel: args.mmPerPixel, viewIndex: args.viewIndex || 0,
  }
  // 显式厚度只在调用方真正给出时透传；不传时交给 sketch_features.py 从侧视图推断或默认 3 mm。
  const explicitThickness = Number(args.thickness)
  if (Number.isFinite(explicitThickness) && explicitThickness > 0) request.thickness = explicitThickness
  if (sideAnalysis) request.sideAnalysis = sideAnalysis
  if (Number.isFinite(Number(args.sideViewIndex))) request.sideViewIndex = Number(args.sideViewIndex)
  if (Number.isFinite(Number(args.sideKnownWidthMm)) && Number(args.sideKnownWidthMm) > 0) request.sideKnownWidthMm = Number(args.sideKnownWidthMm)
  const requestPath = path.join(outDir, 'sketch-features-request.json')
  await fsp.mkdir(outDir, { recursive: true })
  await fsp.writeFile(requestPath, JSON.stringify(request, null, 2))
  const run = await runProcess(python, [path.join(pluginDir, 'host', 'sketch_features.py'), requestPath], 120000)
  const result = parseResult(run.stdout, 'IMAGE_CAD_SKETCH_FEATURES_RESULT ')
  if (!result || !result.ok) return { ok: false, error: '约束草图转特征失败：' + (run.stderr.slice(-600) || 'unknown'), output: run.stderr.slice(-1000), durationMs: Date.now() - started }
  const file = path.join(outDir, 'features.json')
  const circleFilter = result.circleFilter || {}
  const thicknessInfo = result.thickness || {}
  const thicknessSourceLabel = { explicit: '调用方显式指定', side_view: '侧视图推断', default: '默认值（必须人工确认）' }[thicknessInfo.source] || String(thicknessInfo.source || '未知')
  const output = [
    '约束草图 → 参数化特征完成。',
    '零件：' + result.part.id + '，尺寸：' + JSON.stringify(result.part.dimensions),
    '特征：' + result.part.features.map((feature) => feature.op).join(', '),
    '圆校验：分析圆 ' + String(circleFilter.inputCircles ?? '?') + ' 个（板内 ' + String(circleFilter.insideProfileCircles ?? '?') + '）→ 保留孔 ' + String(circleFilter.kept ?? '?') + ' 个，过滤 ' + String((circleFilter.dropped || []).length) + ' 个' +
      ((circleFilter.dropped || []).length ? '（' + Array.from(new Set((circleFilter.dropped || []).map((item) => item.reason))).join('、') + '）' : ''),
    '厚度：' + String(thicknessInfo.value ?? '?') + ' mm（来源：' + thicknessSourceLabel + '）' +
      (thicknessInfo.source === 'side_view' && thicknessInfo.sideView ? '，侧视图厚度 ' + String(thicknessInfo.sideView.thicknessPx) + ' px @ ' + String(thicknessInfo.sideView.sideMmPerPixel) + ' mm/px' : ''),
    '边缘支撑校验：' + (circleFilter.edgeChecked ? '已开启（Canny 圆周采样）' : '未开启（缺 Canny 边缘图）'),
    '校准：' + (result.calibrated ? '是' : '否（禁止制造）'),
    '警告：' + ((result.warnings || []).join('；') || '无'),
    '输出：' + path.relative(workspace, file),
    '下一步：把 part 放入 spec.part_specs，再调用 image_cad_generate；必须人工确认轮廓和尺寸。',
  ].join('\n')
  return { ok: true, output, durationMs: Date.now() - started, payload: result, deliverables: fs.existsSync(file) ? [deliverable(file)].filter(Boolean) : [] }
}

async function compareHlr(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, error: '缺少会话工作区', output: '', durationMs: Date.now() - started }
  const project = args.project ? (path.isAbsolute(args.project) ? args.project : path.join(workspace, args.project)) : ''
  const assembly = args.assembly ? resolveInput(args.assembly, workspace) : (project ? path.join(project, '3d', 'assembly.step') : null)
  const analysis = args.analysis ? (path.isAbsolute(args.analysis) ? args.analysis : path.join(workspace, args.analysis)) : (project ? path.join(project, 'analysis', 'analysis.json') : null)
  if (!assembly || !fs.existsSync(assembly)) return { ok: false, error: '找不到装配 STEP', output: '', durationMs: Date.now() - started }
  if (!analysis || !fs.existsSync(analysis)) return { ok: false, error: '找不到 analysis.json', output: '', durationMs: Date.now() - started }
  const python = resolvePython(config, loggerOf(ctx))
  if (!python) return { ok: false, error: '未找到可导入 cadquery/OCP/ezdxf/cv2 的 Python', output: '', durationMs: Date.now() - started }
  const outDir = args.outDir ? (path.isAbsolute(args.outDir) ? args.outDir : path.join(workspace, args.outDir)) : path.join(project || path.dirname(assembly), 'verify')
  await fsp.mkdir(outDir, { recursive: true })
  const requestPath = path.join(outDir, 'hlr-compare-request.json')
  await fsp.writeFile(requestPath, JSON.stringify({ assembly, analysis, outDir,
    chamferThreshold: args.chamferThreshold || 0.12, iouThreshold: args.iouThreshold || 0.03 }, null, 2))
  const run = await runProcess(python, [path.join(pluginDir, 'host', 'compare_hlr.py'), requestPath], 180000)
  const report = parseResult(run.stdout, 'IMAGE_CAD_HLR_COMPARE_RESULT ')
  if (!report || !report.ok) return { ok: false, error: 'HLR 对比失败：' + (run.stderr.slice(-600) || 'unknown'), output: run.stderr.slice(-1000), durationMs: Date.now() - started }
  const file = path.join(outDir, 'hlr-compare.json')
  const output = [
    report.rollback ? 'HLR 对比触发回退。' : report.needsReview ? 'HLR 对比需要人工复核。' : 'HLR 对比通过。',
    '最佳视图：' + report.bestView + '，源视图：' + (report.best?.sourceView || 'unknown'),
    'Chamfer：' + report.best?.chamfer + '，IoU：' + report.best?.iou,
    '对齐：旋转 ' + String(report.best?.rotation || 0) + '°，镜像 ' + String(report.best?.mirror || false),
    '差异区域：缺失 ' + String(report.best?.missingRegions?.length || 0) + '，多余 ' + String(report.best?.extraRegions?.length || 0),
    '建议：' + ((report.repairHints || []).join('；') || '无'),
    '阈值：Chamfer ' + report.thresholds?.chamfer + '，IoU ' + report.thresholds?.iou,
    '说明：' + report.note,
    '报告：' + path.relative(workspace, file),
  ].join('\n')
  return { ok: true, output, durationMs: Date.now() - started, report, deliverables: fs.existsSync(file) ? [deliverable(file)].filter(Boolean) : [] }
}

async function correspondProject(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, error: '缺少会话工作区', output: '', durationMs: Date.now() - started }
  const project = args.project ? (path.isAbsolute(args.project) ? args.project : path.join(workspace, args.project)) : ''
  const assembly = args.assembly ? resolveInput(args.assembly, workspace) : (project ? path.join(project, '3d', 'assembly.step') : null)
  const analysis = args.analysis ? (path.isAbsolute(args.analysis) ? args.analysis : path.join(workspace, args.analysis)) : (project ? path.join(project, 'analysis', 'analysis.json') : null)
  if (!assembly || !fs.existsSync(assembly)) return { ok: false, error: '找不到装配 STEP', output: '', durationMs: Date.now() - started }
  if (!analysis || !fs.existsSync(analysis)) return { ok: false, error: '找不到 analysis.json', output: '', durationMs: Date.now() - started }
  const python = resolvePython(config, loggerOf(ctx))
  if (!python) return { ok: false, error: '未找到可导入 cadquery/OCP/ezdxf/cv2 的 Python', output: '', durationMs: Date.now() - started }
  const outDir = args.outDir ? (path.isAbsolute(args.outDir) ? args.outDir : path.join(workspace, args.outDir)) : path.join(project || path.dirname(assembly), 'verify')
  await fsp.mkdir(outDir, { recursive: true })
  const requestPath = path.join(outDir, 'correspond-request.json')
  await fsp.writeFile(requestPath, JSON.stringify({ assembly, analysis, outDir }, null, 2))
  const run = await runProcess(python, [path.join(pluginDir, 'host', 'correspond.py'), requestPath], 120000)
  const report = parseResult(run.stdout, 'IMAGE_CAD_CORRESPOND_RESULT ')
  if (!report || !report.ok) return { ok: false, error: '边缘对应失败：' + (run.stderr.slice(-600) || 'unknown'), output: run.stderr.slice(-1000), durationMs: Date.now() - started }
  const file = path.join(outDir, 'correspondence.json')
  const output = [
    '视图：' + report.view,
    '匹配：' + report.matched + '，缺失：' + report.missing + '，多余：' + report.extra,
    '比例差：' + report.scaleRatio,
    '建议：' + ((report.repairHints || []).join('；') || '无'),
    '报告：' + path.relative(workspace, file),
  ].join('\n')
  return { ok: true, output, durationMs: Date.now() - started, report, deliverables: fs.existsSync(file) ? [deliverable(file)].filter(Boolean) : [] }
}

async function mapDefects(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, error: '缺少会话工作区', output: '', durationMs: Date.now() - started }
  const project = args.project ? (path.isAbsolute(args.project) ? args.project : path.join(workspace, args.project)) : ''
  const analysis = args.analysis ? (path.isAbsolute(args.analysis) ? args.analysis : path.join(workspace, args.analysis)) : (project ? path.join(project, 'analysis', 'analysis.json') : null)
  const correspondence = args.correspondence ? (path.isAbsolute(args.correspondence) ? args.correspondence : path.join(workspace, args.correspondence)) : (project ? path.join(project, 'verify', 'correspondence.json') : null)
  if (!analysis || !fs.existsSync(analysis)) return { ok: false, error: '找不到 analysis.json', output: '', durationMs: Date.now() - started }
  if (!correspondence || !fs.existsSync(correspondence)) return { ok: false, error: '找不到 correspondence.json', output: '', durationMs: Date.now() - started }
  const python = resolvePython(config, loggerOf(ctx))
  if (!python) return { ok: false, error: '未找到可导入 cadquery/OCP/ezdxf/cv2 的 Python', output: '', durationMs: Date.now() - started }
  const outDir = args.outDir ? (path.isAbsolute(args.outDir) ? args.outDir : path.join(workspace, args.outDir)) : path.dirname(correspondence)
  await fsp.mkdir(outDir, { recursive: true })
  const requestPath = path.join(outDir, 'defects-request.json')
  await fsp.writeFile(requestPath, JSON.stringify({ analysis, correspondence, outDir }, null, 2))
  const run = await runProcess(python, [path.join(pluginDir, 'host', 'defect_map.py'), requestPath], 120000)
  const report = parseResult(run.stdout, 'IMAGE_CAD_DEFECTS_RESULT ')
  if (!report || !report.ok) return { ok: false, error: '缺陷分类失败：' + (run.stderr.slice(-600) || 'unknown'), output: run.stderr.slice(-1000), durationMs: Date.now() - started }
  const file = path.join(outDir, 'defects.json')
  const output = [
    '缺陷视图：' + report.view,
    '孔/圆缺失：' + report.counts.hole_or_circle_missing,
    '轮廓缺失：' + report.counts.profile_edge_missing,
    '多余边：' + report.counts.extra_edge,
    '修复计划：' + ((report.repairPlan || []).map((item) => item.op).join('；') || '无'),
    '自动拓扑修改：否（需用户确认）',
    '报告：' + path.relative(workspace, file),
  ].join('\n')
  return { ok: true, output, durationMs: Date.now() - started, report, deliverables: fs.existsSync(file) ? [deliverable(file)].filter(Boolean) : [] }
}

async function repairProject(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, error: '缺少会话工作区', output: '', durationMs: Date.now() - started }
  const project = args.project ? (path.isAbsolute(args.project) ? args.project : path.join(workspace, args.project)) : ''
  let spec = args.spec && typeof args.spec === 'object' ? args.spec : null
  if (!spec && project) {
    const specPath = path.join(project, 'spec.json')
    if (fs.existsSync(specPath)) spec = JSON.parse(await fsp.readFile(specPath, 'utf8')).spec || null
  }
  if (!spec) return { ok: false, error: '缺少 spec', output: '', durationMs: Date.now() - started }
  const correspondencePath = args.correspondence ? (path.isAbsolute(args.correspondence) ? args.correspondence : path.join(workspace, args.correspondence)) : (project ? path.join(project, 'verify', 'correspondence.json') : null)
  const defectsPath = args.defects ? (path.isAbsolute(args.defects) ? args.defects : path.join(workspace, args.defects)) : (project ? path.join(project, 'verify', 'defects.json') : null)
  if (!correspondencePath || !fs.existsSync(correspondencePath)) return { ok: false, error: '找不到 correspondence.json', output: '', durationMs: Date.now() - started }
  const correspondence = JSON.parse(await fsp.readFile(correspondencePath, 'utf8'))
  const defects = defectsPath && fs.existsSync(defectsPath) ? JSON.parse(await fsp.readFile(defectsPath, 'utf8')) : {}
  const repaired = repairSpec(spec, correspondence, defects)
  const outDir = args.outDir ? (path.isAbsolute(args.outDir) ? args.outDir : path.join(workspace, args.outDir)) : (project ? path.join(project, 'verify') : path.dirname(correspondencePath))
  await fsp.mkdir(outDir, { recursive: true })
  const file = path.join(outDir, 'repair.json')
  const repairedPath = path.join(outDir, 'spec.repaired.json')
  const payload = { ok: true, ...repaired }
  await fsp.writeFile(file, JSON.stringify(payload, null, 2))
  await fsp.writeFile(repairedPath, JSON.stringify(repaired.spec, null, 2))
  const output = [
    '修复计划：' + (repaired.changes.map((item) => item.op + ' ' + (item.factor || '')).join('；') || '无参数修改'),
    '未解决缺陷：' + (repaired.unresolved.map((item) => item.kind + '×' + item.count).join('；') || '无'),
    '自动拓扑修改：否',
    '修复后 spec：' + path.relative(workspace, repairedPath),
    '下一步：审核 spec.repaired.json 后重新调用 image_cad_generate。',
  ].join('\n')
  return { ok: true, output, durationMs: Date.now() - started, payload, deliverables: [deliverable(file), deliverable(repairedPath)].filter(Boolean) }
}

async function optimizeProject(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, error: '缺少会话工作区', output: '', durationMs: Date.now() - started }
  const name = safeName(args.name || 'image-cad')
  const project = path.join(workspace, 'image-cad', name)
  if (!fs.existsSync(project)) return { ok: false, error: '项目不存在：' + path.relative(workspace, project), output: '', durationMs: Date.now() - started }
  const sourceDir = path.join(project, 'source')
  const image = args.image ? resolveInput(args.image, workspace) : (fs.existsSync(sourceDir) ? (fs.readdirSync(sourceDir).filter((entry) => /\.(png|jpe?g|webp|bmp)$/i.test(entry)).map((entry) => path.join(sourceDir, entry))[0] || null) : null)
  if (!image) return { ok: false, error: '找不到源图片', output: '', durationMs: Date.now() - started }
  let currentSpec = args.spec && typeof args.spec === 'object' ? args.spec : null
  if (!currentSpec && fs.existsSync(path.join(project, 'spec.json'))) currentSpec = JSON.parse(await fsp.readFile(path.join(project, 'spec.json'), 'utf8')).spec || null
  if (!currentSpec) return { ok: false, error: '找不到 spec.json 中的 spec', output: '', durationMs: Date.now() - started }
  const maxIterations = Math.max(1, Math.min(5, Number(args.maxIterations) || 3))
  const history = []
  let lastGenerate = null
  let lastRepair = null
  let stopReason = 'max_iterations'
  for (let iteration = 1; iteration <= maxIterations; iteration += 1) {
    ctx?.onPhase?.('running', '迭代 ' + iteration + '/' + maxIterations + '：生成与对比…')
    lastGenerate = await generate({ image, name, spec: currentSpec, formats2d: args.formats2d || ['png', 'dxf'], paper: args.paper || 'auto' }, ctx, config, pluginDir)
    if (!lastGenerate.ok) { history.push({ iteration, stage: 'generate', ok: false, error: lastGenerate.error }); stopReason = 'generate_failed'; break }
    lastRepair = await repairProject({ project: path.relative(workspace, project) }, ctx, config, pluginDir)
    if (!lastRepair.ok) { history.push({ iteration, stage: 'repair', ok: false, error: lastRepair.error }); stopReason = 'repair_failed'; break }
    history.push({ iteration, ok: true, changes: lastRepair.payload.changes, unresolved: lastRepair.payload.unresolved })
    if (!lastRepair.payload.changes.length) { stopReason = 'no_parameter_change'; break }
    if (!lastRepair.payload.autoApplicable) { stopReason = 'topology_requires_user'; break }
    if (lastRepair.payload.unresolved.length && args.stopOnUnresolved !== false) { stopReason = 'unresolved_defects'; break }
    currentSpec = lastRepair.payload.spec
  }
  const report = { ok: true, name, iterations: history.length, history, stopReason,
    finalSpec: currentSpec, lastGenerate: lastGenerate?.output?.slice(-1200), lastRepair: lastRepair?.output?.slice(-1200) }
  const file = path.join(project, 'verify', 'optimize.json')
  await fsp.mkdir(path.dirname(file), { recursive: true })
  await fsp.writeFile(file, JSON.stringify(report, null, 2))
  const output = ['自动优化结束：' + stopReason,
    '迭代次数：' + history.length,
    ...history.map((item) => '第 ' + item.iteration + ' 轮：' + (item.ok ? '修改 ' + (item.changes?.length || 0) + ' 项' : item.error)),
    '报告：' + path.relative(workspace, file),
    '注意：自动优化只做参数缩放；孔/轮廓/拓扑缺陷仍保留给用户确认。'].join('\n')
  return { ok: true, output, durationMs: Date.now() - started, report, deliverables: [deliverable(file)].filter(Boolean) }
}

async function generate(args, ctx, config, pluginDir) {
  const started = Date.now()
  const workspace = ctx && typeof ctx.workspacePath === 'string' ? ctx.workspacePath : ''
  if (!workspace) return { ok: false, error: '缺少会话工作区', output: '', durationMs: Date.now() - started }
  if (ctx && ctx.permission === 'readonly') return { ok: false, error: '当前为只读权限，无法写入图片 CAD 工程', output: '', durationMs: Date.now() - started }
  const image = resolveInput(args.image, workspace)
  if (!image) return { ok: false, error: '找不到图片：' + String(args.image || ''), output: '', durationMs: Date.now() - started }
  const name = safeName(args.name || 'image-cad')
  const partSpecs = args.spec && Array.isArray(args.spec.part_specs) ? args.spec.part_specs : []
  let parts = Array.isArray(args.parts) ? args.parts : []
  if (parts.length === 0 && partSpecs.length) {
    try {
      parts = partSpecs.map((part) => ({ name: part.id || part.name, script: featureScript(part) }))
    } catch (error) {
      return { ok: false, error: '参数化特征生成失败：' + String(error.message || error), output: '', durationMs: Date.now() - started }
    }
  }
  if (parts.length === 0) return { ok: false, error: 'parts 为空：至少需要一个 CadQuery 脚本或 spec.part_specs 特征图', output: '', durationMs: Date.now() - started }
  for (const part of parts) {
    if (!part || typeof part.script !== 'string' || part.script.length > MAX_SCRIPT) return { ok: false, error: '零件脚本为空或过长', output: '', durationMs: Date.now() - started }
  }
  const python = resolvePython(config, loggerOf(ctx))
  if (!python) return { ok: false, error: '未找到可导入 cadquery/OCP/ezdxf 的 Python', output: '', durationMs: Date.now() - started }
  const project = path.join(workspace, 'image-cad', name)
  await fsp.mkdir(path.join(project, 'source'), { recursive: true })
  await fsp.mkdir(path.join(project, 'scripts'), { recursive: true })
  await fsp.mkdir(path.join(project, '3d'), { recursive: true })
  await fsp.copyFile(image, path.join(project, 'source', path.basename(image)))
  const spec = args.spec && typeof args.spec === 'object' ? args.spec : {}
  const product = spec.product && typeof spec.product === 'object' ? spec.product : null
  const partType = String((product && (product.family || product.type)) || spec.part_type || '').trim()
  const confidence = String((product && product.confidence) || spec.confidence || '').toLowerCase()
  if (!partType) return { ok: false, error: 'spec.part_type 缺失：必须先识别零件类型，不能直接猜结构', output: '', durationMs: Date.now() - started }
  if (!['high', 'medium', 'low'].includes(confidence)) return { ok: false, error: 'spec.confidence 必须是 high / medium / low', output: '', durationMs: Date.now() - started }
  if (confidence !== 'high' && spec.confirmed !== true) {
    return { ok: false, error: '图片识别置信度为 ' + confidence + '，必须先向用户确认零件类型和关键尺寸，再把 spec.confirmed 设为 true。禁止直接按猜测建模。', output: '', durationMs: Date.now() - started }
  }
  if (/hinge|合页|铰链/i.test(partType)) {
    const hinge = spec.hinge && typeof spec.hinge === 'object' ? spec.hinge : {}
    const required = ['hinge_type', 'leaf_length', 'leaf_width', 'leaf_thickness', 'pin_diameter', 'knuckle_count', 'hole_diameter', 'hole_spacing', 'hole_count']
    const missing = required.filter((key) => hinge[key] === undefined || hinge[key] === null || hinge[key] === '')
    if (missing.length) return { ok: false, error: '合页/铰链不能直接猜结构。请先确认类型、叶片长宽厚、销径、节数、孔径、孔距、孔数，并写入 spec.hinge；缺少：' + missing.join('、'), output: '', durationMs: Date.now() - started }
  }

  const dimensions = spec.dimensions
  if (!dimensions || (typeof dimensions !== 'object') || Array.isArray(dimensions) || Object.keys(dimensions).length === 0) {
    return { ok: false, error: 'spec.dimensions 为空：必须先取得或明确估算尺寸，并让用户确认', output: '', durationMs: Date.now() - started }
  }
  const specReport = validateImageSpec(spec)
  if (!specReport.ok) return { ok: false, error: '产品/零件/装配结构校验失败：' + specReport.errors.join('；'), output: '', durationMs: Date.now() - started }

  await fsp.writeFile(path.join(project, 'spec.json'), JSON.stringify({ name, image: 'source/' + path.basename(image), spec, parts: parts.map((part) => part.name), createdAt: new Date().toISOString() }, null, 2))
  const requestParts = []
  for (let index = 0; index < parts.length; index += 1) {
    const part = parts[index]
    const partName = safeName(part.name || ('part' + (index + 1)))
    await fsp.writeFile(path.join(project, 'scripts', partName + '.py'), String(part.script))
    requestParts.push({ name: partName, script: String(part.script) })
  }
  const requestPath = path.join(project, 'build-request.json')
  await fsp.writeFile(requestPath, JSON.stringify({ outDir: path.join(project, '3d'), parts: requestParts }, null, 2))
  ctx?.onPhase?.('running', '构建 ' + parts.length + ' 个零件…')
  const timeout = Math.max(30, Math.min(900, Number(args.timeoutSeconds || (config && config.timeoutSeconds) || DEFAULT_TIMEOUT) || DEFAULT_TIMEOUT)) * 1000
  const build = await runProcess(python, [path.join(pluginDir, 'host', 'builder.py'), requestPath], timeout)
  const built = parseResult(build.stdout, BUILD_RESULT)
  if (built && built.checks && built.checks.valid === false) return { ok: false, error: '3D 几何自检失败：B-Rep 无效，已停止生成 2D', output: JSON.stringify(built.checks), durationMs: Date.now() - started }
  if (!built || !built.ok || !built.assembly) return { ok: false, error: '3D 构件失败：' + ((built && built.warnings && built.warnings.join('；')) || build.stderr.slice(-600) || 'unknown error'), output: build.stderr.slice(-1200), durationMs: Date.now() - started }
  const files = []
  for (const part of built.parts || []) { if (part.step) files.push(part.step); if (part.stl) files.push(part.stl) }
  files.push(built.assembly)
  let drawingFiles = []
  const runner = resolveCadConvertRunner(ctx, config)
  if (runner) {
    ctx?.onPhase?.('running', '生成完整六视图与零件图…')
    const drawRequest = {
      op: '3d_to_2d', input: built.assembly, outDir: path.join(project, '2d'), name: name + '-drawings',
      formats: Array.isArray(args.formats2d) && args.formats2d.length ? args.formats2d : ['pdf', 'dxf', 'svg', 'png'],
      sheet: args.sheet || 'combined', paper: args.paper || 'auto',
      views: ['front', 'top', 'right', 'left', 'back', 'bottom'], partViews: ['front', 'top', 'right', 'iso'],
      includeParts: true, maxParts: 64, includeHidden: true, includeDimensions: true, includeBalloons: true,
      title: args.title || name, drawingNumber: args.drawingNumber || ('IMG-' + Date.now().toString(36).toUpperCase()), projection: 'first',
    }
    const draw = await runProcess(python, [runner], timeout, JSON.stringify(drawRequest) + '\n')
    const result = parseResult(draw.stdout, CONVERT_RESULT)
    if (result && result.ok) drawingFiles = (result.files || []).map((item) => typeof item === 'string' ? item : item.path).filter(Boolean)
    else (built.warnings || []).push('2D 图纸生成失败：' + ((result && result.error) || draw.stderr.slice(-300)))
  } else (built.warnings || []).push('未找到 fabbox-cad-convert 插件，已生成 3D 但未生成 2D 图纸')
  files.push(...drawingFiles)
  const verification = await verifyProject({ project: path.relative(workspace, project), spec }, ctx, config, pluginDir)
  for (const item of verification.deliverables || []) if (item && item.path) files.push(item.path)
  if (!verification.ok) (built.warnings || []).push('验证未通过：' + (verification.error || '见 verification.json'))
  let comparison = null
  if (fs.existsSync(path.join(project, 'analysis', 'analysis.json'))) {
    comparison = await compareHlr({ project: path.relative(workspace, project) }, ctx, config, pluginDir)
    for (const item of comparison.deliverables || []) if (item && item.path) files.push(item.path)
    if (comparison.report && comparison.report.rollback) (built.warnings || []).push('HLR 对比触发回退：检查视图方向/轮廓是否匹配')
  }
  let correspondence = null
  if (fs.existsSync(path.join(project, 'analysis', 'analysis.json'))) {
    correspondence = await correspondProject({ project: path.relative(workspace, project) }, ctx, config, pluginDir)
    for (const item of correspondence.deliverables || []) if (item && item.path) files.push(item.path)
    if (correspondence.report && correspondence.report.needsReview) (built.warnings || []).push('边缘逐条对应存在差异：见 correspondence.json')
  }
  let defects = null
  if (correspondence?.report?.needsReview) {
    defects = await mapDefects({ project: path.relative(workspace, project) }, ctx, config, pluginDir)
    for (const item of defects.deliverables || []) if (item && item.path) files.push(item.path)
  }
  await fsp.writeFile(path.join(project, '审查说明.md'), [
    '# 图片转 CAD — 重建说明', '', '来源图片：source/' + path.basename(image), '',
    '## 结构化参数', JSON.stringify(spec, null, 2), '',
    '## 生成文件', ...files.map((file) => '- ' + path.relative(project, file)), '',
    '## 待人工确认', ...(Array.isArray(spec.unknowns) ? spec.unknowns.map((item) => '- ' + item) : ['- 尺寸、孔深、隐藏结构']), '',
    '图片推断参数必须经过工程审核；2D 图纸是 3D 重建的中间契约。',
    '', '## 验证', verification.output || '未执行',
    '', '## HLR 对比', comparison?.output || '未执行（缺少 analysis.json）',
    '', '## 边缘逐条对应', correspondence?.output || '未执行',
    '', '## 缺陷分类', defects?.output || '未执行',
  ].join('\n'))
  const output = ['图片转 CAD 已完成：', '', '3D：', ...files.filter((file) => /\.(step|stl)$/i.test(file)).map((file) => '- ' + path.relative(workspace, file)), '', '2D：', ...drawingFiles.map((file) => '- ' + path.relative(workspace, file)), '', '项目目录：' + path.relative(workspace, project), '', '3D 几何自检：', JSON.stringify(built.checks || {}, null, 2), '', '验证：', verification.output || '未执行', '', 'HLR 对比：', comparison?.output || '未执行', '', '边缘对应：', correspondence?.output || '未执行', '', '缺陷分类：', defects?.output || '未执行', '', '模型构建警告：', ...(built.warnings || ['无'])].join('\n')
  return { ok: true, output, durationMs: Date.now() - started, deliverables: files.map(deliverable).filter(Boolean) }
}

function registerTools(ctx, config, pluginDir) {
  const tools = ctx && ctx.tools ? ctx.tools : null
  if (!tools) return () => undefined
  const disposes = []
  disposes.push(tools.register({
    definition: {
      name: TOOL_OPTIMIZE,
      description: '自动闭环优化：生成 → verify/HLR对比/边缘对应/缺陷 → 参数修复 → 重新生成，最多 3 轮。只自动做参数缩放，孔/轮廓/拓扑缺陷停止并交用户确认。',
      parameters: { type: 'object', properties: { name: { type: 'string' }, image: { type: 'string' }, spec: { type: 'object' }, maxIterations: { type: 'number' }, stopOnUnresolved: { type: 'boolean' }, formats2d: { type: 'array', items: { type: 'string' } }, paper: { type: 'string' } }, required: ['name'], additionalProperties: false },
    },
    run: (args, runCtx) => optimizeProject(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: TOOL_REPAIR,
      description: '参数级修复计划：根据 correspondence/defects 对 spec 做保守参数调整（目前只做比例缩放），生成 repair.json 和 spec.repaired.json。拓扑增删不自动执行。',
      parameters: { type: 'object', properties: { project: { type: 'string' }, spec: { type: 'object' }, correspondence: { type: 'string' }, defects: { type: 'string' }, outDir: { type: 'string' } }, additionalProperties: false },
    },
    run: (args, runCtx) => repairProject(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: TOOL_DEFECTS,
      description: '把边缘逐条对应结果分类为特征缺陷：孔/圆缺失、轮廓缺失、多余边，并产生修复计划。拓扑修改不自动执行，必须用户确认。',
      parameters: { type: 'object', properties: { project: { type: 'string' }, analysis: { type: 'string' }, correspondence: { type: 'string' }, outDir: { type: 'string' } }, additionalProperties: false },
    },
    run: (args, runCtx) => mapDefects(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: TOOL_CORRESPOND,
      description: '逐条边缘对应：源线框线段与 HLR 投影线段按中点/角度/长度匹配，统计 matched/missing/extra、比例差，输出 correspondence.json 和修复建议。',
      parameters: { type: 'object', properties: { project: { type: 'string' }, assembly: { type: 'string' }, analysis: { type: 'string' }, outDir: { type: 'string' } }, additionalProperties: false },
    },
    run: (args, runCtx) => correspondProject(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: TOOL_COMPARE,
      description: '把生成 STEP 的六视图 HLR 投影与源线框/分析图对比：归一化边缘 Chamfer、轮廓 IoU、尺寸误差，判断是否需要回退。需要先有 analysis.json 和 assembly.step。',
      parameters: { type: 'object', properties: { project: { type: 'string' }, assembly: { type: 'string' }, analysis: { type: 'string' }, outDir: { type: 'string' }, chamferThreshold: { type: 'number' }, iouThreshold: { type: 'number' } }, additionalProperties: false },
    },
    run: (args, runCtx) => compareHlr(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: TOOL_SKETCH_FEATURES,
      description: '把 image_cad_analyze 的约束草图/最大闭合轮廓与内部圆转换为参数化特征图（extrude + hole）。必须提供 mmPerPixel 或 widthMm/heightMm 才有毫米校准；未校准结果禁止制造。会对圆做像素级校验（半径上限、圆周边缘支撑、同心去重），过滤尺寸线/引线造成的假孔。传 sideViewIndex（同一 analysis.json 的第二个视图）或 sideAnalysis（另一份 analysis.json）可用侧视图推断厚度；显式 thickness 优先。输出 features.json，供 image_cad_generate 使用。',
      parameters: { type: 'object', properties: {
        project: { type: 'string' },
        analysis: { type: 'string' },
        partName: { type: 'string' },
        widthMm: { type: 'number' },
        heightMm: { type: 'number' },
        mmPerPixel: { type: 'number' },
        thickness: { type: 'number', description: '显式厚度 mm；不传时若有侧视图则从侧视图推断，否则默认 3 mm 并告警' },
        viewIndex: { type: 'number', description: '主视图在 analysis.json 中的下标（默认 0）' },
        sideViewIndex: { type: 'number', description: '侧视图在 analysis.json 中的下标（多视图厚度推断）' },
        sideAnalysis: { type: 'string', description: '侧视图所在的另一份 analysis.json（与 sideViewIndex 二选一）' },
        sideKnownWidthMm: { type: 'number', description: '侧视图轮廓对应的已知实际宽度 mm（默认按主视图 widthMm 比例匹配）' },
        outDir: { type: 'string' },
      }, additionalProperties: false },
    },
    run: (args, runCtx) => sketchFeatures(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: TOOL_VERIFY,
      description: '验证图片 CAD 项目：检查装配 STEP 的 B-Rep 有效性、实体数、体积、包围盒、spec.dimensions 尺寸误差、2D 图纸文件和零件数。输出 verification.json/md；不通过时报告具体误差。',
      parameters: { type: 'object', properties: { project: { type: 'string' }, assembly: { type: 'string' }, drawingDir: { type: 'string' }, spec: { type: 'object' }, outDir: { type: 'string' } }, additionalProperties: false },
    },
    run: (args, runCtx) => verifyProject(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: TOOL_OCR,
      description: '图片 OCR（macOS Vision 优先，pytesseract 回退）：输出文字 + 像素包围盒 + 尺寸候选（长度/直径/半径/角度/螺纹）+ ocr_available。像素不是毫米，输出只作为尺寸候选；OCR 不可用时明确 ok=false 并给出安装指引，不伪造图上文字或尺寸。',
      parameters: { type: 'object', properties: {
        image: { type: 'string', description: '图片路径（工作区相对或绝对只读）。' },
        name: { type: 'string', description: 'OCR 项目名（默认取图片名）。' },
      }, required: ['image'], additionalProperties: false },
    },
    run: (args, runCtx) => runOcrTool(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: TOOL_TO_3D,
      description: '图片（截图/扫描图纸）→ 3D 最小确定性链路：像素轮廓/孔检测 + **显式毫米校准**（mmPerPixel / dpi / knownMm+knownPx / OCR 尺寸+线长 四选一，缺一不可）+ 板厚拉伸 → STEP/STL/PNG 叠图 + features.json + recon.json（bbox/体积/孔数/假设/needsReview）。无校准或板厚未知时直接 needsReview / 明确错误，不伪造毫米；照片没有标注比例尺时只能说明无法保证尺寸，禁止声称可制造。矢量图纸请优先 drawing_reconstruct。',
      parameters: { type: 'object', properties: {
        image: { type: 'string', description: '主视图图片（清晰的线稿/截图；照片无法保证尺寸）。' },
        calibration: { type: 'object', description: '显式毫米校准，四选一：{mode:"explicit",mmPerPixel:0.1} / {mode:"dpi",dpi:300} / {mode:"user",knownMm:100,knownPx:1000} / {mode:"ocr",knownMm:100,dimensionText:"100",knownPx:1000}。' },
        thickness: { type: 'number', description: '板厚 mm；不传时需 sideImage + sideMmPerPixel 从侧视图推断。' },
        sideImage: { type: 'string', description: '可选侧视图图片（多视图厚度融合）。' },
        sideMmPerPixel: { type: 'number', description: '侧视图自己的 mm/px 校准（与 sideImage 成对出现）。' },
        threshold: { type: 'number', description: '可选二值化阈值 0-255（默认 Otsu）。' },
        name: { type: 'string', description: '输出基名（默认取图片名）。' },
      }, required: ['image', 'calibration'], additionalProperties: false },
    },
    run: (args, runCtx) => imageTo3d(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: TOOL_ANALYZE,
      description: '图片线框与 2D 结构提取。对单张或多张图片做反色/CLAHE/自适应阈值/Canny/Hough 线段/Hough 圆/闭合轮廓，输出 analysis.json、wireframe.svg、wireframe.dxf 和 edges.png。它是几何提取，不是 CAD 猜测；像素尺寸不是毫米，必须继续做尺寸/视图/装配校验。',
      parameters: {
        type: 'object',
        properties: {
          image: { type: 'string', description: '单张图片' },
          images: { type: 'array', items: { type: 'string' }, description: '多视图图片' },
          name: { type: 'string', description: '分析项目名称' },
          removeText: { type: 'boolean', description: '尝试去除/忽略文字（当前无 OCR 时仅影响分析标记）' },
          timeoutSeconds: { type: 'number' },
        },
        additionalProperties: false,
      },
    },
    run: (args, runCtx) => analyzeImages(args || {}, runCtx, config, pluginDir),
  }))
  disposes.push(tools.register({
    definition: {
      name: 'image_cad_validate',
      description: '校验图片 CAD 的产品级/零件级/装配级结构：product、part_specs、assembly、mates、尺寸来源和置信度。生成 3D 前必须先通过；失败时返回具体缺失项。',
      parameters: { type: 'object', properties: { spec: { type: 'object' } }, required: ['spec'], additionalProperties: false },
    },
    run: (args) => {
      const report = validateImageSpec(args && args.spec)
      return { ok: report.ok, durationMs: 0, output: JSON.stringify(report, null, 2), error: report.ok ? undefined : report.errors.join('；') }
    },
  }))
  const catalog = tools.register({
    definition: {
      name: 'image_cad_catalog',
      description: '图片转 CAD 的标准零件识别目录。先调用它，确认零件属于哪一类、需要哪些参数，再填写 spec；不要凭一张渲染图直接发明结构。',
      parameters: { type: 'object', properties: {}, additionalProperties: false },
    },
    run: () => ({
      ok: true,
      durationMs: 0,
      output: [
        '标准零件识别目录（必须选择或说明“不属于标准件”）：',
        '',
        '合页 / 铰链：需要 类型（普通/脱卸/隐藏式）、片数、叶片长宽厚、销径、节数、孔径、孔距、孔数、是否沉头/键孔、开启角。',
        '支架 / 角码：需要 长宽厚、折弯边、孔径、孔位、折弯半径、材料。',
        '法兰 / 轴承座：需要 外径、内径、厚度、螺栓孔分布圆、孔数、孔径、凸台/止口。',
        '轴 / 销：需要 总长、各段直径与长度、倒角、键槽、螺纹、材料。',
        '齿轮 / 带轮：需要 模数/齿数、压力角、齿宽、轴孔、键槽、轮毂。',
        '板材 / 支架类：需要 长宽厚、轮廓、孔位、折弯、圆角。',
        '',
        '如果无法可靠分类：先 ask_user_question 问“这是什么零件/标准规格”，不要直接建模。',
        'spec 必填：part_type、confidence（high/medium/low）、dimensions、unknowns；非 high 必须用户确认后 confirmed=true。',
      ].join('\n'),
    }),
  })
  disposes.push(catalog)
  const main = tools.register({
    definition: {
      name: TOOL,
      description: '图片转 3D/2D 独立工作流：先读取图片并填写结构化 spec（尺寸/特征/未知项/置信度），为每个零件写 CadQuery 脚本（result 为实体），本工具构建 3D、合并装配，并调用 fabbox-cad-convert 生成完整六视图和每个零件 2D 图纸。最后必须 present 所有文件并让用户审核 2D 图。',
      parameters: {
        type: 'object',
        properties: {
          image: { type: 'string' },
          name: { type: 'string' },
          spec: { type: 'object' },
          parts: { type: 'array', items: { type: 'object', properties: { name: { type: 'string' }, script: { type: 'string' } }, required: ['name', 'script'] } },
          formats2d: { type: 'array', items: { type: 'string' } },
          sheet: { type: 'string' }, paper: { type: 'string' }, title: { type: 'string' }, drawingNumber: { type: 'string' }, timeoutSeconds: { type: 'number' },
        },
        required: ['image', 'name'], additionalProperties: false,
      },
    },
    run: (args, runCtx) => generate(args || {}, runCtx, config, pluginDir),
  })
  disposes.push(main)
  return () => { disposes.forEach((dispose) => { try { dispose() } catch {} }) }
}

export function apply(ctx, config) {
  const settings = config && typeof config === 'object' ? config : {}
  const logger = loggerOf(ctx)
  const pluginDir = ctx && typeof ctx.dir === 'string' ? ctx.dir : '.'
  const dispose = registerTools(ctx, settings, pluginDir)
  logger.info('图片转 3D/2D 插件已激活', { dir: pluginDir })
  return () => { try { dispose() } catch {} }
}
export default { apply }
