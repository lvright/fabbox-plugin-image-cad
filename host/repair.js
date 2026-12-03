const NUMERIC_DIMENSION_KEYS = ['x', 'y', 'z', 'length', 'width', 'height', 'thickness', 'diameter', 'radius']

function scaleNumber(value, factor) {
  return Number.isFinite(Number(value)) ? Number((Number(value) * factor).toFixed(4)) : value
}

function scalePoint(point, factor) {
  if (!Array.isArray(point)) return point
  return point.map((value) => scaleNumber(value, factor))
}

function scaleFeatures(features, factor) {
  return (Array.isArray(features) ? features : []).map((feature) => {
    const next = JSON.parse(JSON.stringify(feature))
    if (next.size) next.size = scalePoint(next.size, factor)
    if (next.origin) next.origin = scalePoint(next.origin, factor)
    if (next.center) next.center = scalePoint(next.center, factor)
    if (next.profile) next.profile = next.profile.map((point) => scalePoint(point, factor))
    if (next.diameter !== undefined) next.diameter = scaleNumber(next.diameter, factor)
    if (next.height !== undefined) next.height = scaleNumber(next.height, factor)
    if (next.depth !== undefined) next.depth = scaleNumber(next.depth, factor)
    if (next.length !== undefined) next.length = scaleNumber(next.length, factor)
    if (next.radius !== undefined) next.radius = scaleNumber(next.radius, factor)
    return next
  })
}

function scalePart(part, factor) {
  const next = JSON.parse(JSON.stringify(part))
  if (next.dimensions) {
    for (const key of NUMERIC_DIMENSION_KEYS) {
      if (next.dimensions[key] !== undefined) next.dimensions[key] = scaleNumber(next.dimensions[key], factor)
    }
  }
  next.features = scaleFeatures(next.features, factor)
  return next
}

/**
 * 只做保守的参数级修复：不自动增删拓扑，未解决的缺陷原样留在报告里。
 */
function repairSpec(spec, correspondence, defects) {
  const patched = JSON.parse(JSON.stringify(spec || {}))
  const changes = []
  const unresolved = []
  const ratio = Number(correspondence && correspondence.scaleRatio)
  if (Number.isFinite(ratio) && Math.abs(ratio - 1.0) > 0.08) {
    changes.push({ op: 'scale_model', factor: Number(ratio.toFixed(4)), reason: 'source/HLR matched-line scale ratio' })
    if (patched.dimensions) {
      for (const key of NUMERIC_DIMENSION_KEYS) {
        if (patched.dimensions[key] !== undefined) patched.dimensions[key] = scaleNumber(patched.dimensions[key], ratio)
      }
    }
    patched.part_specs = (Array.isArray(patched.part_specs) ? patched.part_specs : []).map((part) => scalePart(part, ratio))
  }
  const counts = defects && defects.counts ? defects.counts : {}
  if (counts.hole_or_circle_missing) unresolved.push({ kind: 'holes', count: counts.hole_or_circle_missing, action: '确认后增删孔特征' })
  if (counts.profile_edge_missing) unresolved.push({ kind: 'profile', count: counts.profile_edge_missing, action: '检查轮廓/隐藏边' })
  if (counts.extra_edge) unresolved.push({ kind: 'extra', count: counts.extra_edge, action: '检查多余特征/标注线' })
  patched.repairHistory = [...(Array.isArray(patched.repairHistory) ? patched.repairHistory : []), { at: new Date().toISOString(), changes }]
  return { spec: patched, changes, unresolved, autoApplicable: changes.length > 0, needsUserConfirmation: unresolved.length > 0 }
}

export { repairSpec }
