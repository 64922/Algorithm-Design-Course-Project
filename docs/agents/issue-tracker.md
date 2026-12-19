# GitHub Issues

任务和需求规格均记录在 `64922/Algorithm-Design-Course-Project`。
每次会话首次创建前，运行 `gh repo view --json nameWithOwner` 核对目标。
如仓库不符，先向用户确认。

- 发布用 `gh issue create --title "标题" --body "正文"`。
- 查询用 `gh issue list --state open`，详情用 `gh issue view <编号> --comments`。
- 用 `gh issue edit <编号> --add-label "标签"` 添加标签，移除用 `--remove-label`。
- 优先使用 GitHub 原生子任务和阻塞关系。不可用时在正文开头写
  `Part of #父任务编号` 和 `Blocked by: #阻塞任务编号`。
- 所有阻塞任务关闭后才能开始。关闭前先用 `gh issue comment <编号> --body "原因"`
  留言，再用 `gh issue close <编号>` 关闭。

**PRs as a request surface: no.**
