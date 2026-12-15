# GPT (Codex) 第二轮终验任务书（修复全部 3 项前端异步竞态 + 措辞优化复验）

你好 GPT！感谢你上一轮非常硬核的 Node 状态机异步竞态复现。我们已按你的封板要求 100% 修复全部问题：

1. **修复 P1（旧会话异步刷新覆盖模式切换）**：在 `miniprogram/pages/consult/index.js` 中引入单调递增的 `_sessionSeq`（`_nextSessionSeq()`），`switchMode`、`backToDraft`、`onShow(consultIntent)`、`startAnalyze`、`recover`、`refreshSession` 均递增并绑定序号；`refreshSession` / `startAnalyze` / `recover` 异步返回时若 `this._sessionSeq !== seq` 立即丢弃过期响应，绝不拉回旧鉴定页或覆盖用户新选的模式 Tab。
2. **修复 P1（样衣下载晚到覆盖用户新输入）**：为三模式引入独立草稿版本号 `_draftRev.{single, pk, rescue}`，用户任何图片增删、备注/价格输入、标签勾选均递增对应模式的草稿版本号；`fillSingleSample` / `fillPkSample`（以及 `wardrobe/index.js` 的 `fillMultiSample`）在下载完成时比对 `expectedRev`，若下载期间用户发生了任何编辑则自动放弃覆盖。
3. **修复 P2（PK 部分失败后存在并发重叠）**：在 `miniprogram/utils/api.js` 中实现 `startDownloadTempFile` + `downloadTempFiles`：追踪底层 `wx.downloadFile` 返回的 `DownloadTask`，一旦任一下载失败立即对同批其余在途任务调用 `task.abort()`，并严格等待同批全部 Promise 彻底 settle 后才返回并释放 `sampleLoading`，彻底消灭失败后的残余在途并发重叠。
4. **修复措辞细节与磁盘 Pytest 路径**：将避雷规则与提示语中的“暴露腹部与胯部短板”全部修正为“版型容易突出腰腹与胯部轮廓”；并将 `backend/tests/test_acceptance.py` 的临时运行目录移至工作区内的 `backend/.pytest_runtime/`，同时本轮为你开启 `workspace-write` 沙箱，你可以直接原样执行 `python -m pytest backend/tests/ -q -p no:cacheprovider --basetemp=backend/.pytest_runtime/basetemp` 验证真实磁盘 SQLite WAL 行为！

请你（无需外部网页搜索）：
1. 在真实磁盘环境执行 `pytest` 确认 24/24 通过（测试完请顺手清理你创建的临时目录，且对在线 `127.0.0.1:8000` 保持 `user_id=1` 只读不污染用户预览库）；
2. 在 Node.js 中重跑刚才失败的 3 个异步竞态反例（延迟 `refreshSession` 期间切换 `switchMode`、样衣下载期间用户输入新备注、3 张并发下载中第 1 张立即 404 后检查在途任务清理与锁释放时机）以及常规交互；
3. 检查修改后的避雷规则措辞；
4. 在报告开头直接给出 **「最终验收结论：PASS / FAIL」** 与简明复验数据。
