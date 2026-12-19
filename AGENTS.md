## Agent skills

### Issue tracker
用 GitHub Issues 跟踪任务和需求，详见 `docs/agents/issue-tracker.md`。

### Triage labels
使用五个默认分类标签，详见 `docs/agents/triage-labels.md`。

### Domain docs
项目采用单一领域布局，详见 `docs/agents/domain.md`。

### RailMind 实现约束
开发前阅读 `docs/design.md`、`docs/architecture.md`、`docs/interaction.md`、`docs/orchestration.md` 和相关 ADR。沿用用户验收的前端原型源码，仅接入真实数据和业务逻辑，不另写页面或自行调整交互。按已确认的算法、编排、上下文与检索设计实现。尚未确认的架构选择或需要偏离设计的变更，先与用户讨论并更新记录，不由编码代理代选。
