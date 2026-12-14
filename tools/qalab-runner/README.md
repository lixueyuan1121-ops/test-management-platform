# qalab-runner —— 平台勾选用例 → 本地执行 → 回写 pass/fail 闭环

被测客户端:**纳米Work 桌面端**(Electron;Mac 进程 `Namiwork`、Windows `namiclaw.exe`,UI 加载 `work.n.cn`)。

> 📖 **要在自己电脑上跑 runner?看 [`操作手册.md`](操作手册.md)**(执行机操作员 SOP:安装 → 配置 → 启动 → 下发 → 看结果 → 排障)。
> 本 README 讲整体设计与运行细节;`DEPLOY.md` 是精简部署卡片。

小屏回归须在最终脚本的连接步骤写入 `{"action":"connect","args":{"viewport":{"width":1280,"height":720}}}`。
环境备注不会改变实际视口。新版 Runner 会校验实际尺寸、在连接报告记录尺寸，并在通过或失败后恢复原视口；不设置该参数的用例保持原行为。
这是 CDP 渲染视口模拟，不是操作系统原生窗口缩放。执行设备须更新包含 `viewport-session.mjs` 的 Runner 后再下发此类脚本。

```
qalab 平台(FastAPI)          runner.mjs(node,执行队列默认 1s，探测/perf 默认 5s)
   │  ①勾选用例下发到设备
   │  ②GET pending → claim ── exec  → gui/e2e/api/cli/manual 执行
   │                          probe → 探测/巡检语义选择器
   │                          perf  → 性能采集(可选)
   │  ③PATCH 回写 {verdict, fail_kind, reason, evidence, report}
   ▼
  gui/e2e/api:有结构化 script → 确定性执行器(step-executor/api-executor,不经 LLM)
              无 script → GUI 使用配置的 Claude/Codex + GUI MCP(CDP :9222)，api/cli 使用 Claude + Bash
  cli:始终 Claude + Bash 起进程/验退出码
```

## 目录
- `runner-polling.mjs` —— 分开执行队列与探测/perf 的检查间隔。`EXEC_POLL_MS` 可覆盖执行间隔；完成一批后立即检查下一批，同一设备仍串行执行。该间隔不包含网络、客户端启动和模型耗时。
- `runner.mjs` —— 核心:轮询平台三条队列(exec/probe/perf)、调确定性执行器或 Claude Code、回写结果;GUI 用例前自动冷启动被测客户端带 CDP。
- `step-executor.mjs` / `api-executor.mjs` —— 结构化 script 的**确定性执行器**(gui/e2e、api;不经 LLM,断言直接算 pass/fail)。
- `reset-home.mjs` / `os-key.mjs` / `core-keys.mjs` —— gui/e2e 用例间**复位自愈**(reload → 掉登录检测 → 首页就绪门禁 → 分层 ESC / 新建会话)。
- `perf-collect.mjs` —— 性能采集(perf 队列,共用同进程/配置/token)。
- `gui-mcp/gui-core.mjs` —— GUI 定位引擎(runner 与 MCP server 共用一套);`server.mjs` 把它封装成 `mcp__gui__*` 工具供 claude 调。
- 重复目标：先用 `gui_inspect`（直接调用时为 `gui.inspectTarget`）检查，再限定 `frame`、`within` 和实际控件；`has_text` 默认包含匹配，`has_text_exact:true` 改为完整文本匹配。不能仅给全局 contains XPath 追加同样文本来消除祖先匹配，也不能默认取第一项。修改脚本后须重跑并生成新的执行证据。
- `gui-mcp/selectors.json` —— 语义选择器注册表(用法/更新见 `gui-mcp/README.md`)。
- `.mcp.json` —— 注册 gui server(供 `claude -p` 加载)。
- `cases/example-gui-login.json` —— 样例 GUI 用例 payload。
- Windows 双击 `run.cmd`，Mac 在原目录执行 `bash run.sh`。这两个入口会在启动时检查版本并自动更新。直接运行 `node runner.mjs` 或 `run-local.cmd` 会跳过更新。
- 性能采集器、报表模块和图表资源随功能 Runner 分发。保留原有 `.env`，`PERFDOG_DIR` 可留空。指定目录仍有效时优先使用，失效时回退到内置采集器。正在运行的旧进程请等任务完成后正常重启。不要同时开启多个功能 Runner。
- 长监控支持 Windows 和 macOS。Mac 按 `NAMICLAW_EXE` 对应的 .app 统计进程，未指定时匹配常见的纳米 Work 应用名。CPU 使用系统 ps 的加权百分比除以逻辑核心数，内存取 RSS 总和。Mac 不提供 GPU、冷启动、热启动和退出探测。采集前请保持纳米 Work 运行。建议 Node 22 或更高版本。
- 维护者打包时先暂存需要发布的源码，再执行 `python -B scripts/pack_runner.py` 或 `pack-runner.bat`，最后提交 `frontend/dist/qalab-runner.zip`。初装包只从 Git 暂存区读取文件，`--check` 可核对内容。
- `platform/` —— **历史存档**:平台侧参考代码**已并入后端**(`backend/app/api/exec_queue.py` 等),勿重复并入;详见 `platform/已并入-勿重复并入.md`。

