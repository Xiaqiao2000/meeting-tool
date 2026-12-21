import { atRule, list, parse } from 'postcss'

const mixFeature = 'color: color-mix(in srgb, red, blue)'

// Keep the original rules as the source of truth. In particular, custom
// properties accept unknown units/functions, so a preceding value alone does
// not protect var() consumers on an older browser.
function fallback(rule, feature, declarations) {
  if (!declarations.length) return
  const group = atRule({ name: 'supports', params: 'not (' + feature + ')', source: rule.source })
  group.append(rule.clone({ nodes: declarations }))
  rule.after(group)
}

// Our design tokens are fixed sRGB colours. Only handle the two mix forms
// used by the site (token + token or transparent), keeping live variables on
// browsers that support color-mix().
function legacyColors(tokens) {
  const palette = new Map()
  parse(tokens, { from: undefined }).walkDecls(/^--/, ({ prop, value }) => {
    const hex = value.trim()
    if (/^#[\da-f]{6}$/i.test(hex)) palette.set(prop, hex.slice(1).match(/../g).map(x => parseInt(x, 16)))
  })
  const mix = /color-mix\(in srgb,\s*var\((--[\w-]+)\)\s+([\d.]+)%,\s*(?:transparent|var\((--[\w-]+)\)(?:\s+[\d.]+%)?)\)/g
  return value => value.replace(mix, (_, first, percent, second) => {
    const left = palette.get(first)
    const right = palette.get(second)
    const ratio = Number(percent) / 100
    if (!left || (second && !right)) return 'var(' + first + ')'
    if (!second) return 'rgba(' + left.join(',') + ',' + ratio + ')'
    return 'rgb(' + left.map((v, i) => Math.round(v * ratio + right[i] * (1 - ratio))).join(',') + ')'
  })
}

function viewportWidth(value) {
  return value.replace(/([\d.]+)cqi\b/g, 'calc($1 * var(--screen-vw, 1vw))')
}

function flexSpacing(rule, props) {
  const utility = /^\.gap-\d+$/.test(rule.selector)
  if (!props.gap || (!utility && !['flex', 'inline-flex'].includes(props.display))) return
  const [row, column = row] = list.space(props.gap)
  const vertical = props['flex-direction'] === 'column'
  const space = vertical ? props['row-gap'] || row : props['column-gap'] || column
  // Use the trailing edge so an existing margin-left/top:auto can still
  // align actions. Grid already has working gap in Chrome 80.
  // Dialogs live in the top layer and need their auto margins for centering.
  const selectors = rule.selectors.map(s => '.no-flex-gap ' + (utility ? '.flex' : '') + s + ' > :not(dialog):not(:last-child)')
  const spacing = rule.clone({ nodes: [] })
  spacing.selectors = selectors
  spacing.append({ prop: vertical ? 'margin-bottom' : 'margin-right', value: viewportWidth(space), source: rule.source })
  rule.after(spacing)
}

export function desktopCss(tokens) {
  const colors = legacyColors(tokens)
  return {
    postcssPlugin: 'desktop-css-fallbacks',
    Once(root) {
      // Snapshot before inserting siblings so generated rules are never revisited.
      const animations = []
      root.walkAtRules(/keyframes$/, frames => {
        if (frames.toString().includes('color-mix(')) animations.push(frames)
      })
      // @supports can wrap an entire animation, never a step inside @keyframes.
      for (const frames of animations) {
        const alternate = frames.clone()
        alternate.walkDecls(decl => { decl.value = colors(decl.value) })
        if (alternate.toString() === frames.toString()) continue
        frames.after(atRule({ name: 'supports', params: 'not (' + mixFeature + ')', source: frames.source }).append(alternate))
      }
      const rules = []
      root.walkRules(rule => {
        if (!rule.parent.name?.endsWith('keyframes')) rules.push(rule)
      })
      for (const rule of rules) {
        const props = {}
        const width = [], height = [], color = []
        rule.walkDecls(decl => {
          const { prop, value } = decl
          props[prop] = value
          if (/(?:padding|margin)-(?:inline|block)$/.test(prop)) {
            const [start, end = start] = list.space(value)
            decl.cloneBefore({ prop: prop + '-start', value: start })
            decl.cloneBefore({ prop: prop + '-end', value: end })
          }
          if (value.includes('dvh')) height.push(decl.clone({ value: value.replace(/dvh\b/g, 'vh') }))
          if (value.includes('cqi')) width.push(decl.clone({ value: viewportWidth(value) }))
          if (value.includes('color-mix(')) color.push(decl.clone({ value: colors(value) }))
        })
        flexSpacing(rule, props)
        fallback(rule, 'height: 1dvh', height)
        fallback(rule, 'width: 1cqi', width)
        fallback(rule, mixFeature, color)
      }
      // Unnamed desktop breakpoints use the viewport when the browser lacks
      // container queries. Named queries belong to individual cards, not the window.
      root.walkAtRules('container', query => {
        if (!/^\((?:min|max)-width:/.test(query.params)) return
        const group = atRule({ name: 'supports', params: 'not (container-type: inline-size)', source: query.source })
        group.append(query.clone({ name: 'media' }))
        query.after(group)
      })
    }
  }
}
