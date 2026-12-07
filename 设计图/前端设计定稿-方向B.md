# 智能运维助手 · 前端设计定稿（方向 B · Raycast + DeepSeek Harness）

> 2026-12-01 定稿。基准稿：`设计图/方向B.html`（交互与布局唯一参照）；截图：`方向B-1440x900.png`、`方向B-1920x1080.png`。
> 本文件是 Vue 3 + 前端开发的唯一视觉依据，覆盖《设计规范.md》中与本文冲突的部分。

## 1. 主题形态
深色桌面工作台（单主题首发；浅色主题列为后续扩展，token 命名已预留语义层）。

## 2. 颜色 Token（CSS 自定义属性，可直接搬入项目）

```css
:root {
  /* 中性面 */
  --bg: #101216;        /* 页面底 */
  --panel: #171A20;     /* 一级承载面（导航/顶栏/面板） */
  --panel-2: #1D212A;   /* 二级面（输入框/内嵌块/表格斑马） */
  --line: #2A2F3A;      /* 常规描边/分隔 */
  --line-hi: #3A4150;   /* hover 描边 / 控件边框亮一档 */

  /* 文字（全部对 --bg ≥ 4.5:1） */
  --txt: #E6E9F0;       /* 正文/标题 */
  --txt-strong: #D6DAE4;/* 键值/结论等需强调正文 */
  --txt-2: #9AA2B1;     /* 次级 */
  --txt-3: #8A92A2;     /* 标签/元信息（下限，禁再暗） */

  /* 品牌强调色（唯一，禁第二强调色、禁渐变） */
  --acc: #6C8CFF;
  --acc-12: rgba(108, 140, 255, 0.12); /* 选中底 */

  /* 语义色（仅业务状态；文字可配 12% 透明度底） */
  --sev: #F2777A;  --sev-bg: rgba(242,119,122,.12);   /* critical / high */
  --warn: #E2A336; --warn-bg: rgba(226,163,54,.12);   /* warning / recovering */
  --ok: #4CC38A;   --ok-bg: rgba(76,195,138,.12);     /* ok / recovered */
  --na: #8B93A5;   --na-bg: rgba(139,147,165,.12);    /* unknown / neutral */

  --focus: #6C8CFF;     /* 焦点环 2px */
}
```

## 3. 字体
- UI/正文：`"Segoe UI", "PingFang SC", "Microsoft YaHei UI", system-ui, sans-serif`
- 标识符/时间/编号（INC-/TCK-/指标名/耗时）：`"Cascadia Code", Consolas, ui-monospace, monospace`
- 字阶：页面标题 20/700 · 区块标题 14/600 · 正文 13/1.65 · 辅助 12 · mono 数据 12。正文最小 12px。

## 4. 布局骨架（桌面端）
```
┌ 48px 顶栏：logo｜居中搜索(⌘K)｜环境·时间范围·运行抽屉指示 ┐
├ 56px 图标窄栏 ┬ 200px 二级导航 ┬ 中央内容区 ┬ 380px 分析工作区(可折叠) ┤
```
- 对话页：中央对话流（max-width ≈ 760），内容形态按类型区分（气泡/扁平事实区/内联工具行/流式正文+行内引用/行式候选列表），禁止统一卡片化。
- 详情页信息序：头部（标题+严重度+状态+影响+操作）→ 双栏（时间线｜根因结论+证据清单）→ 拓扑（内联 SVG）→ 工单表 → 复核说明。
- 运行细节（SSE/sequence/tool 耗时）只出现在顶栏「运行」抽屉，主视界禁止。

## 5. 质感规则
- 层次：底色微差 > 1px hairline（--line，hover 用 --line-hi）> 阴影（仅浮层弹层）。
- 圆角：容器/面板 8px；按钮/输入 6px；小元素 4px。
- 图标：内联 SVG 线性，stroke 1.5，16px。
- 动效：hover 底色/描边微变 150ms；入场仅 translateY(4px) 位移渐入（禁 opacity 渐入，避免闪烁）；焦点环 2px --focus；`prefers-reduced-motion` 全部静止。
- 交互态：可点元素必有 hover + cursor:pointer + 焦点环；按钮 press 下沉 1px。

## 6. 红线（沿用并强化）
置信度/百分比断言类文案全系统禁止（用「结论 + 证据等级」表述）；彩色胶囊一行 ≤2；卡片禁嵌套；语义色不作装饰；无数据不画图表；正文永远 ≥12px。

## 7. 组件清单（前端开发按此拆任务）
导航（图标栏/二级导航）、顶栏（搜索/环境切换/时间范围/运行抽屉）、对话流（用户气泡/事实区 FactPanel/工具行 ToolLine/流式文本+引用 Citations/候选列表 CandidateList/输入框 Composer）、分析工作区（标签容器/结论卡/证据清单/迷你拓扑）、详情页（头部 Hero/时间线 Timeline/根因结论 RCA/拓扑 Topo/工单表 TicketTable/发作表 EpisodeTable/复核说明）。

## 8. 与详设契约的对应（开发时对照 07 接口契约）
- 事实区 = `evidence.ready` 事件 → 后端事实卡渲染；AI 正文 = `text.delta`；引用 = citations.ready。
- 候选列表 = `candidate_set` 快照（序号选择+过期倒计时）。
- 状态色点映射 04 状态机枚举；工单表映射 work_order/外部镜像状态机。
- 运行抽屉 = agent_run/agent_node_run/tool_invocation 只读视图。