## 对话测评执行器(eval/)

`eval/` 是对话测评执行器(原 ai-eval-cli-yt,CommonJS)——跑 **eval_queue**(对话测评:驱动纳米Work对话、抓 WS 轨迹、大模型判定回写)。与本目录功能测试点 runner(`runner.mjs`)**共用同一套平台配置**(BASE_URL/RUNNER_TOKEN/RUNNER_ID/NAMICLAW_EXE/CDP_PORT),各自独立进程、互不干扰。

- 一次性准备:`cd eval && npm install`(装 playwright 等依赖;比功能点 runner 的零依赖重)。
- 启动:`run-eval.cmd`(Windows)/ `run-eval.sh`(Mac),或 `cd eval && node bin/ai-eval.js platform`(常驻轮询;`--once` 只跑一轮)。
- 配置:eval 侧 `.env` 加载器优先读上级 `tools/qalab-runner/.env`(与功能点 runner 共享一份),兜底 `eval/.env`。BASE_URL/RUNNER_TOKEN/RUNNER_ID 等同名同义、天然共享;飞书导出等 eval 专属项见 `.env.example`。

## 一次性准备
```powershell
# 1) 安装 GUI MCP 依赖(playwright-core 无需下载浏览器,连的是被测客户端自带 Chromium)
cd gui-mcp && npm install && cd ..

# 2) 确认 Claude Code 已登录且能 headless 无交互运行(claude -p "echo hi")
```

GUI/E2E 的 AI 导航、主观判定和无脚本兜底也可使用 Codex：安装并登录官方 Codex CLI，在设备 `.env` 设置 `GUI_AI_ENGINE=codex`，设备空闲时重启 Runner。完整结构化脚本仍由确定性执行器直接运行；API/CLI 类型保持原路径。`CODEX_BIN` 可指定 CLI 路径，安装与兼容要求见[功能回归执行说明](../../docs/functional-replay-performance-2026-10-05.md)。

要减少重复的 AI 导航，用例编辑支持将现场验证过的前置步骤并入 script，本地回填草稿支持 `setup_script`。保存后重新验证，不能只删除文字前置条件。新执行报告会展示准备、复位、导航、步骤、上传等阶段耗时，便于比较同一用例切换引擎前后的效果。

