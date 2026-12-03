const FEATURE_OPS = new Set(['box', 'cylinder', 'extrude', 'hole', 'slot', 'fillet'])

function numberValue(value, fallback = 0) {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

function vectorValue(value, fallback = [0, 0, 0]) {
  if (!Array.isArray(value) || value.length < 2) return fallback
  return [numberValue(value[0]), numberValue(value[1]), numberValue(value[2], 0)]
}

function featureScript(part) {
  const name = String((part && (part.id || part.name)) || 'part')
  const features = part && Array.isArray(part.features) ? part.features : []
  const dims = part && part.dimensions && typeof part.dimensions === 'object' ? part.dimensions : {}
  const lines = []
  let hasBase = false
  for (const feature of features) {
    if (!feature || !FEATURE_OPS.has(String(feature.op || ''))) throw new Error(name + ': unsupported feature op ' + String(feature && feature.op))
    const op = String(feature.op || '')
    if (op === 'box') {
      const size = vectorValue(feature.size, [dims.x || dims.length || 10, dims.y || dims.width || 10, dims.z || dims.height || 10])
      const origin = vectorValue(feature.origin || feature.center, [0, 0, 0])
      lines.push('solid = cq.Workplane("XY").box(' + size[0] + ', ' + size[1] + ', ' + size[2] + ').translate((' + origin[0] + ', ' + origin[1] + ', ' + origin[2] + '))')
      hasBase = true
    } else if (op === 'cylinder') {
      const diameter = numberValue(feature.diameter || feature.d || dims.diameter || 10)
      const height = numberValue(feature.height || feature.h || dims.height || 10)
      const origin = vectorValue(feature.origin || feature.center, [0, 0, 0])
      lines.push('solid = cq.Workplane("XY").workplane(offset=' + origin[2] + ').center(' + origin[0] + ', ' + origin[1] + ').circle(' + (diameter / 2.0) + ').extrude(' + height + ')')
      hasBase = true
    } else if (op === 'extrude') {
      const profile = Array.isArray(feature.profile) ? feature.profile : []
      if (profile.length < 3) throw new Error(name + ': extrude profile needs >= 3 points')
      const points = profile.map((point) => '(' + numberValue(point[0]) + ', ' + numberValue(point[1]) + ')').join(', ')
      const height = numberValue(feature.height || dims.height || 10)
      const origin = vectorValue(feature.origin, [0, 0, 0])
      lines.push('solid = cq.Workplane("XY").polyline([' + points + ']).close().extrude(' + height + ').translate((' + origin[0] + ', ' + origin[1] + ', ' + origin[2] + '))')
      hasBase = true
    } else if (op === 'hole') {
      if (!hasBase) throw new Error(name + ': hole must follow a base feature')
      const diameter = numberValue(feature.diameter || feature.d || 5)
      const center = vectorValue(feature.center || feature.origin, [0, 0, 0])
      const depth = numberValue(feature.depth, 0)
      const cutter = 'cq.Workplane("XY").center(' + center[0] + ', ' + center[1] + ').circle(' + (diameter / 2.0) + ').extrude(' + (depth > 0 ? depth : 200) + ')'
      lines.push('solid = solid.cut(' + cutter + ')')
    } else if (op === 'slot') {
      if (!hasBase) throw new Error(name + ': slot must follow a base feature')
      const diameter = numberValue(feature.diameter || 5)
      const length = numberValue(feature.length || 10)
      const center = vectorValue(feature.center || feature.origin, [0, 0, 0])
      const cutter = 'cq.Workplane("XY").center(' + center[0] + ', ' + center[1] + ').slot2D(' + length + ', ' + diameter + ').extrude(200)'
      lines.push('solid = solid.cut(' + cutter + ')')
    } else if (op === 'fillet') {
      if (!hasBase) throw new Error(name + ': fillet must follow a base feature')
      const radius = numberValue(feature.radius || 1)
      lines.push('solid = solid.edges().fillet(' + radius + ')')
    }
  }
  if (!lines.length) {
    const size = [dims.x || dims.length || 10, dims.y || dims.width || 10, dims.z || dims.height || 10]
    lines.push('solid = cq.Workplane("XY").box(' + size[0] + ', ' + size[1] + ', ' + size[2] + ')')
  }
  lines.push('result = solid')
  return lines.join('\n')
}

export { FEATURE_OPS, featureScript }
