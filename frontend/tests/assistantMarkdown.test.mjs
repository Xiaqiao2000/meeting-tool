import test from 'node:test'
import assert from 'node:assert/strict'
import { parseAnswerBlocks } from '../src/utils/assistantMarkdown.ts'

const lines = block => block.lines.map(line => line.map(s => s.text).join(''))

test('工作台和项目的站内统计按标题、事项和风险分行', () => {
  const [body, stats] = parseAnswerBlocks('已核验。\n\n**站内统计**　我的未完成事项 1 项，其中今天到期 1 项，已逾期 0 项。待参加会议 2 场，待交汇报 0 份，待处理结论 0 条。')
  assert.deepEqual(lines(body), ['已核验。'])
  assert.deepEqual(lines(stats), ['站内统计', '我的未完成事项 1 项，其中今天到期 1 项，已逾期 0 项。', '待参加会议 2 场，待交汇报 0 份，待处理结论 0 条。'])
  const [project] = parseAnswerBlocks('**站内统计**　青岚切换，汇报人 林小舟。\n待办共 2 项，已完成 1 项，未完成 1 项。其中逾期 0 项，阻塞 1 项。')
  assert.deepEqual(lines(project), ['站内统计', '青岚切换，汇报人 林小舟。', '待办共 2 项，已完成 1 项，未完成 1 项。', '其中逾期 0 项，阻塞 1 项。'])
})

test('同一段的明确分项各占一行，行内强调和短回答保持连贯', () => {
  const [body] = parseAnswerBlocks('**进展**：双路通过。**风险：**仍待确认；**计划**　复核清单。')
  assert.deepEqual(lines(body), ['进展：双路通过。', '风险：仍待确认；', '计划　复核清单。'])
  const [short] = parseAnswerBlocks('已通过；还需**书面确认**。请跟进。')
  assert.deepEqual(lines(short), ['已通过；还需书面确认。请跟进。'])
})

test('较长段落和列表项在语义边界分行，保留链接、代码、序号和嵌套', () => {
  const a = '最需要关注的是[赤枫归档](/projects/2)的「归档验收」，正在等待仓库补交纸质盘点单；'
  const b = '核验 `a；b。c` 的结果后，再评估是否需要调整里程碑和后续安排。'
  const [body, list] = parseAnswerBlocks(a + b + '\n3. ' + a + b + '\n  - 保留子项')
  for (const block of [body, list.items[0]]) {
    assert.deepEqual(lines(block), [a.replace('[赤枫归档](/projects/2)', '赤枫归档'), b.replaceAll('`', '')])
    assert.equal(block.lines[0][1].route, '/projects/2')
    assert.equal(block.lines[1][1].type, 'code')
  }
  assert.equal(list.items[0].ordinal, 3)
  assert.equal(list.items[0].children[0][0].text, '保留子项')
})

test('站内速查各分组独立成段，表格与代码块不按正文拆分', () => {
  const text = '【赤枫归档】「项目汇报」\n汇报风险 · 缺少回执\n【赤枫归档】「归档验收」\n复核北区档案箱'
  const [a, b, table, code] = parseAnswerBlocks(text + '\n| 名称 | 内容 |\n|---|---|\n| A | **站内统计**　甲。乙。 |\n```txt\n' + text + '\n```')
  assert.deepEqual(lines(a), ['【赤枫归档】「项目汇报」', '汇报风险 · 缺少回执'])
  assert.deepEqual(lines(b), ['【赤枫归档】「归档验收」', '复核北区档案箱'])
  assert.equal(table.rows[0][1][1].text, '　甲。乙。')
  assert.equal(code.text, text)
})

test('自动分行不留下只有空格的行，括号中的站内链接仍能解析', () => {
  const [linked, stats] = parseAnswerBlocks('【[青岚切换](/projects/1)】\n\n**站内统计**　共 2 项。　**未完成**　1 项。')
  assert.equal(linked.lines[0][1].route, '/projects/1')
  assert.deepEqual(lines(stats), ['站内统计', '共 2 项。', '未完成　1 项。'])
})

test('会前看点仅把议题作为标题，汇报和阶段分别带自己的记录', () => {
  const [topic, report, stage, next] = parseAnswerBlocks([
    '【议题】赤枫归档', '「项目汇报」', '汇报进展 · 紫色封签抽检完成', '汇报计划 · 周五复核三号柜',
    '「归档验收」', '复核北区档案箱 · 进行中', '【议题】青岚切换', '「切换准备」', '锁定停机窗口 · 未完成'
  ].join('\n'))
  assert.equal(topic.type, 'heading')
  assert.equal(topic.segments[0].text, '【议题】赤枫归档')
  assert.deepEqual(lines(report), ['「项目汇报」', '汇报进展 · 紫色封签抽检完成', '汇报计划 · 周五复核三号柜'])
  assert.deepEqual(lines(stage), ['「归档验收」', '复核北区档案箱 · 进行中'])
  assert.equal(next.type, 'heading')
  assert.equal(next.segments[0].text, '【议题】青岚切换')
})