## 分阶段验证(强烈建议按序)
> 平台侧 4 接口**已并入后端**(`backend/app/api/exec_queue.py`),无需再并入;直接从握手开始。逐步 SOP 见 `操作手册.md`。
0. **离线启动检查**：`./run.sh --check`（Windows：`run.cmd --check` 或 `node runner.mjs --check`）。只验证模块加载，不检查更新、不连接平台或客户端、不认领/回写任务。缺少模块或依赖会返回非零退出码；普通启动遇到此类错误也会立即停止。若出现 `ERR_MODULE_NOT_FOUND`，先检查本地未提交改动是否引用了未带齐的文件，备份后恢复完整版本，不要用空文件占位。
1. **验握手(不调 Claude)**:`./run.sh --dry`(Windows:`node runner.mjs --dry`)—— 只拉 pending / claim / 回写假 pass,确认 runner ↔ 平台通。
2. **接 GUI 首条**:平台派一条 gui 用例(如 `example-gui-login.json` 那类),去掉 `--dry`,跑通"冷启动被测客户端 → connectOverCDP → 断言 → 回写"。
3. 再加 api / cli 用例。

## 其他设备升级与启动检查
- **源码安装**：更新到包含本次修复的完整提交，再运行 `node runner.mjs --check`。不要只复制 `runner.mjs`；它依赖同目录模块和共享运行时。
- **独立分发包安装**：平台服务器更新代码后，设备正常启动时会下载完整升级包，包内包含 `gui-mcp/playwright-runtime.mjs`，不要求设备上存在后端源码。首次安装仍需按上文安装 npm 依赖。
- 如果设备已报 `ERR_MODULE_NOT_FOUND`，`runner.mjs --update` 也可能无法加载。源码安装请先拉取完整修复提交；独立安装请用平台更新后的完整分发包覆盖代码，并保留本机配置，再做离线检查。
- 本次恢复了结构化用例原有的“前置导航 → 执行步骤”路径，撤回依赖缺失模块的自动补齐及实例锁入口；保留已完整提交的文本采集比较、共享定位运行时及对话测评逻辑。
- 自动升级保留本机 `.env`、账号登录态、执行产物及依赖目录。`run.sh` / `run.cmd` / `run-eval.*` 也保留，因为旧设备可能直接在启动脚本中填写 Token。要使用新的“启动失败即停止”逻辑，需同步启动脚本的控制流程并保留本机配置；旧启动脚本仍可正常启动完整版本。
- 分发回归：在 `backend` 下执行 `PYTHONPATH=. .venv/bin/python scripts/test_runner_distribution.py`，验证正式打包逻辑、独立目录启动、自动更新及配置保留；只复用已安装的 npm 依赖，不发送真实请求。`node --test tools/qalab-runner/runner-startup.test.mjs` 从仓库根运行，在 Windows 测 `run.cmd`，在 Mac/Linux 测 `run.sh`。

## 关键约束 / 坑
- **单实例锁**:namiclaw 双击打开不带调试端口;runner 的 `ensureNamiclaw()` 会先 `Stop-Process` 全杀再带参数冷启动。跑 GUI 用例会打断你手动开的客户端。
- **无人值守授权**:`runner.mjs` 里 `claude -p` 用 `--permission-mode acceptEdits` + `--allowedTools "Bash mcp__gui__*"`;按真实用例收敛白名单。
- **判定可信度**:能用 `gui_assert_text` / 退出码 / 接口响应等确定性断言就用,少让 LLM"看一眼觉得对"。
- **本机环境**:runner 用 node(本机 python 在 git-bash 下无法 fork);GUI 启动用 PowerShell `Start-Process`(bash 后台起 GUI 不可靠)。
# 可重放网络场景

`network-scenarios-v1` 在 StepExecutor 中确定性执行，不依赖 Codex/Claude。支持同源 fetch 的监听、失败/响应模拟、响应暂停与释放，以及请求次数和接口列表顺序断言。脚本、参数和限制见 [可重放场景转换](../skills/qalab-requirement-test/references/replayable-scenarios.md)。

平台、技能校验器与 Runner 需一同更新；旧平台会在提交前被能力检查拦截。模拟未命中、超时、恢复失败一律不通过；清理在用例成功/失败出口执行。独立浏览器回归：`node --test gui-mcp/network-scenarios.test.mjs`，使用 `PLAYWRIGHT_TEST_EXECUTABLE` 指定本机浏览器。测试不会操作已登录应用。
