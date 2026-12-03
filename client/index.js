window.__ModuleLoader__.load({
  id: 'fabbox-image-cad',
  factory(require) {
    var React = require('react')
    var h = React.createElement
    var PLUGIN_ID = 'fabbox-image-cad'
    var LABEL = '图片转 CAD'

    function Page() {
      var steps = [
        ['1', '读图', '识别 2D 工程图或 3D 渲染图；输出尺寸、特征、未知项和置信度。'],
        ['2', '先出 2D', '生成完整六视图、每个零件分图、图框、标题栏和尺寸/气泡标注。'],
        ['3', '审核 2D', '把 2D 图作为中间契约，人工修正比例、孔径、孔深和隐藏结构。'],
        ['4', '再建 3D', '用 CadQuery 参数化脚本建模，合并装配体并反向生成 2D 校核。']
      ]
      return h('div', { style: { height: '100%', overflow: 'auto', padding: '28px 32px', color: 'var(--ink)' } },
        h('div', { style: { maxWidth: '860px', margin: '0 auto' } },
          h('div', { style: { fontSize: '12px', color: 'var(--ink-4)', letterSpacing: '0.04em' } }, 'IMAGE → SPEC → 2D → 3D'),
          h('h1', { style: { margin: '6px 0 8px', fontSize: '24px', fontWeight: 650 } }, '图片转 3D / 2D 工作台'),
          h('p', { style: { margin: '0 0 22px', maxWidth: '680px', color: 'var(--ink-3)', fontSize: '13px', lineHeight: 1.8 } }, '独立插件：不直接从像素猜 3D，而是先把图片分析成结构化参数，生成完整 2D 图纸供审核，再由 2D/参数生成 3D。'),
          h('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit,minmax(190px,1fr))', gap: '10px' } },
            steps.map(function (step) {
              return h('div', { key: step[0], style: { border: '1px solid var(--line)', borderRadius: '10px', padding: '14px', background: 'var(--surface)' } },
                h('div', { style: { display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '8px' } },
                  h('span', { style: { width: '22px', height: '22px', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', borderRadius: '6px', background: 'var(--accent-soft)', color: 'var(--accent-strong)', fontSize: '11px', fontWeight: 600 } }, step[0]),
                  h('span', { style: { fontSize: '13px', fontWeight: 600 } }, step[1])),
                h('div', { style: { fontSize: '12px', lineHeight: 1.7, color: 'var(--ink-3)' } }, step[2]))
            })),
          h('div', { style: { marginTop: '20px', padding: '14px 16px', borderRadius: '10px', border: '1px solid var(--line)', background: 'var(--surface-muted)', fontSize: '12px', lineHeight: 1.8, color: 'var(--ink-2)' } },
            h('div', { style: { fontWeight: 600, color: 'var(--ink)', marginBottom: '4px' } }, '使用方式'),
            h('div', {}, '在对话中上传图片，并要求使用 image_cad_generate：提供图片、结构化 spec 和每个零件的 CadQuery 脚本。插件会输出 3D、完整六视图、零件图和审核说明。')),
          h('div', { style: { marginTop: '12px', fontSize: '11.5px', color: 'var(--ink-4)' } }, '注意：单张图片无法精确恢复隐藏结构；必须审核生成的 2D 尺寸后再用于制造。')))
    }

    function Icon(p) {
      var size = p && p.size ? p.size : 16
      return h('svg', { width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.8, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true' },
        h('rect', { x: 3, y: 3, width: 18, height: 18, rx: 2 }),
        h('circle', { cx: 9, cy: 9, r: 2 }),
        h('path', { d: 'm21 15-3.9-3.9a2 2 0 0 0-2.8 0L6 21' }))
    }

    function apply(ctx) {
      var disposers = []
      var slots = ctx && ctx.slots
      if (slots && typeof slots.register === 'function') {
        disposers.push(slots.register({ name: 'main', id: PLUGIN_ID + '-page', key: PLUGIN_ID, order: 40 }, Page))
      }
      return function () { disposers.forEach(function (dispose) { try { dispose() } catch (error) {} }) }
    }
    return { apply: apply }
  }
})
