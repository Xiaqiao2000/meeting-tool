# 项目冲刺与甘特风险视图（一期 · 含事件项目）Implementation Plan

**Goal:** 在最新 `r23` 代码基础上，零新表落地极简「项目冲刺与甘特风险视图」一期，统一覆盖普通项目（里程碑 + 待办）与事件维护类项目（事件 + 短期/长期整改待办），提供全局「项目冲刺」页、单项目「甘特冲刺」页签与全屏投屏。

**Architecture:** 在 `Project` 新增 `sprint_active` 与 `sprint_target_date` 两个字段；后端新增 `backend/ops/sprints.py` 聚合计算每日速过分组、4 色风险等级（红逾期/倒挂、橙阻塞、黄临期/滞后、绿正常）、3 天滚动人力并行过载与共享事件去重；前端复用纯 Vue 3 + TypeScript 轻量甘特图 `SprintGanttChart.vue` 与原地编辑弹窗 `SprintTaskEditModal.vue`，所有写操作复用现有 `PATCH /api/projects/<pk>`、`PATCH /api/todos/<pk>` 与 `PATCH /api/projects/<pid>/events/<eid>/remediation/tasks/<tid>`。

**Tech Stack:** Django 5 + MySQL (`config.mysql_relations`, 无物理外键, `omt_` 前缀) + Vue 3 + TypeScript + Node Test Runner (Chrome 80+ CSS 兼容).

**Spec:** `docs/superpowers/specs/2026-12-26-project-sprint-risk-gantt-design.md`

## Global Constraints
- 数据库禁止物理外键，表名 `omt_` 前缀，`test_table_names.py` 必须全通过。
- 所有写接口沿用 `Versioned` 乐观锁与 `Audit` 审计，严守现有角色与权限边界（整改跟进人无 `can_edit` 时仅开放完成切换）。
- 自然日统一北京时间 `Asia/Shanghai`（后端 `timezone.localdate()`，前端 `beijingTodayIso()`）。
- 前端样式严格兼容桌面 Chrome 80+（`desktopCss.test.mjs` 全通过）。

## Review Focus
1. 跨项目共享事件（同一 `Incident` 挂载在多个事件项目下）在全局冲刺看板的 KPI 汇总与人力过载统计中不得重复计数。
2. 仅具有 `can_toggle` 而无 `can_edit` 的整改待办跟进人，前端不显示改期/阻塞入口，仅允许勾选完成/取消完成，避免触发 403。
3. 缺少 `start_date` 或 `end_date` 的未排期待办不得从甘特图静默消失，必须在分组下聚合提示“未设排期”并支持点击补齐日期。
4. 已归档（`completed`/`paused`/`archived_at` 非空）但曾开启 `sprint_active=True` 的项目不得出现在默认活跃冲刺作战室。
5. 事件维护项目的短期/长期整改待办保持“先短期后长期”有序排列，且无 `start_date` 时甘特条采用合理视觉起点而不篡改原始数据。

---

### Task 1: 后端模型迁移与项目冲刺字段支持
- Modify: `backend/ops/models.py` (`Project.sprint_active`, `Project.sprint_target_date`)
- Create: `backend/ops/migrations/0027_project_sprint.py`
- Modify: `backend/ops/read.py` (`project_json` 透出 `sprint_active`, `sprint_target_date`)
- Modify: `backend/ops/projects.py` (`POST`/`PATCH /api/projects` 支持读写 `sprint_active`, `sprint_target_date` 与审计)
- Test: `backend/ops/test_sprints.py`

### Task 2: 后端冲刺作战室聚合与 4 色风险引擎 (`GET /api/sprints/board`)
- Create: `backend/ops/sprints.py` (`board`, `_classify_task`, `_build_standard_project`, `_build_event_project`, `_compute_overload`)
- Modify: `backend/config/urls.py` (注册 `path("api/sprints/board", sprints.board)`)
- Test: `backend/ops/test_sprints.py` (覆盖普通项目、事件项目、共享事件去重、4 色风险、里程碑/目标日倒挂、3 天人力过载、已归档项目排除、单项目查询与权限能力位)

### Task 3: 前端 API 类型、纯函数甘特计算引擎与单元测试
- Modify: `frontend/src/api/types.ts`, `frontend/src/api/client.ts` (`SprintBoardResponse`, `SprintProject`, `SprintGroup`, `SprintTaskItem`, `api.getSprintBoard`, `Project.sprint_active`, `Project.sprint_target_date`)
- Create: `frontend/src/utils/sprintGantt.ts` (`computeTimelineRange`, `computeBarGeometry`, `formatRiskSummary`, `sortSprintProjects`)
- Create: `frontend/tests/sprintGantt.test.mjs` (覆盖跨月日期窗口、逾期拖尾、目标倒挂、缺日期归类、事件短期/长期排序、Chrome 80 无高阶语法依赖)

### Task 4: 前端核心组件（风险甘特图 + 原地编辑弹窗 + 全局冲刺页 + 单项目页签）
- Create: `frontend/src/components/SprintGanttChart.vue`
- Create: `frontend/src/components/SprintTaskEditModal.vue`
- Create: `frontend/src/views/sprints/SprintWarRoomView.vue`
- Create: `frontend/src/views/projects/ProjectSprintPanel.vue`
- Modify: `frontend/src/router/index.ts` (新增 `/sprints`)
- Modify: `frontend/src/components/AppLayout.vue` (`项目` 分组新增「项目冲刺」)
- Modify: `frontend/src/views/projects/ProjectDetailView.vue` (普通项目与事件项目均新增「甘特冲刺」页签)

### Task 5: 全量验证、数据库迁移与双环境部署
- Run frontend `vue-tsc --noEmit && vite build` + `node --test tests/*.test.mjs` (全量含新增 `sprintGantt.test.mjs` 与 `desktopCss.test.mjs`)
- Deploy latest `r23` + Sprint Phase 1 to VM (`192.168.131.130`), run `manage.py migrate`, restart services, run full Django test suite (`manage.py test ops.test_sprints ops.test_table_names ops.test_incident_report ops.test_event_system ops.test_remediation`)
- Restart local `http://localhost:8786/` & verify live E2E on both `https://zhangxianbin.top/ops-meetings/` and `http://localhost:8786/`
