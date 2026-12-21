import test from 'node:test'
import assert from 'node:assert/strict'
import postcss from 'postcss'
import { desktopCss } from '../build/desktopCss.mjs'

const processCss = css => postcss([desktopCss(':root { --primary: #1677ff; --card: #ffffff }')])
  .process(css, { from: 'desktop.css' }).root

test('Flex 间距按主轴和双值 gap 生成，网格和现代浏览器无需额外边距', () => {
  const root = processCss(`
    .row, .actions { display: inline-flex; gap: 4px 8px }
    .stack { display: flex; flex-direction: column; gap: 6px 12px }
    .grid { display: grid; gap: 8px }
    .gap-2 { gap: var(--sp-2) }
  `)
  const margins = []
  root.walkDecls(/^margin-/, decl => {
    assert.ok(decl.source?.input.file, 'Vite 解析资源需要来源文件')
    assert.ok(decl.parent.selectors.every(s => s.startsWith('.no-flex-gap ') &&
      s.endsWith('> :not(dialog):not(:last-child)')), '弹窗脱离 Flex 排版，需要保留自动居中边距')
    margins.push([decl.prop, decl.value])
  })
  assert.deepEqual(margins, [['margin-right', '8px'], ['margin-bottom', '6px'], ['margin-right', 'var(--sp-2)']])
  assert.match(root.toString(), /\.no-flex-gap \.flex\.gap-2/)
})

test('大屏保留原始容器断点，旧版能按视口计算字号、弹窗高度和三栏布局', () => {
  const root = processCss(`
    .screen { --title: clamp(1rem, 1.5cqi, 2rem); height: calc(100dvh - var(--header)); }
    .row { display: flex; gap: clamp(8px, .6cqi, 14px) }
    @media (min-height: 700px) {
      @container (min-width: 920px) { .overview { grid-template-columns: repeat(3, 1fr) } }
    }
    @container card (max-width: 320px) { .name { display: none } }
  `)
  const css = root.toString()
  assert.match(css, /--title: clamp\(1rem, 1\.5cqi, 2rem\)/)
  assert.match(css, /1\.5 \* var\(--screen-vw, 1vw\)/)
  assert.match(css, /margin-right:[^;{}]*\.6 \* var\(--screen-vw, 1vw\)/)
  assert.match(css, /height: calc\(100vh - var\(--header\)\)/)
  assert.match(css, /@container \(min-width: 920px\)/)
  assert.match(css, /@supports not \(container-type: inline-size\)\s*\{\s*@media \(min-width: 920px\)/)
  assert.doesNotMatch(css, /@media (?:card )?\(max-width: 320px\)/)
})

test('颜色回退保留透明度、主题变量与原有动画，关键帧内不会出现非法条件规则', () => {
  const root = processCss(`
    .tag { --accent: color-mix(in srgb, var(--primary) 50%, var(--card)); }
    @keyframes pulse {
      0% { box-shadow: none }
      50% { box-shadow: 0 0 0 3px color-mix(in srgb, var(--primary) 28%, transparent) }
    }
  `)
  root.walkAtRules('keyframes', frames => {
    assert.ok(frames.nodes.every(frame => frame.type === 'rule'))
  })
  assert.match(root.toString(), /--accent: rgb\(139,187,255\)/)
  assert.match(root.toString(), /0 0 0 3px rgba\(22,119,255,0.28\)/)
  assert.match(root.toString(), /color-mix\(in srgb, var\(--primary\) 28%, transparent\)/)
})

test('未识别的动画色彩不会递归生成重复关键帧，逻辑边距保留原值和长写', () => {
  const root = processCss(`
    @keyframes other { to { color: color-mix(in oklab, red, blue) } }
    .panel { margin-inline: auto; padding-block: 3px 6px }
  `)
  assert.equal(root.nodes.length, 2)
  assert.equal(root.first.name, 'keyframes')
  assert.deepEqual(root.last.nodes.map(d => [d.prop, d.value]), [
    ['margin-inline-start', 'auto'], ['margin-inline-end', 'auto'], ['margin-inline', 'auto'],
    ['padding-block-start', '3px'], ['padding-block-end', '6px'], ['padding-block', '3px 6px']
  ])
})
