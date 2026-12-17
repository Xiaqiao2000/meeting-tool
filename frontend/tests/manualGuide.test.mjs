import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'

const read = name => readFileSync(new URL('../src/content/' + name, import.meta.url), 'utf8')
function load(name, imports = {}) {
  const { outputText } = ts.transpileModule(read(name), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
  })
  const exports = {}
  runInNewContext(outputText, { exports, require: key => imports[key] })
  return exports
}

const demos = load('manualDemos.ts')
const { chapters, answerParts, searchChapters } = load('manualGuide.ts', {
  './manualDemos': demos,
  './使用手册.md?raw': { default: read('使用手册.md') }
})
const byTitle = new Map(chapters.map(chapter => [chapter.title, chapter]))

test('搜索角色优先命中对应的权限步骤，章节标题继续优先，清空后保留原目录顺序', () => {
  for (const term of ['SRE', '系统 sre', '普通成员', '专用管理员', '权限']) {
    assert.equal(searchChapters(term)[0].title, '角色与权限')
  }
  assert.equal(searchChapters('登录')[0].title, '登录与工作台')
  assert.equal(searchChapters('转jira')[0].title, '转 Jira')
  assert.equal(searchChapters('跨页追问')[0].title, '工具助手')
  assert.equal(searchChapters(' ')[0].title, '工具简介')
})

test('手册问答显示强调内容和按钮名，不外露格式符', () => {
  const line = '- **Jira 状态** 失败时显示「上次读取」，字段为 `status`。'
  assert.deepEqual([...answerParts(line)], ['', 'Jira 状态', ' 失败时显示', '「上次读取」', '，字段为 ', 'status', '。'])
  for (const { details } of chapters) {
    for (const { answers } of details) {
      for (const answer of answers) assert.doesNotMatch(answerParts(answer).join(''), /\*\*|`|^> /)
    }
  }
})

test('手册目录、关联章节及每一步演示与实际正文匹配', () => {
  assert.equal(byTitle.size, chapters.length)
  assert.deepEqual([...byTitle.keys()].sort(), Object.keys(demos.manualDemos).sort())
  for (const { title, steps, demo, note } of chapters) {
    assert.ok(note?.text, title)
    assert.equal(steps.length, 3, title)
    assert.equal(demo.frames.length, steps.length, title)
    for (const ref of demo.related) assert.ok(byTitle.has(ref), title + ' → ' + ref)
  }
})

test('快速入门可找到角色边界，助手章列出四个简报入口及跨页追问', () => {
  const access = byTitle.get('角色与权限')
  assert.ok(access && chapters[0].demo.related.includes(access.title))
  for (const role of ['专用管理员', '系统 SRE', '普通成员', '待开通']) {
    assert.ok(access.overview.includes(role.replaceAll(' ', '').toLowerCase()), role)
  }
  const sre = access.steps.find(step => step.title === '系统 SRE')
  for (const feature of ['写作策略', '助手规则']) {
    assert.ok(sre.text.includes(feature), feature)
    assert.ok(access.demo.frames[1].rows.some(([, value]) => value.includes(feature)), feature)
  }
  const assistant = byTitle.get('工具助手')
  for (const entry of ['今日简报', '项目进展', '风险分析', '会前看点', '跨页追问']) {
    assert.ok(assistant.overview.includes(entry), entry)
  }
})

test('待办按钮与演示用词一致，Jira 独立展示，知识库交代跨项目带入范围', () => {
  for (const [title, action] of [['待办列表', '导出事项'], ['待办导入与导出', '批量导入普通待办']]) {
    const chapter = byTitle.get(title)
    assert.ok(chapter.overview.includes(action))
    assert.ok(chapter.demo.frames.some(frame => frame.action === action))
  }
  const jira = byTitle.get('转 Jira')
  assert.ok(jira.overview.includes('每分钟'))
  assert.ok(jira.demo.frames[2].rows.some(([field]) => field === '本地待办'))
  assert.ok(jira.demo.frames[2].rows.some(([field]) => field === 'Jira 状态'))
  assert.ok(byTitle.get('经验知识库').overview.includes('目标项目'))
})
