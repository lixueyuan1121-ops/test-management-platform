const { readSelection, verifySelection, configError } = require('./dialog-config');
const fs = require('fs');
const path = require('path');
const workFrame = require('./work-frame');
const { ensureAllSelected, shareSelectionState } = require('./share-select');
const { pickShareUrl } = require('./share-url');
const askForm = require('./nami-ask-form');

// 分享链接经系统剪贴板传递，并发下多个标签会互相覆盖剪贴板，故这一步需串行化
let _shareLock = Promise.resolve();

// 「抓取临界区」占用标记：抓分享链接依赖系统剪贴板（全机共享，非页面级）、抓算力豆需等待当前回答消费栏、
// 抓耗时要 hover tooltip——这些都会被「并发观察器」点击左侧列表切换对话的动作打断/污染。
// 进入这些抓取时 >0，观察器读到就暂停本轮切换（等抓完再切），避免把回填字段抓空。
// 用计数而非布尔：同账号多任务的抓取经 _shareLock 串行，但耗时/算力豆不在该锁内、可能并发进入。
let _extractingCritical = 0;
function isExtractingCritical() { return _extractingCritical > 0; }
function _enterCritical() { _extractingCritical++; }
function _leaveCritical() { _extractingCritical = Math.max(0, _extractingCritical - 1); }

class DialogRunner {
  constructor(context, platformConfig, executionConfig, logger) {
    this.context = context;
    this.platform = platformConfig;
    this.execution = executionConfig || {};
    this.logger = logger || null;
    this.page = null;
    this.frame = null;
    this.label = '';         // 巡检日志用的任务标识（外部设置，如 caseId）
    this.generating = false; // 是否处于“正在生成”态（供外部巡检查询）
    // 账号内“发送有序”串行器：外部注入 (fn)=>Promise，把「打开页面→新对话→输入→点发送→确认已开始生成」
    // 串行化，确保上一条确认进入生成后才发下一条；不注入则直接执行（退化为无序/单条）。
    this.sendGate = (fn) => fn();
  }

  // 【桌面场景】绑定一个「外部已就绪的 page」（如 Electron 主窗口），不自己 newPage/goto。
  // Web 版靠 init() 新开标签页并 goto launcher；桌面版全程只有一个主窗口 page，
  // 由 DesktopRunner 负责「新建任务/切到目标对话」，DialogRunner 只在这个 page 上做
  // 输入/发送/等待/抓取。绑定后 this.page 已存在，sendMessage 里的 init 会自动跳过。
  // ownsPage=false 记号：close() 时不关这个共享主窗口（关了整个客户端窗口就没了）。
  attachToPage(page) {
    this.page = page;
    this.ownsPage = false;
    // ctx 由 desktop-runner._fl() 每次注入(desktop 模式)或 _waitForFrame 设(Web 模式);
    // 这里给主文档安全默认,避免主文档形态下写死 frameLocator 失效。
    this.frame = page;
    return this;
  }

  async init() {
    const timeout = this.execution.timeout || 60000;
    this.page = await this.context.newPage();
    // 执行过程中平台可能弹浏览器原生确认框（alert/confirm/beforeunload），一律放行以免卡住
    this.page.on('dialog', async (dialog) => {
      try {
        if (this.logger) this.logger.info(`       ↳ [${this.label}] 自动确认原生弹窗(${dialog.type()})`);
        await dialog.accept();
      } catch (_) { try { await dialog.dismiss(); } catch (_) {} }
    });
    await this.page.goto(this.platform.chatUrl, { waitUntil: 'domcontentloaded', timeout });
    this.frame = await this._waitForFrame(timeout);
    await this.page.waitForTimeout(1500); // 等 SPA 就绪
    await this._startNewConversation(); // 每条用例独立新对话（账号有历史时 /launcher 会停在首页）
    await this.page.waitForTimeout(1500);
  }

  // 点“新建任务”开启干净对话，避免落在首页/复用上一条会话导致抓不到回答
  async _startNewConversation() {
    const sel = this.platform.newTaskSelector;
    if (!sel) return;
    try {
      const btn = this._ctx().locator(sel).first();
      if (await btn.count() > 0) {
        await btn.click({ timeout: 4000 });
        this.frame = await this._waitForFrame(this.execution.timeout || 60000);
      }
    } catch (_) {}
  }

  // 页面分两阶段：/launcher 先挂临时 about:srcdoc 占位 iframe，再跳到 /claw?vm_id=xxx
  // 挂载真正的对话 iframe（src=https://<vmid>.work.n.cn）。占位 frame 稍后会被 detach，
  // 故用 frameLocator（每次操作自动重解析 iframe），只匹配含 .work.n.cn 的真实 VM iframe。
  async _waitForFrame(timeout) {
    const iframeSel = this.platform.iframeSelector || workFrame.DEFAULT_IFRAME_SEL;
    const inputSel = this.platform.inputSelector;
    const deadline = Date.now() + timeout;
    let lastErr = null;
    while (Date.now() < deadline) {
      try {
        // 自适应:有 work.n.cn iframe 走 frameLocator,否则主文档 page。
        const hasIframe = await workFrame.hasWorkIframe(this.page, iframeSel);
        const ctx = workFrame.pickCtx(this.page, iframeSel, hasIframe);
        const input = ctx.locator(inputSel).first();
        await input.waitFor({ state: 'visible', timeout: 3000 });
        await input.scrollIntoViewIfNeeded({ timeout: 3000 }).catch(() => {});
        return ctx;
      } catch (e) {
        lastErr = e;
        await this.page.waitForTimeout(1000);
      }
    }
    throw new Error(
      `页面未加载完成，找不到对话输入框（input: ${inputSel}，iframe/主文档均已尝试）：` +
      `${lastErr ? lastErr.message.split('\n')[0] : 'timeout'}。` +
      `若页面显示“刷新重试”，多为后端 VM 未就绪，可增大 execution.timeout 后重试。`
    );
  }

  _ctx() {
    return this.frame || this.page;
  }

  // 多轮基线：抓「发送本轮前」页面已有的 AI 回答组数与完成信号(footer)数。
  // 单轮/首轮时页面本无回答，基线为 0，行为与原先完全一致。
  async _captureBaseline() {
    const ctx = this._ctx();
    let groupCount = 0, footerCount = 0;
    try {
      groupCount = await ctx.locator(this.platform.answerGroupSelector || '.chat-group.assistant').count();
    } catch {}
    if (this.platform.costSelector) {
      try { footerCount = await ctx.locator(this.platform.costSelector).count(); } catch {}
    }
    return { groupCount, footerCount };
  }

  // 本轮的基线组数（发送前已有的回答组数）；只认「第 baseGroups 组之后新增的」为本轮回答。
  _baseGroups() { return (this._turnBaseline && this._turnBaseline.groupCount) || 0; }
  _baseFooters() { return (this._turnBaseline && this._turnBaseline.footerCount) || 0; }

  // 一条测评可以经「继续工作」追加多个产品轮次。原基线用于计费，阶段基线用于等待最终答案。
  _beginTurn(baseline, context = {}) {
    this._turnBaseline = baseline;
    this._askForm = askForm.newState(context);
    this._workContinuation = { count: 0, pending: null, waitingSince: null,
      completionBaseline: null, costGroupIndexes: [] };
    this._beanCostAttempt = { deadline: null, reloaded: false, expectedTurn: '', warned: false };
    this._protectedOperation = { pending: null };
  }

  _completionBaseline() {
    return this._workContinuation?.completionBaseline || this._turnBaseline || { groupCount: 0, footerCount: 0 };
  }

  // DesktopRunner 共用一个 DialogRunner；切换任务时必须同时切换基线和续作状态。
  _captureTurnState() {
    return { baseline: this._turnBaseline, continuation: this._workContinuation, beanCostAttempt: this._beanCostAttempt,
      protectedOperation: this._protectedOperation, askForm: this._askForm };
  }

  _restoreTurnState(state) {
    if (!state) return;
    this._turnBaseline = state.baseline;
    this._workContinuation = state.continuation;
    this._beanCostAttempt = state.beanCostAttempt || null;
    this._protectedOperation = state.protectedOperation || { pending: null };
    this._askForm = state.askForm || askForm.newState();
  }

  async _handleWorkContinuation() {
    // 多轮测评由题目指定后续提问，快答本身就是该轮答案。
    if (this.multiTurn) return false;
    const ctx = this._ctx();
    const groups = ctx.locator(this.platform.answerGroupSelector || '.chat-group.assistant');
    const n = await groups.count();
    if (!this._workContinuation) this._beginTurn(this._turnBaseline || { groupCount: 0, footerCount: 0 });
    const state = this._workContinuation;
    const startTimeout = this.execution.workContinuationStartTimeoutMs ?? this.execution.generationStartTimeout ?? 120000;
    // 只检查本条测评最新回答内的卡片；历史回答/分享面板中的卡片不能触发续作。
    const card = n > this._baseGroups()
      ? groups.last().locator('work-continuation-card').last() : null;
    const visible = card && await card.isVisible().catch(() => false);
    if (visible) {
      const error = await card.locator('[role="alert"]').innerText({ timeout: 300 }).catch(() => '');
      if (error.trim()) throw new Error(`[WORK_CONTINUATION_FAILED] ${error.trim()}`);
    }
    if (state.pending) {
      if (n > state.pending.groupCount) {
        state.pending = null; // 新回答已出现；仍需越过阶段基线，等待这一轮的完成信号。
        state.waitingSince = null;
      } else {
        if (Date.now() - state.pending.clickedAt >= startTimeout) {
          throw new Error('[WORK_CONTINUATION_TIMEOUT] 已点击继续工作，但未出现后续回答；保留当前会话，未重复点击');
        }
        return true; // 即使旧卡片消失/旧 footer 仍在，也不能提前结束。
      }
    }
    if (!visible) { state.waitingSince = null; return false; }
    // 快答和工作模式共用卡片；按钮文字与 aria-label 都会随产品翻译更新。
    const button = card.locator('.action').getByRole('button').filter({ visible: true });
    if (await button.count() !== 1 || !await button.isEnabled({ timeout: 300 }).catch(() => false)) {
      // 产品在生成/请求中禁用续作按钮；已可点击时以卡片自身状态为准，
      // 不能让输入区尚未刷新的停止态（或旧配置误匹配发送箭头）阻塞续作。
      if (await this._probeGenerating()) {
        state.waitingSince = null;
        return true;
      }
      if (state.waitingSince === null) {
        state.waitingSince = Date.now();
        this.logger?.info(`       ↳ [${this.label}] 检测到继续工作卡片，等待按钮可操作`);
      }
      if (Date.now() - state.waitingSince >= startTimeout) {
        throw new Error('[WORK_CONTINUATION_UNAVAILABLE] 继续工作卡片持续不可操作，后续任务未完成');
      }
      return true;
    }
    const limit = this.execution.workContinuationMaxRounds ?? 3;
    if (state.count >= limit) throw new Error(`[WORK_CONTINUATION_LIMIT] 继续工作已达 ${limit} 轮，仍有续作卡片，未标记完成`);
    this.logger?.info(`       ↳ [${this.label}] 检测到可操作的继续工作卡片，准备追加工作轮次`);
    await this.beforeContinueWork?.(); // 纳米 trace 切换答案轮次，但保留已经采集的工具调用。
    const baseline = await this._captureBaseline();
    // 点击前占位：点击后异步启动期间不重发，不把同一轮重复计费。
    state.pending = { ...baseline, clickedAt: Date.now() };
    state.completionBaseline = baseline;
    state.costGroupIndexes.push(baseline.groupCount - 1);
    state.count++;
    try { await button.click({ timeout: 5000 }); }
    catch (e) { throw new Error(`[WORK_CONTINUATION_FAILED] 继续工作点击未确认：${e.message.split('\n')[0]}`); }
    this.generating = true;
    if (this.logger) this.logger.info(`       ↳ [${this.label}] 已点击继续工作（追加第 ${state.count} 轮），等待后续答案；本条测评算力豆将合计回填`);
    return true;
  }

  async _hasCurrentCompletionFooter() {
    if (!this.platform.costSelector) return false;
    const groups = this._ctx().locator(this.platform.answerGroupSelector || '.chat-group.assistant');
    if (await groups.count() <= this._completionBaseline().groupCount) return false;
    // 首轮消费栏可能迟到，不能仅靠全页面 footer 数量判断续作完成。
    return groups.last().locator(this.platform.costSelector).last().isVisible().catch(() => false);
  }

  async _settleCompletion() {
    await this.page.waitForTimeout(this.execution.completionSettleMs ?? 1500);
    return !await this._dismissConfirmDialogs() && !await this._probeGenerating();
  }

  // 用于 evaluate 的活跃 VM frame（FrameLocator 没有 evaluate）
  _liveFrame() {
    return workFrame.liveFrame(this.page);
  }

  // opts.isLastTurn：多轮会话里本轮是否为末轮。中间轮(非末轮)禁用「开面板」类抓取
  // （分享链接/产物分享——会打开顶栏面板，改变对话视图，污染下一轮发送），
  // 只抓答案+tokens+耗时+本轮算力豆；末轮抓全字段。单轮会话恒为末轮，抓全字段（行为不变）。
  async sendMessage(question, attachmentPaths = [], opts = {}) {
    const isLastTurn = opts.isLastTurn !== false; // 默认 true（单轮/末轮都抓全字段）
    const skipPanelExtracts = this.multiTurn && !isLastTurn; // 多轮中间轮：跳过开面板抓取
    // 供 _missingFields 判定：中间轮不把开面板字段(分享链接/产物)算作「应有却为空」，
    // 否则 _refillEmptyFields 会因它们空而反复开面板重抓（违背跳过初衷）。
    this._skipPanelFields = skipPanelExtracts;
    const startTime = Date.now();
    let endTime = null;
    let errorMsg = null;
    // 完成判定结果（供 success 判定与重跑决策用）：是否真正完成、完成原因、正文是否来自真实答案气泡
    let completed = false, completeReason = 'unknown', answerFromBubble = false;
    // 所有回填字段累积到一个对象，便于补填阶段就地重抓
    const out = {
      answer: '',
      shareLink: '',            // C 对话分享链接
      artifactShareLink: '',    // D 产物分享链接
      hasArtifact: false,       // 是否检测到产物卡片（决定 D 为空是否算“缺失”）
      reportedDuration: '',     // E 耗时（平台上报）
      reportedDurationRaw: '',  // E 原始 tooltip 文本（排查用）
      beanCost: '',             // F 本轮算力豆消耗
      cost: '',                 // 附加：本次 tokens（footer，仅记录）
      costRaw: '',
      reloadRecoveredFields: [] // 靠「刷新页面重抓」才补上的字段（诊断用：如耗时需刷新才拿到）
    };

    try {
      // 页面准备（打开标签、加载对话 iframe、开新对话）不占发送门，各任务并行进行，
      // 让较慢的 VM 就绪等待相互重叠。若已由重跑分支准备好页面则跳过。
      if (!this.page) await this.init();

      // —— 发送段（在账号内 sendGate 中串行执行）——
      // 上传附件 → 输入 → 点发送 → 确认已进入“生成中”。确认进入生成后才释放 gate，
      // 从而保证“上一条顺利发出去执行后，再发后续任务”。
      await this.sendGate(async () => {
        const ctx = this._ctx();

        // 多轮基线：记录发送「本轮」前页面已有的 AI 回答组数 / 完成信号(footer)数。
        // 之后「启动确认 / 完成判定 / 正文抓取」只认「超出基线的新增」，
        // 避免 follow-up 轮把上一轮遗留的旧气泡/旧 footer 误判为本轮已启动或已完成（多轮核心正确性）。
        this._beginTurn(await this._captureBaseline(), { question, clarificationAnswers: opts.clarificationAnswers });

        if (attachmentPaths.length > 0 && this.platform.fileInputSelector) {
          const fileInput = ctx.locator(this.platform.fileInputSelector);
          if (await fileInput.count() > 0) {
            await fileInput.setInputFiles(attachmentPaths);
            await this.page.waitForTimeout(2000);
          }
        }

        // 发送前设置对话选项（模型 / 对话模式 / 深度思考）；留空项读取当前配置，指定项失败阻断发送。
        await this._applyDialogOptions();

        const input = ctx.locator(this.platform.inputSelector).first();
        await input.waitFor({ timeout: 10000 });
        await input.click();
        await this._typeQuestion(input, question); // 短文逐字输入(ProseMirror 更稳)，超长文改粘贴(避免逐字超时)
        await this.page.waitForTimeout(300);
        await ctx.locator(this.platform.sendBtnSelector).first().click();
        // 发送刚点下就可能弹确认框（如“本次将消耗算力/是否继续”），先处理一次再等启动
        await this._dismissConfirmDialogs();
        await this.waitForGenerationStart(); // 确认任务已开始执行，再让下一条进入发送
        if (this.logger) this.logger.info(`       ↳ [${this.label}] 已发送，任务开始执行`);
      });

      // —— 等待 + 抓取段（gate 外，各任务并行）——
      const done = await this.waitForResponseComplete();
      completed = done.completed; completeReason = done.reason;

      // 抓取顺序：正文 → 产物分享(D，趁预览刚打开最新时立刻抓，晚了预览会自动收起) →
      //           tokens → 耗时 → 对话分享(C) → 算力豆(F)
      const ans = await this.extractLastAnswer();
      out.answer = ans.text; answerFromBubble = ans.fromBubble;

      // 正文优先用「点回答下方复制按钮」取到的规范文本（带 Markdown 格式，比 DOM innerText 准）；
      // 仅在「答案取自真实气泡」时才点复制（思考中/未完成态不点，避免复制到无意义中间态），
      // 拿到就覆盖，拿不到沿用 DOM 文本（不倒退）。answer-only 也走此增强（H 列即最终交付）。
      if (this.execution.copyAnswer !== false && answerFromBubble && ans.text) {
        const copied = await this._withCritical(() => this.extractAnswerViaCopy());
        if (copied && copied.trim()) {
          out.answer = copied.trim();
          if (this.logger) this.logger.info(`       ↳ [${this.label}] 正文改用「复制按钮」规范文本(${out.answer.length}字)`);
        }
      }

      if (this.execution.answerOnly) {
        // --answer-only：纯跑对话、不抓回填字段。仅 extractLastAnswer 是「完成判定」必需（否则无法判断
        // 成功/未完成、无法回填 H 列答案），不算「抓取回填数据」；其余分享链接/产物/耗时/算力豆/tokens
        // 抓取及补填/刷新重抓全部跳过。配合 --skip-writeback 即「只跑多轮对话，零抓取零回填」。
        if (this.logger) this.logger.info(`       ↳ [${this.label}] answer-only：仅取答案正文(完成判定必需)，跳过全部字段抓取`);
      } else {
        // 产物分享/耗时/对话分享依赖剪贴板或 tooltip，算力豆需等待当前回答消费栏，
        // 会被并发观察器切换动作打断，故整体置于抓取临界区（观察器读到即暂停切换）。
        // 正文、tokens 是纯 DOM 读取，不怕切换，放在临界区外。
        // 多轮中间轮：跳过「开面板」类抓取（产物分享/对话分享——开顶栏面板会
        // 改变对话视图、污染下一轮发送），只留 tokens/耗时/本轮算力豆；末轮再抓全字段。
        // 先读取当前回答消费；打开分享/产物面板可能暂时替换对话 DOM。
        out.beanCost = (await this._withCritical(() => this._pollBeanCost('', { timeoutMs: 0 }))).value;
        if (!skipPanelExtracts && this.execution.captureArtifact !== false) {
          const art = await this._withCritical(() => this.extractArtifactShareLink());
          out.artifactShareLink = art.link; out.hasArtifact = art.hasCard;
        }
        const costInfo = await this.extractCost();
        out.cost = costInfo.cost; out.costRaw = costInfo.raw;
        const durInfo = await this._withCritical(() => this.extractReportedDuration());
        out.reportedDuration = durInfo.value; out.reportedDurationRaw = durInfo.raw;
        if (!skipPanelExtracts) {
          out.shareLink = await this._withCritical(() => this.extractConversationShareLink());
        } else if (this.logger) {
          this.logger.info(`       ↳ [${this.label}] 多轮中间轮：已跳过分享链接/产物抓取（末轮再抓）`);
        }

        // 已显示的豆数直接保留；需要等待/刷新时放在最后，避免刷新干扰其他字段抓取。
        if (!out.beanCost) out.beanCost = (await this._withCritical(() => this.extractBeanCost())).value;

        // 补填：对话还开着时，对“应有却为空”的字段就地重抓（代价小，无需翻历史会话）
        await this._refillEmptyFields(out, question);
        // 就地补填仍缺关键字段时，刷新页面再抓一次（应对「耗时等字段答完后需刷新才渲染」）。
        out.reloadRecoveredFields = await this._reloadAndRefill(out, question);
      }

      endTime = Date.now();
    } catch (e) {
      endTime = Date.now();
      errorMsg = e.message;
    } finally {
      this.generating = false;
    }

    const answerText = out.answer || '';
    const incompleteText = this._looksIncomplete(answerText);
    // 未完成 = 超时/停滞/未启动（!completed），或正文是“思考中…”中间态（即便没超时，抓到的也不是最终答案）。
    // 这类失败与“抛异常失败(errorMsg)”分开标注，供重跑策略区别对待。
    const incomplete = !errorMsg && (!completed || incompleteText);
    const success = !errorMsg && !incomplete && answerText.trim().length > 0;
    return {
      question,
      // 失败/未完成时不回填“思考中…”长文垃圾，写简短状态标识（如 [未完成:timeout]），便于表格如实排查
      answer: errorMsg ? `[执行失败] ${errorMsg}`
            : success ? answerText
            : `[未完成:${completeReason}${incompleteText ? '/中间态' : ''}]`,
      shareLink: out.shareLink,              // C 对话分享链接
      artifactShareLink: out.artifactShareLink, // D 产物分享链接
      hasArtifact: out.hasArtifact,          // 是否检测到产物（诊断/补填判定用）
      reportedDuration: out.reportedDuration,   // E 耗时（平台上报）
      reportedDurationRaw: out.reportedDurationRaw, // E 原始 tooltip 文本（排查用）
      beanCost: out.beanCost,                // F 本轮算力豆消耗
      cost: out.cost,                        // 附加：本次 tokens（footer，仅记录）
      costRaw: out.costRaw,
      durationMs: endTime - startTime, // 附加：墙钟耗时（仅记录，不回填）
      startTime,
      endTime,
      executionConfig: this.executionConfig || null,
      clarificationInteractions: structuredClone(this._askForm?.history || []),
      errorCode: errorMsg?.startsWith('[CONFIG_ERROR]') ? 'CONFIG_ERROR' : null,
      errorMessage: errorMsg || null,
      success,
      incomplete,                    // 是否属于“超时/中间态未完成”（供 runWithRetry 决定是否重跑）
      completeReason,                // 完成/未完成原因：footer/stable/timeout/stall/nostart
      answerFromBubble,              // 诊断：正文是否来自真实答案气泡（false=可能抓到了思考态）
      reloadRecoveredFields: out.reloadRecoveredFields || [], // 诊断：靠刷新才补上的字段（如耗时需刷新）
      missingFields: success ? this._missingFields(out) : [] // “应有却为空”的字段（成功后才有意义）
    };
  }

  // 输入 query 到 ProseMirror 输入框：短文逐字输入（对 contenteditable 最稳）；
  // 超长文（>阈值）改用剪贴板粘贴——逐字 delay 累加会超时（CASE-28：几百行 prompt 模板逐字输入超 30s 卡死）。
  // ⚠️ 含换行的 query 绝不能走裸逐字：pressSequentially 会把 \n 当成 Enter 键发出，而聊天框
  //    Enter=发送，会导致「一条含换行的 query 在每个换行处被提前发送、拆成多条」。故只要含换行
  //    就走粘贴（原生插入，不产生 Enter）；逐字兜底也把换行改成 Shift+Enter 软换行。
  async _typeQuestion(input, question) {
    const q = question || '';
    const threshold = this.execution.pasteThreshold || 800; // 超过此长度改粘贴
    const hasNewline = /[\r\n]/.test(q);
    // 仅「短文且不含换行」才逐字；含换行（无论长短）一律走粘贴，避免 \n 触发 Enter 提前发送。
    if (q.length <= threshold && !hasNewline) {
      await input.pressSequentially(q, { delay: 12 }); // 短文逐字更可靠
      return;
    }
    // 长文或含换行：写系统剪贴板 → 聚焦输入框 → Ctrl+V 粘贴。粘贴对 ProseMirror 是原生插入，
    // 一次到位、不触发 Enter 发送、也不超时。
    try {
      await this.page.evaluate((text) => navigator.clipboard.writeText(text), q);
      await input.click();
      await this.page.keyboard.press('Control+V');
      await this.page.waitForTimeout(500);
      // 校验粘贴是否进去了（ProseMirror 文本非空）；没进去则回退到逐字（限一次，避免超长再次卡死时也有兜底）
      const got = ((await input.innerText().catch(() => '')) || '').trim();
      if (got.length < Math.min(20, q.length)) {
        if (this.logger) this.logger.warn(`       ↳ [${this.label}] 粘贴疑似未生效，回退逐字输入（换行转软换行，可能较慢）`);
        await this._typeCharsSafe(input, q);
      }
    } catch (e) {
      if (this.logger) this.logger.warn(`       ↳ [${this.label}] 粘贴失败，回退逐字输入（换行转软换行）: ${(e.message || '').split('\n')[0]}`);
      await this._typeCharsSafe(input, q);
    }
  }

  // 逐字输入兜底：按行拆分，行内逐字 pressSequentially（项目验证最稳），行间用 Shift+Enter 软换行，
  // 而非裸 \n——裸 \n 会被当成 Enter 触发聊天框「发送」，把一条 query 拆成多条。
  async _typeCharsSafe(input, question) {
    const lines = String(question || '').split(/\r\n|\r|\n/);
    for (let i = 0; i < lines.length; i++) {
      if (i > 0) await this.page.keyboard.press('Shift+Enter'); // 软换行，不发送
      if (lines[i]) await input.pressSequentially(lines[i], { delay: 2 });
    }
  }

  // Explicit options must be verified before sending; unspecified controls are observed only.
  async _applyDialogOptions() {
    const opt = this.execution.dialogOptions || {};
    const P = this.platform;
    this.executionConfig = { schema_version: 1, requested: { ...opt }, observed: {}, status: 'checking' };
    const fields = [
      ['model', '模型', P.modelDropdownSelector, P.modelOptionSelector],
      ['chatMode', '对话模式', P.chatModeTriggerSelector, P.chatModeOptionSelector],
      ['thinkingDepth', '深度思考', P.thinkingDepthTriggerSelector, P.thinkingDepthOptionSelector],
    ];
    try {
      for (const [key, label, trigger, option] of fields) {
        if (opt[key]) this.executionConfig.observed[key] = await this._pickDropdownOption(label, trigger, option, opt[key]);
        else {
          const visible = trigger ? this._ctx().locator(`:is(${trigger}):visible`) : null;
          this.executionConfig.observed[key] = visible && await visible.count() === 1 ? await readSelection(visible).catch(() => []) : [];
        }
      }
      // 模式/深度切换可能重置模型，发送前再核对完整配置，不能只凭中间状态宣布成功。
      for (const [key, label, trigger] of fields) {
        if (!opt[key]) continue;
        try {
          this.executionConfig.observed[key] = await verifySelection(
            this.page, this._ctx().locator(`:is(${trigger}):visible`), opt[key]);
        } catch (error) { throw configError(`最终核验${label}失败：${error.message.replace(/^\[CONFIG_ERROR\]\s*/, '')}`); }
      }
      this.executionConfig.status = Object.values(opt).some(Boolean) ? 'verified' : 'observed';
    } catch (error) {
      this.executionConfig.status = 'config_error';
      this.executionConfig.error = error.message;
      throw error;
    }
  }

  // 先找实际可点击的选项按钮；旧版仍支持文字选项。所有点击都保留 actionability 检查。
  async _pickDropdownOption(name, triggerSel, optionSel, wanted) {
    if (!triggerSel || !wanted) throw configError(`未配置${name}控件`);
    const ctx = this._ctx();
    const deadline = Date.now() + (this.execution.dialogOptionTimeoutMs ?? 10000);
    const diagnostic = { requested: wanted, stage: 'trigger', available: [] };
    if (this.executionConfig) (this.executionConfig.controls ||= {})[name] = diagnostic;
    // 即使设备沿用旧 config（.item-name），也识别新版覆盖在名称上方的 hit-area 按钮。
    const actionSel = name === '模型'
      ? (this.platform.modelOptionActionSelector || 'button[data-testid="model-selector-option"], button.item-hit-area') : null;
    const triggers = ctx.locator(`:is(${triggerSel}):visible`);
    const pause = () => this.page.waitForTimeout(Math.min(100, Math.max(0, deadline - Date.now())));
    const budget = () => Math.max(1, Math.min(1200, deadline - Date.now()));
    let opened = false, openedAt = 0, nativeFallback = false;
    let trigger;
    try {
      while (Date.now() < deadline) {
        if (this.page.isClosed()) throw configError(`设置${name}失败：页面已关闭`);
        if (await triggers.count() !== 1) {
          diagnostic.stage = 'trigger';
          diagnostic.trigger_count = await triggers.count();
          await pause(); continue;
        }
        trigger = triggers;
        if (!await trigger.isEnabled() || await trigger.getAttribute('aria-disabled') === 'true') {
          diagnostic.stage = 'trigger_disabled';
          await pause(); continue;
        }
        const candidates = await this._dropdownCandidates(optionSel, wanted, actionSel);
        diagnostic.available = candidates.map(c => c.label).filter(Boolean).slice(0, 30);
        const matching = candidates.filter(c => c.matches);
        if (!opened && !candidates.length) {
          const observed = await readSelection(trigger);
          if (observed.some(v => this._normOptionText(v) === this._normOptionText(wanted))) {
            diagnostic.stage = 'already_selected';
            return observed;
          }
        }
        if (matching.length > 1) throw configError(`设置${name}失败：有多个可见选项匹配「${wanted}」，未进行猜选`);
        if (matching.length === 1) {
          const option = matching[0].locator;
          diagnostic.stage = 'option_disabled';
          const disabled = await option.evaluate(el => !!el.closest(':disabled, [aria-disabled="true"], [inert]'));
          if (disabled) { await pause(); continue; }
          diagnostic.stage = 'option_click';
          try {
            await option.click({ timeout: budget() });
          } catch (error) {
            diagnostic.last_error = error.message;
            await pause(); continue; // 重渲染/短暂遮挡后重新找选项，不缓存失效的 nth。
          }
          diagnostic.stage = 'readback';
          await this.page.keyboard.press('Escape').catch(() => {});
          const observed = await verifySelection(this.page, trigger, wanted);
          diagnostic.stage = 'verified';
          if (this.logger) this.logger.info(`       ↳ [${this.label}] 已验证${name} = ${wanted}`);
          return observed;
        }
        if (!opened) {
          diagnostic.stage = 'trigger_click';
          try {
            await trigger.click({ timeout: budget() });
            opened = true; openedAt = Date.now();
          } catch (error) { diagnostic.last_error = error.message; }
        } else {
          diagnostic.stage = candidates.length ? 'option_missing' : 'menu_wait';
          // 某些旧版 Lit 模式/深度按钮需 DOM click；先 trial 验证没有遮挡，禁止穿透弹窗。
          if (!actionSel && !candidates.length && !nativeFallback && Date.now() - openedAt >= 800) {
            nativeFallback = true;
            try {
              await trigger.click({ trial: true, timeout: budget() });
              await trigger.evaluate(el => el.click());
            } catch (error) { diagnostic.last_error = error.message; }
          }
        }
        await pause();
      }
      const reasons = {
        trigger: '触发控件未就绪或存在多个可见入口', trigger_disabled: '触发控件不可用',
        trigger_click: '触发控件被遮挡或尚未稳定', menu_wait: '菜单未展开或选项未加载',
        option_missing: '菜单中没有精确匹配的选项', option_disabled: '目标选项不可用',
        option_click: '目标选项被遮挡或尚未稳定',
      };
      throw configError(`设置${name}失败：${reasons[diagnostic.stage] || '切换超时'}；请求「${wanted}」` +
        (diagnostic.available.length ? `；可见选项：${diagnostic.available.join(' / ')}` : ''));
    } catch (e) {
      await this.page.keyboard.press('Escape').catch(() => {});
      throw e.message?.startsWith('[CONFIG_ERROR]') ? e : configError(`设置${name}失败：请求「${wanted}」，阶段 ${diagnostic.stage}；${e.message}`);
    }
  }

  _normOptionText(s) {
    return ('' + (s || '')).replace(/[\s　 ]/g, '')
      .replace(/[（【〔]/g, '(').replace(/[）】〕]/g, ')').toLowerCase();
  }

  async _dropdownCandidates(optionSel, wanted, actionSel) {
    const ctx = this._ctx();
    // 新版按钮为唯一的点击目标，不能再回落到被按钮覆盖的 .item-name。
    const actions = actionSel ? ctx.locator(`:is(${actionSel}):visible`) : null;
    const options = actions && await actions.count() ? actions
      : optionSel ? ctx.locator(`:is(${optionSel}):visible`) : ctx.getByText(wanted, { exact: true });
    const result = [];
    for (let i = 0; i < await options.count(); i++) {
      const locator = options.nth(i);
      if (!await locator.isVisible()) continue;
      const label = (await locator.getAttribute('aria-label')) || (await locator.innerText()).trim();
      result.push({ locator, label, matches: this._normOptionText(label) === this._normOptionText(wanted) });
    }
    return result;
  }

  // 正文是否是“未完成中间态”（思考过程而非最终答案）：以配置的中间态标记词开头即算；空也算未完成。
  _looksIncomplete(text) {
    const t = (text || '').trim();
    if (!t) return true;
    const markers = this.execution.incompleteMarkers || ['思考中'];
    return markers.some(m => m && t.startsWith(m));
  }

  // 需要“非空”的回填字段清单（可配置）。artifactShareLink 仅在确有产物时才要求。
  _requiredFields() {
    return this.execution.requiredFields ||
      ['conversationShareLink', 'artifactShareLink', 'duration', 'beanCost'];
  }

  // 在给定抓取结果 out 上，判断哪些必填字段“应有却为空”
  _missingFields(out) {
    // --answer-only：只抓答案、不抓字段，没有任何“应有却为空”的字段，返回空（也不因缺失触发重跑）
    if (this.execution.answerOnly) return [];
    // 多轮中间轮：跳过了开面板抓取(分享链接/产物)，这些字段不算缺失，避免补填时开面板
    const panelFields = this._skipPanelFields ? ['conversationShareLink', 'artifactShareLink'] : null;
    const missing = [];
    for (const f of this._requiredFields()) {
      if (panelFields && panelFields.includes(f)) continue;
      if (f === 'conversationShareLink') { if (!out.shareLink) missing.push(f); }
      else if (f === 'artifactShareLink') { if (out.hasArtifact && !out.artifactShareLink) missing.push(f); }
      else if (f === 'duration') { if (!out.reportedDuration) missing.push(f); }
      else if (f === 'beanCost') { if (!out.beanCost) missing.push(f); }
    }
    return missing;
  }

  // 补填：对话仍开着时，对“应有却为空”的字段就地重抓若干轮，直到抓齐或轮次用尽。
  // 整个补填过程都在抓关键字段（分享链接/耗时/算力豆），故整体置于抓取临界区，避免被观察器切换打断。
  async _refillEmptyFields(out, question) {
    const rounds = this.execution.refillRounds != null ? this.execution.refillRounds : 2;
    for (let r = 0; r < rounds; r++) {
      const missing = this._missingFields(out);
      if (missing.length === 0) return;
      if (this._beanCostAttempt?.expectedTurn && await this._beanCostTurnKey().catch(() => '') !== this._beanCostAttempt.expectedTurn) return;
      if (this.logger) this.logger.info(`       ↳ 字段补抓(第 ${r + 1} 次，不重新发送问题): ${missing.join(', ')}`);
      await this._withCritical(async () => {
        for (const f of missing) {
          try {
            if (f === 'conversationShareLink') {
              out.shareLink = await this.extractConversationShareLink();
            } else if (f === 'artifactShareLink') {
              const a = await this.extractArtifactShareLink();
              out.artifactShareLink = a.link; out.hasArtifact = a.hasCard;
            } else if (f === 'duration') {
              const d = await this.extractReportedDuration();
              out.reportedDuration = d.value; out.reportedDurationRaw = d.raw;
            } else if (f === 'beanCost') {
              out.beanCost = (await this.extractBeanCost({ reload: false })).value;
            }
          } catch (_) { /* 单字段补填失败不影响其他字段，留待下一轮或最终判缺失 */ }
        }
      });
    }
  }

  // 刷新重抓：就地补填后仍有关键字段为空时，reload 当前对话页（保持在本对话，不新建）再抓一次。
  // 针对实测现象：回答完毕后「耗时(E)」等字段第一时间抓不到，刷新页面后才正常渲染。
  // 返回本次靠刷新才补上的字段名数组（供诊断记录「XX 需刷新才拿到」）。
  async _reloadAndRefill(out, question) {
    if (!this.execution.refillReloadOnce) return [];        // 默认关闭；开启才刷新重抓
    if (this.multiTurn) return [];                          // 多轮会话禁用 reload：会打乱对话 iframe 状态，连累后续轮发送失败
    if (this._beanCostAttempt?.expectedTurn && await this._beanCostTurnKey().catch(() => '') !== this._beanCostAttempt.expectedTurn) return [];
    // 算力豆已有独立的「刷新一次 + 会话核对」，不再因它缺失重复整页刷新。
    const before = this._missingFields(out).filter(f => f !== 'beanCost');
    if (before.length === 0) return [];                      // 没缺失，不必刷新
    if (this.logger) this.logger.info(`       ↳ 补填仍缺 ${before.join(', ')}，刷新页面重抓一次...`);
    try {
      await this.page.reload({ waitUntil: 'domcontentloaded', timeout: this.execution.timeout || 60000 });
      this.frame = await this._waitForFrame(this.execution.timeout || 60000);
      await this.page.waitForTimeout(1500); // 等 SPA 恢复该对话内容
    } catch (e) {
      if (this.logger) this.logger.warn(`       ↳ 刷新重抓失败（忽略）: ${e.message}`);
      return [];
    }
    await this._refillEmptyFields(out, question);           // 刷新后再补填
    const after = this._missingFields(out);
    const recovered = before.filter(f => !after.includes(f)); // 刷新前缺、刷新后补上的
    if (recovered.length && this.logger) {
      this.logger.info(`       ↳ 刷新后补上: ${recovered.join(', ')}`);
    }
    return recovered;
  }

  // 供外部巡检：当前任务是否“正在生成/执行中”（读缓存标记，不触发页面操作，避免与抓取抢占）
  isGenerating() {
    return this.generating;
  }

  // 纳米 Work 的发送/停止共用 .send-btn，按钮可用并不等于生成中。
  // 新版使用 icon_pause.svg，旧版为方形 SVG；testid 在新版暂停态也可能仍为 send-button。
  // Web 等待、桌面巡检及续作共用此判定，兼容旧配置的宽泛候选选择器。
  async _probeGenerating() {
    try {
      const candidates = this._ctx().locator(this.platform.stopSignalSelector);
      for (const candidate of await candidates.all()) {
        if (!await candidate.isVisible()) continue;
        const generating = await candidate.evaluate(el => {
          if (!el.matches('button.send-btn')) return true; // 显式配置的其他停止控件
          if (el.querySelector('img[src*="icon_pause.svg"], svg rect[rx="4"], .send-btn-spinner, animateTransform')) return true;
          if (el.querySelector('img[src*="icon_send.svg"]') || el.classList.contains('send-btn--noop')) return false;
          const label = (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').trim();
          return /^(停止|暂停|暫停|Stop|Pause)(生成|回答| generating| generation| response)?$/i.test(label)
            || el.getAttribute('data-testid') === 'abort-button';
        });
        if (generating) return true;
      }
    } catch { return false; }
    return false;
  }

  // 抓取临界区包装：进入期间置占用标记，让并发观察器暂停切换（避免打断剪贴板/明细弹窗/tooltip）。
  // 无论成功失败都释放标记。供 extractConversationShareLink/extractArtifactShareLink/
  // extractBeanCost/extractReportedDuration 等“怕被切换打断”的抓取共用。
  async _withCritical(fn) {
    _enterCritical();
    try { return await fn(); }
    finally { _leaveCritical(); }
  }

  // 确认任务“已开始执行”：点发送后等到出现“生成中”信号，或答案气泡开始出现。
  // 期间持续处理可能弹出的确认框。到点仍未启动则抛错，交由重试/失败处理。
  async waitForGenerationStart() {
    const startTimeout = this.execution.generationStartTimeout || 120000;
    const ctx = this._ctx();
    const groups = ctx.locator(this.platform.answerGroupSelector || '.chat-group.assistant');
    const bubbleSel = this.platform.answerSelector;
    const deadline = Date.now() + startTimeout;

    const base = this._baseGroups(); // 多轮：只认「基线之后新增的回答组」为本轮已启动，忽略上一轮旧气泡
    while (Date.now() < deadline) {
      if (await this._dismissConfirmDialogs()) {
        // 提交仍在途时也可能有生成图标/旧答案，不能据此释放下一条发送。
        await this.page.waitForTimeout(500);
        continue;
      }
      if (await this._probeGenerating()) { this.generating = true; return; }
      // 兜底：极快返回的任务可能没捕捉到“生成中”，看是否已出现「本轮新增」的真实答案气泡
      try {
        const n = await groups.count();
        if (n > base && bubbleSel && (await groups.nth(n - 1).locator(bubbleSel).count()) > 0) {
          this.generating = true; return;
        }
      } catch {}
      await this.page.waitForTimeout(1000);
    }
    throw new Error('任务发送后未在预期时间内开始执行（未检测到“生成中”信号）');
  }

  // 自动处理执行过程中的弹窗/反问，让任务顺利继续：
  //  · 专家「反问选择题」卡片（work.n.cn 内联 chat-ask-form-card，非 modal）→ 逐题各选一个，点“提交”；
  //  · 「工作流/工具确认」卡片（tool-confirm-modal，Shadow DOM 内）→ 选一个选项，点“提交”；
  //  · 选择题弹窗（modal，需先勾选再提交）→ 逐题各勾一个，点“提交”；
  //  · 纯确认框（反问/授权/风险确认）→ 点“确认/继续/允许…”类按钮。
  // 返回是否对弹窗/反问做了处理（true 表示“有交互待处理”，调用方据此避免误判任务完成）。
  async _dismissConfirmDialogs() {
    // 受保护操作固定选择第 1 项，必须先走专用处理；失败不可落回通用表单并误提交其他项。
    if (await this._handleProtectedOperation()) return true;
    // 先处理内联的「专家反问」选择题卡片（最常见，且不是 modal）
    if (await this._handleAskForms()) return true;
    // 再处理「工作流/工具确认」卡片（tool-confirm-modal，复杂任务规划 Workflow 时弹出）
    try { if (await this._handleToolConfirm()) return true; } catch (_) {}
    if (await this._dismissModalConfirmDialogs()) return true;
    // 先解除工具/确认框遮挡，再处理纳米 Work 续作卡片；续作错误必须上抛。
    return this._handleWorkContinuation();
  }

  async _handleProtectedOperation() {
    // 客户端 ask-user-floating.ts 的浮层结构；不按标题、描述或选项文案识别。
    const cards = this._ctx().locator(this.platform.protectedOperationSelector ||
      '.chat-ask-form-floating .chat-ask-form-card, .chat-ask-form-floating chat-question-form-card');
    const state = this._protectedOperation || (this._protectedOperation = { pending: null });
    for (let i = await cards.count() - 1; i >= 0; i--) {
      const card = cards.nth(i);
      if (!await card.isVisible()) continue;
      const fail = detail => new Error(`[NAMI_PROTECTED_OPERATION] ${detail}；未自动提交其他选项`);
      const groups = card.locator('.ask-form__options');
      const options = card.locator('.ask-form__option');
      // 普通多选、填空、三项及以上反问继续使用原反问处理器。
      if (await groups.count() !== 1 || await groups.getAttribute('aria-multiselectable') === 'true' ||
          await options.count() !== 2 || await card.locator(askForm.TEXT_FIELDS).count() > 0) continue;
      // questionKey 标识逻辑请求；旧组件无此属性时只用内容区分快照，不解释文案。
      const readKey = () => card.evaluate(el => el.questionKey || JSON.stringify([
        el.querySelector('.ask-form__title')?.textContent,
        el.querySelector('.ask-form__desc')?.textContent,
        [...el.querySelectorAll('.ask-form__option-label')].map(opt => opt.textContent)
      ]), undefined, { timeout: this.execution.protectedOperationDomTimeoutMs ?? 1500 }).catch(() => null);
      const key = await readKey();
      if (!key) {
        // Lit 重渲染期间旧卡片 locator 可能短暂脱离 DOM。保留待处理信号，
        // 让下一轮重新定位当前可见卡片，而不是把一次渲染抖动记成失败。
        state.pending = null;
        return true;
      }
      if (state.pending?.key === key) {
        if (Date.now() - state.pending.submittedAt > 15000) throw fail('第 1 项已提交，但确认卡片超过 15 秒未消失');
        return true; // 等待提交结果，不重复批准同一请求，也不把等待中的旧答案判成完成。
      }
      const first = options.nth(0), second = options.nth(1);
      const selectedHints = askForm.selectedHintsFor(this.platform);
      const selected = opt => askForm.isSelectedOption(opt, selectedHints);
      const submit = card.locator(this.platform.askFormSubmitSelector || '.ask-form__btn--ok');
      const submitWasEnabled = await submit.isEnabled().catch(() => false);
      let didClick = false;
      if (!await selected(first)) {
        const targets = [
          first.locator('input[type="radio"], input[type="checkbox"]').first(),
          first.locator('[role="radio"], [role="option"], [role="menuitemradio"], button, .ask-form__option-label').first(),
          first
        ];
        for (const target of targets) {
          if (await target.count().catch(() => 0) === 0 || !await target.isVisible().catch(() => false)) continue;
          try {
            const inputType = await target.getAttribute('type').catch(() => null);
            if (inputType === 'radio' || inputType === 'checkbox') await target.check({ force: true, timeout: 1200 });
            else await target.click({ force: true, timeout: 1200 });
            didClick = true;
          } catch (_) { continue; }
          const clickedDeadline = Date.now() + 1200;
          while (!await selected(first) && Date.now() < clickedDeadline) await this.page.waitForTimeout(50);
          if (await selected(first)) break;
        }
      }
      const deadline = Date.now() + 2000;
      while ((!await selected(first) || await selected(second)) && Date.now() < deadline) await this.page.waitForTimeout(50);
      const fallbackSelection = didClick && !submitWasEnabled && !await selected(second) && await submit.isEnabled().catch(() => false);
      if ((!await selected(first) && !fallbackSelection) || await selected(second)) throw fail('未能确认第 1 项已选中');
      if (await submit.count() !== 1 || !await submit.isVisible() || !await submit.isEnabled()) throw fail('提交按钮不可用');
      // 等待 Lit 更新后再次核对，防止换题时沿用上一题的选中状态。
      const currentKey = await readKey();
      if (!currentKey || currentKey !== key) {
        state.pending = null;
        this.logger?.info(`       ↳ [${this.label}] 反问卡片已刷新，重新读取当前题目后再提交`);
        return true;
      }
      await submit.click({ timeout: 2000 });
      state.pending = { key, submittedAt: Date.now() };
      if (this.logger) this.logger.info(`       ↳ [${this.label}] 受保护操作浮层：已选择第 1 项并提交，等待卡片关闭`);
      return true;
    }
    state.pending = null;
    return false;
  }

  async waitForProtectedOperations() {
    const deadline = Date.now() + (this.execution.generationStartTimeout || 120000);
    while (await this._handleProtectedOperation() || await this._handleAskForms()) {
      if (Date.now() >= deadline) throw new Error('[NAMI_PROTECTED_OPERATION] 确认/反问浮层持续待处理，已阻止新建对话');
      await this.page.waitForTimeout(200);
    }
  }

  async _dismissModalConfirmDialogs() {
    const dialogSel = this.platform.confirmDialogSelector;
    if (!dialogSel) return false;
    const ctx = this._ctx();
    try {
      // 可能同时挂着隐藏的旧弹窗和当前弹窗，必须从最后一个可见弹窗开始处理。
      const scope = await this._findVisibleDialog(ctx, dialogSel);
      if (!scope) return false;

      // 选择题弹窗：先逐题勾选（每题一个），全部勾完再点“提交”让任务继续
      const choice = await this._selectChoicesInDialog(dialogSel, { scope });
      if (choice.hasChoices) {
        if (this.logger && choice.clicked > 0) {
          this.logger.info(`       ↳ [${this.label}] 选择题弹窗：本轮勾选 ${choice.clicked} 项（共 ${choice.groups} 题）`);
        }
        await this.page.waitForTimeout(500); // 勾选后“提交”常从禁用变可用，稍等
        const submitTexts = this.platform.submitButtonTexts ||
          ['提交', '确定', '确认', '完成', '下一步', '继续', '发送', '开始', '执行'];
        if (await this._clickDialogButton(scope, this.platform.submitButtonSelectors, submitTexts, '选择题提交')) {
          return true;
        }
        // 选项已经处理，按钮可能还在等待前端状态更新。保留“待处理”信号，
        // 让外层轮询再次尝试，而不是把任务误判为已完成。
        return true;
      }

      // 纯确认框：点“确认/继续/允许…”类按钮
      return await this._clickDialogButton(scope,
        this.platform.confirmButtonSelectors, this.platform.confirmButtonTexts, '确认弹窗');
    } catch (_) { /* 弹窗探测/点击失败不影响主流程 */ return false; }
  }

  async _findVisibleDialog(ctx, dialogSel) {
    const dialogs = ctx.locator(dialogSel);
    const count = await dialogs.count().catch(() => 0);
    for (let i = count - 1; i >= 0; i--) {
      const dialog = dialogs.nth(i);
      if (await dialog.isVisible().catch(() => false)) return dialog;
    }
    return null;
  }

  // 填写、选择、提交作为同一临界区，避免巡检中途切换会话。
  async _handleAskForms() {
    return this._withCritical(() => askForm.handleAskForm(this));
  }

  // 处理「工作流/工具确认」卡片（tool-confirm-modal，如“确认要运行工作流完成该任务吗?”）：
  // 选一个选项（默认首个/已预选，通常是“是，运行工作流”）后点“提交”。该卡片渲染在 open Shadow DOM 内，
  // Playwright 的 CSS locator 可穿透命中，故与普通元素同样处理。单题（卡片本身即选项容器）。
  async _handleToolConfirm() {
    const cardSel = this.platform.toolConfirmSelector || 'tool-confirm-modal, .panel[role="dialog"]';
    const ctx = this._ctx();
    const card = await this._findVisibleDialog(ctx, cardSel);
    if (!card) return false;

    const optSel = this.platform.toolConfirmOptionSelector || '.opt';
    const hints = this.platform.toolConfirmSelectedHints || ['selected'];
    const opts = card.locator(optSel);
    const n = await opts.count().catch(() => 0);
    const submitSel = this.platform.toolConfirmSubmitSelector || '.btn-submit';
    const submitCount = await card.locator(submitSel).count().catch(() => 0);
    // `.panel[role=dialog]` 是兼容旧版工作流组件的兜底选择器，范围很宽。
    // 没有工具选项或专用提交按钮时交回通用弹窗处理，避免普通选择题被提前截断。
    const isToolElement = await card.evaluate(el => el.matches('tool-confirm-modal')).catch(() => false);
    if (!isToolElement && n === 0 && submitCount === 0) return false;

    // 选一个选项：优先保留已选中的（含 selected 提示 class），否则点第一个
    try {
      if (n > 0) {
        let already = false;
        for (let i = 0; i < n; i++) {
          const c = (await opts.nth(i).getAttribute('class').catch(() => '')) || '';
          const aria = await opts.nth(i).getAttribute('aria-selected').catch(() => null) ||
            await opts.nth(i).getAttribute('aria-checked').catch(() => null);
          if (aria === 'true' || hints.some(h => c.includes(h))) { already = true; break; }
        }
        if (!already) {
          await opts.first().click({ timeout: 2000 }).catch(() => {});
          if (this.logger) this.logger.info(`       ↳ [${this.label}] 工作流确认：已选第 1 个选项（共 ${n} 项）`);
        }
        await this.page.waitForTimeout(300);
      }
    } catch (_) {}

    const submitSelectors = [submitSel, ...(this.platform.submitButtonSelectors || [])];
    const submitTexts = this.platform.submitButtonTexts || ['提交', '确定', '发送', '完成', '下一步'];
    const ok = await this._clickDialogButton(card, submitSelectors, submitTexts, '工作流确认提交');
    if (ok && this.logger) this.logger.info(`       ↳ [${this.label}] 已提交工作流确认，任务将继续执行`);
    return true; // 卡片仍在=有确认待处理；提交成功后卡片消失，下一轮自然返回 false
  }

  // 在弹窗范围内点一个按钮：先按配置选择器（最稳），再按文案匹配；仅点弹窗内的按钮避免误点页面其他按钮。
  async _clickDialogButton(scope, selectors, texts, tag) {
    for (const sel of (selectors || [])) {
      const btn = scope.locator(sel).first();
      if (await btn.count() === 0 || !await btn.isVisible().catch(() => false)) continue;
      if (!await btn.isEnabled().catch(() => false)) continue;
      try {
        await btn.click({ timeout: 2000 });
        if (this.logger) this.logger.info(`       ↳ [${this.label}] 已点击${tag}按钮(${sel})`);
        await this.page.waitForTimeout(400);
        return true;
      } catch (_) {}
    }
    for (const text of (texts || [])) {
      const btn = scope.locator(`button:has-text("${text}"), [role="button"]:has-text("${text}")`).first();
      if (await btn.count() === 0 || !await btn.isVisible().catch(() => false)) continue;
      if (!await btn.isEnabled().catch(() => false)) continue;
      try {
        await btn.click({ timeout: 2000 });
        if (this.logger) this.logger.info(`       ↳ [${this.label}] 已点击${tag}“${text}”`);
        await this.page.waitForTimeout(400);
        return true;
      } catch (_) {}
    }
    return false;
  }

  // 选择题弹窗/反问卡片：在容器内逐题勾选一个选项（每题选第一个未选中的）。返回 {hasChoices, clicked, groups}。
  // 通用兼容：原生 radio/checkbox 优先，无原生时兜底常见自定义控件；分组不依赖 class，用“最近的、
  // 含≥2个选项的祖先”把选项自动聚成一道题（原生 radio 按 name 分组）。
  // opts 可覆盖内置规则：{ optionSel, groupSel, selectedHints }（用于已知结构的反问卡片，最稳）。
  async _selectChoicesInDialog(dialogSel, opts = {}) {
    const nativeSel = opts.optionSel || this.platform.choiceOptionSelector || 'input[type=radio], input[type=checkbox]';
    const customSel = opts.optionSel || this.platform.choiceOptionSelector ||
      '[role=radio],[role=checkbox],[role=option],[role=menuitemradio],[role=menuitemcheckbox],' +
      '.el-radio,.el-checkbox,.ant-radio-wrapper,.ant-checkbox-wrapper,.n-radio,.n-checkbox,' +
      '[class*=option],[class*=choice]';
    const groupSel = opts.groupSel || this.platform.choiceGroupSelector || '';
    const selectedHints = opts.selectedHints ||
      ((this.platform.choiceSelectedHints && this.platform.choiceSelectedHints.length)
        ? this.platform.choiceSelectedHints : ['selected', 'active', 'checked']);
    try {
      // 通过 Playwright locator 查找元素，才能穿透纳米 Work 的 open Shadow DOM。
      // 旧实现把选择器交给 document.querySelectorAll，只能看到 light DOM，因而
      // 弹窗虽然被探测到，选项却始终没有被勾选，禁用的“提交”按钮也就不会放行。
      const scope = opts.scope || await this._findVisibleDialog(this._ctx(), dialogSel);
      if (!scope) return { hasChoices: false, clicked: 0, groups: 0 };

      const native = scope.locator(nativeSel);
      const nativeCount = await native.count().catch(() => 0);
      const nativeInfo = nativeCount > 0
        ? await native.evaluateAll((els) => {
          const visible = el => {
            const r = el.getBoundingClientRect();
            if (r.width <= 0 || r.height <= 0) return false;
            const st = getComputedStyle(el);
            return st.visibility !== 'hidden' && st.display !== 'none';
          };
          const associatedLabel = el => {
            if (el.closest('label')) return el.closest('label');
            if (!el.id) return null;
            const root = el.getRootNode();
            return [...root.querySelectorAll('label')].find(label => label.getAttribute('for') === el.id) || null;
          };
          // 原生控件常被样式隐藏，关联 label 仍是可见、可点击的选项。
          const visibleIndexes = els.map((el, i) => visible(el) || visible(associatedLabel(el)) ? i : -1).filter(i => i >= 0);
          const leaves = visibleIndexes.filter(i => !visibleIndexes.some(j => j !== i && els[j].contains(els[i])));
          const groups = [];
          const groupId = el => {
            if (el.type === 'radio' && el.name) return `name:${el.name}`;
            let cur = el.parentElement;
            while (cur && visibleIndexes.filter(i => cur.contains(els[i])).length < 2) cur = cur.parentElement;
            const node = cur || el;
            let id = groups.indexOf(node);
            if (id < 0) { groups.push(node); id = groups.length - 1; }
            return id;
          };
          return {
            usingNative: leaves.length > 0,
            leaves: leaves.map(index => ({
              index,
              checked: !!els[index].checked,
              group: groupId(els[index])
            }))
          };
        }).catch(() => ({ usingNative: false, leaves: [] }))
        : { usingNative: false, leaves: [] };

      let candidates = native;
      let info = nativeInfo;
      if (!info.usingNative) {
        candidates = scope.locator(customSel);
        info = await candidates.evaluateAll((els, { groupSel, selectedHints }) => {
          const visible = el => {
            const r = el.getBoundingClientRect();
            if (r.width <= 0 || r.height <= 0) return false;
            const st = getComputedStyle(el);
            return st.visibility !== 'hidden' && st.display !== 'none';
          };
          const classStr = el => {
            const c = el.className;
            return (typeof c === 'string' ? c : (c && c.baseVal) || '').toLowerCase();
          };
          const checked = el => {
            const aria = el.getAttribute('aria-checked') || el.getAttribute('aria-selected');
            if (aria === 'true') return true;
            if (selectedHints.some(h => classStr(el).includes(h))) return true;
            const input = el.querySelector('input[type=radio],input[type=checkbox]');
            return !!(input && input.checked);
          };
          const visibleIndexes = els.map((el, i) => visible(el) ? i : -1).filter(i => i >= 0);
          const leaves = visibleIndexes.filter(i => !visibleIndexes.some(j => j !== i && els[j].contains(els[i])));
          // 纯自定义控件至少需要两个候选，避免把确认框里的装饰元素当成选项。
          if (leaves.length < 2) return { usingNative: false, leaves: [] };

          const groups = [];
          const groupId = el => {
            let cur = el.parentElement;
            while (cur) {
              if (groupSel && cur.matches(groupSel)) break;
              if (!groupSel && leaves.filter(i => cur.contains(els[i])).length >= 2) break;
              cur = cur.parentElement;
            }
            const node = cur || el.parentElement || el;
            let id = groups.indexOf(node);
            if (id < 0) { groups.push(node); id = groups.length - 1; }
            return id;
          };
          return {
            usingNative: true,
            leaves: leaves.map(index => ({ index, checked: checked(els[index]), group: groupId(els[index]) }))
          };
        }, { groupSel, selectedHints });
      }

      if (!info.usingNative || info.leaves.length === 0) {
        return { hasChoices: false, clicked: 0, groups: 0 };
      }
      const grouped = new Map();
      for (const leaf of info.leaves) {
        if (!grouped.has(leaf.group)) grouped.set(leaf.group, []);
        grouped.get(leaf.group).push(leaf);
      }
      let clicked = 0;
      for (const leaves of grouped.values()) {
        if (leaves.some(leaf => leaf.checked)) continue;
        const target = candidates.nth(leaves[0].index);
        try {
          await target.scrollIntoViewIfNeeded({ timeout: 2000 }).catch(() => {});
          await target.click({ timeout: 2000 });
          clicked++;
        } catch (_) {
          // 隐藏的原生 input 由 label 触发，保留同一 locator 作用域，仍可穿透 Shadow DOM。
          try {
            await target.evaluate(el => (el.closest('label') || el).click());
            clicked++;
          } catch (_) {}
        }
      }
      return { hasChoices: true, clicked, groups: grouped.size };
    } catch (_) {
      return { hasChoices: false, clicked: 0, groups: 0 };
    }
  }

  // 等待回答完成。这些是多阶段 Agent 任务（思考/工具/产物），可能跑很久。
  // 完成的“强信号”是本次消耗 footer 出现（仅在回答彻底结束后才渲染）；
  // 辅以停止态(生成中) + 真实答案气泡文本稳定，避免在“思考中”阶段过早提取。
  // 等待回答完成，返回 { completed, reason }。多阶段 Agent 任务（思考/工具/产物）可能跑很久。
  // 完成强信号=消耗 footer 出现（仅回答彻底结束才渲染），辅以真实答案气泡文本稳定。
  // 未完成会区分原因：timeout（等满上限）/ stall（长时间无进展，多为卡在无法处理的弹窗）/ nostart（迟迟不启动）。
  async waitForResponseComplete() {
    const timeout = this.execution.responseTimeout || 1200000;
    const startTimeout = this.execution.generationStartTimeout || 120000;
    const stallTimeout = this.execution.stallTimeout || 0;
    const ctx = this._ctx();
    const footer = this.platform.costSelector ? ctx.locator(this.platform.costSelector).last() : null;
    const groups = ctx.locator(this.platform.answerGroupSelector || '.chat-group.assistant');
    const bubbleSel = this.platform.answerSelector;

    const deadline = Date.now() + timeout;
    const startDeadline = Date.now() + startTimeout;
    // 进入本方法前已由 waitForGenerationStart 确认任务已启动，故 sawGenerating 起始即为 true，
    // 避免“抓取瞬间恰好没看到生成中信号”被误判为“迟迟不启动”而提前退出。
    let sawGenerating = true, lastText = null, stable = 0;
    let lastProgressAt = Date.now(); // 最近一次“有进展”（生成中 / 处理了弹窗 / 答案文本变化）的时刻
    const finish = (completed, reason) => { this.generating = false; return { completed, reason }; };

    while (Date.now() < deadline) {
      // 执行过程中可能弹确认框 / 专家反问选择题，发现即处理（勾选并提交）让任务继续。
      // 只要本轮处理了交互，就重置稳定计数并跳过“完成判定”，避免把反问前的引导文本误判为最终答案。
      if (await this._dismissConfirmDialogs()) {
        stable = 0; lastText = null; this.generating = true; lastProgressAt = Date.now();
        await this.page.waitForTimeout(1500);
        continue;
      }

      const generating = await this._probeGenerating();
      this.generating = generating; // 维护巡检可见的“正在执行”标记
      if (generating) { sawGenerating = true; stable = 0; lastText = null; lastProgressAt = Date.now(); await this.page.waitForTimeout(1500); continue; }

      // 完成强信号：消耗 footer 出现（“本次回答消耗…”仅在结束后才有）。
      // 多轮：只接受阶段基线之后最新回答的 footer，旧轮次迟到的消费栏不能作为完成信号。
      if (footer && await this._hasCurrentCompletionFooter()) {
        if (await this._settleCompletion() && await this._hasCurrentCompletionFooter()) return finish(true, 'footer');
        stable = 0; lastText = null;
        continue;
      }

      // 兜底：真实答案气泡出现且文本连续两次稳定（“思考中”不是答案气泡，不会误判）。
      // 多轮：必须是「基线之后新增的组」（n > baseGroups），否则读到的是上一轮旧气泡的稳定文本。
      let txt = '', hasBubble = false;
      try {
        const n = await groups.count();
        if (n > this._completionBaseline().groupCount) {
          const g = groups.nth(n - 1);
          if (bubbleSel) hasBubble = (await g.locator(bubbleSel).count()) > 0;
          txt = (await g.innerText().catch(() => '')).trim();
        }
      } catch {}

      if (txt && txt !== lastText) lastProgressAt = Date.now(); // 答案文本在变=有进展

      if (!sawGenerating && !txt) {
        if (Date.now() > startDeadline) return finish(false, 'nostart'); // 迟迟不启动
        await this.page.waitForTimeout(1000);
        continue;
      }
      if (hasBubble && txt && txt === lastText) {
        stable++;
        if (stable >= 2 && await this._settleCompletion()) return finish(true, 'stable');
      }
      else stable = 0;
      lastText = txt;

      // 停滞快速失败：长时间既非生成中、又无 footer、又无真实答案气泡（多为卡在无法自动处理的弹窗/异常），
      // 不必干等到 responseTimeout。流式输出中 has-copy 气泡的 txt 会变、lastProgressAt 持续刷新，不会误判。
      if (stallTimeout && !hasBubble && (Date.now() - lastProgressAt > stallTimeout)) {
        return finish(false, 'stall');
      }

      await this.page.waitForTimeout(1500);
    }
    return finish(false, 'timeout'); // 等满 responseTimeout 仍无完成信号
  }

  // 返回 { text, fromBubble }。fromBubble=true 表示取自真实答案气泡（.chat-bubble.has-copy）；
  // false=回退到整组文本（可能抓到“思考中…”思考态），供上层判定是否为有效最终答案。
  async extractLastAnswer() {
    const ctx = this._ctx();
    const groups = ctx.locator(this.platform.answerGroupSelector || '.chat-group.assistant');
    const count = await groups.count();
    // 多轮：本轮回答是「基线之后新增的组」；若组数没超过基线，说明本轮回答还没渲染出来，返回空
    // （避免误抓上一轮的旧答案）。最后一组即本轮回答（本轮已完成，新组排在末尾）。
    if (count === 0 || count <= this._baseGroups()) return { text: '', fromBubble: false };
    const lastGroup = groups.nth(count - 1);
    const bubble = lastGroup.locator(this.platform.answerSelector);
    if (await bubble.count() > 0) {
      return { text: (await bubble.last().innerText()).trim(), fromBubble: true };
    }
    return { text: (await lastGroup.innerText()).trim(), fromBubble: false };
  }

  // 正文（规范文本）：点「本轮回答组」下方操作区的「复制」按钮，从系统剪贴板取平台规范化的正文
  // （带 Markdown 格式/代码块/表格，比 DOM innerText 准，也不夹带 UI 文字）。取不到返回 ''（调用方沿用 DOM 文本）。
  // 复制经系统剪贴板（全机共享），故走 _shareLock 串行化，避免并发多任务互相覆盖剪贴板（与分享链接同理）。
  async extractAnswerViaCopy() {
    const btnSel = this.platform.answerCopyBtnSelector;
    if (!btnSel) return '';
    const ctx = this._ctx();
    const groupSel = this.platform.answerGroupSelector || '.chat-group.assistant';
    const run = async () => {
      try {
        const groups = ctx.locator(groupSel);
        const n = await groups.count().catch(() => 0);
        // 只在「基线之后新增的本轮回答组」里点复制，避免多轮抓到上一轮旧答案（与 extractLastAnswer 同口径）。
        if (n === 0 || n <= this._baseGroups()) return '';
        const lastGroup = groups.nth(n - 1);
        const btn = lastGroup.locator(btnSel).first();
        if (await btn.count().catch(() => 0) === 0) return '';

        // 复制按钮多为 hover 才显形：先 hover 该回答组再点。写哨兵到剪贴板，点后轮询剪贴板变化。
        for (let round = 0; round < 3; round++) {
          try { await lastGroup.hover({ timeout: 2000 }); } catch {}
          await this._clipSentinel();
          await btn.click({ timeout: 4000, force: true }).catch(() => {});
          const deadline = Date.now() + 4000;
          while (Date.now() < deadline) {
            await this.page.waitForTimeout(400);
            let clip = '';
            try { clip = await this.page.evaluate(() => navigator.clipboard.readText()); } catch {}
            if (clip && clip !== '__WAIT_SHARE__') return String(clip).trim(); // 正文可含链接/多行，整体取用
          }
        }
        return '';
      } catch { return ''; }
    };
    const p = _shareLock.then(run, run);
    _shareLock = p.catch(() => {});
    return p;
  }

  // 附加：本次回答 tokens（footer 文本“本次回答消耗：8.5K tokens”），仅记录到 JSON
  async extractCost() {
    const sel = this.platform.costSelector;
    if (!sel) return { cost: '', raw: '' };
    const ctx = this._ctx();
    try {
      const el = ctx.locator(sel).last();
      if (await el.count() === 0) return { cost: '', raw: '' };
      const raw = (await el.innerText()).trim();
      let cost = '';
      if (this.execution.costRegex) {
        const m = raw.match(new RegExp(this.execution.costRegex));
        if (m && m[1]) cost = m[1].trim();
      }
      return { cost, raw };
    } catch {
      return { cost: '', raw: '' };
    }
  }

  // E 耗时（统一入口，对外接口不变，Web/桌面两端共用）：优先读回答上方「思考折叠条」的状态文本
  // （如“已完成 2分43秒”）——任务一完成即渲染成 DOM，最稳、无需 hover、也无需刷新页面；
  // 拿不到再退回原 tooltip 方式（hover 小问号→轮询 ui-tooltip 的 content）。返回 { value, raw }。
  async extractReportedDuration() {
    // 统一把抓到的人类可读时长（“2分43秒”/“耗时10秒”）换算成「秒」再回填；换算不出则原样保留、不丢数据。
    const toSec = (r) => {
      const s = this._durationToSeconds(r.value);
      return s != null ? { value: String(s), raw: r.raw } : r;
    };
    const fromBar = await this._extractDurationFromStatusBar();
    if (fromBar.value) return toSec(fromBar);
    const fromTip = await this._extractDurationFromTooltip();
    if (fromTip.value) return toSec(fromTip);
    // 两路都没取到耗时值：优先返回状态条原文（多为仍“思考中”/本条无折叠条），便于排查它当时是什么。
    return fromBar.raw ? fromBar : fromTip;
  }

  // 把「X小时Y分Z秒」中文 / 「5m 2s」「1h5m2s」英文 / hh:mm:ss / 纯秒数 等时长统一换算成总秒数；
  // 解析不出返回 null。例：“2分43秒”→163、“5m 2s”→302、tooltip“10秒”→10，保证 E 列口径一致（纯秒数值）。
  _durationToSeconds(text) {
    const s = ('' + (text || '')).trim();
    if (!s) return null;
    // ① hh:mm:ss / mm:ss 冒号格式（兜底）
    if (/^\d{1,2}(?::\d{1,2}){1,2}$/.test(s)) {
      return s.split(':').reduce((acc, n) => acc * 60 + parseInt(n, 10), 0);
    }
    // ② 时/分/秒任意组合（各段可缺省）：中文 小时/时·分·秒，英文 h·m·s（如“5m 2s”“1h5m2s”）。
    //    英文单位用「后不接字母」lookahead 收尾——避免把 500ms(毫秒) 的 m 误当分钟、s 误当秒。
    let total = 0, matched = false;
    const h = s.match(/(\d+(?:\.\d+)?)\s*(?:小时|小時|時|时|h(?![a-z]))/i);
    if (h) { total += parseFloat(h[1]) * 3600; matched = true; }
    const m = s.match(/(\d+(?:\.\d+)?)\s*(?:分钟|分|m(?![a-z]))/i);
    if (m) { total += parseFloat(m[1]) * 60; matched = true; }
    const c = s.match(/(\d+(?:\.\d+)?)\s*(?:秒|s(?![a-z]))/i);
    if (c) { total += parseFloat(c[1]); matched = true; }
    if (matched) return Math.round(total);
    // ③ 纯数字：视为已是秒
    if (/^\d+(?:\.\d+)?$/.test(s)) return Math.round(parseFloat(s));
    return null;
  }

  // E-新入口：回答上方「思考折叠条」label（.chat-thinking-toggle__label，文本如“已完成 2分43秒”）。
  // 只在「本轮回答组」（最后一组 assistant）内找，避免多轮时抓到上一轮的旧耗时；一组内有多个折叠时
  // 取“已完成”态那个。用一次 evaluate 直接读 textContent（lit 渲染的 <!--?lit$…--> 注释节点会被自动忽略）。
  async _extractDurationFromStatusBar() {
    const sel = this.platform.statusDurationSelector;
    if (!sel) return { value: '', raw: '' };
    const groupSel = this.platform.answerGroupSelector || '.chat-group.assistant';
    const doneMarker = this.execution.statusDoneMarker || '已完成';
    const deadline = Date.now() + (this.execution.statusDurationTimeout || 8000);
    let raw = '';
    try {
      // 状态条答完即在，但文本可能有一两秒从“思考中”过渡到“已完成 X”；短轮询等“已完成”出现。
      while (Date.now() < deadline) {
        raw = await this._liveFrame().evaluate(({ groupSel, sel, doneMarker }) => {
          const groups = document.querySelectorAll(groupSel);
          if (!groups.length) return '';
          const g = groups[groups.length - 1]; // 本轮回答组=最新一组（排在末尾）
          const labels = [...g.querySelectorAll(sel)];
          if (!labels.length) return '';
          const done = labels.find(el => (el.textContent || '').includes(doneMarker));
          return ((done || labels[labels.length - 1]).textContent || '').trim();
        }, { groupSel, sel, doneMarker });
        if (raw && raw.includes(doneMarker)) break;
        await this.page.waitForTimeout(800);
      }
    } catch { return { value: '', raw: '' }; }
    if (!raw || !raw.includes(doneMarker)) return { value: '', raw }; // 没到“已完成”态：交给 tooltip 兜底
    let value = raw;
    if (this.execution.statusDurationRegex) {
      const m = raw.match(new RegExp(this.execution.statusDurationRegex));
      if (m && m[1]) value = m[1].trim();
    }
    return { value, raw };
  }

  // E-兜底：原 tooltip 方式。耗时是答完后几秒才追加进 ui-tooltip 的 content，故 hover 触发后轮询到出现“耗时”。
  async _extractDurationFromTooltip() {
    const sel = this.platform.durationAttrSelector;
    const attr = this.platform.durationAttrName || 'content';
    if (!sel) return { value: '', raw: '' };
    const ctx = this._ctx();
    try {
      const el = ctx.locator(sel).last();
      if (await el.count() === 0) return { value: '', raw: '' };
      if (this.platform.durationHoverSelector) {
        try { await ctx.locator(this.platform.durationHoverSelector).last().hover({ timeout: 2000 }); } catch {}
      }
      let raw = '';
      const deadline = Date.now() + 15000;
      while (Date.now() < deadline) {
        raw = ((await el.getAttribute(attr).catch(() => '')) || '').trim();
        if (/耗时/.test(raw)) break;
        await this.page.waitForTimeout(1000);
      }
      if (!/耗时/.test(raw)) return { value: '', raw }; // 没等到就留空，不回退墙钟
      let value = raw;
      if (this.execution.durationRegex) {
        const m = raw.match(new RegExp(this.execution.durationRegex));
        if (m && m[1]) value = m[1].trim();
      }
      return { value, raw };
    } catch {
      return { value: '', raw: '' };
    }
  }

  // ---- 剪贴板小工具（分享链接经系统剪贴板；iframe 内读被策略拦截，故用主 frame 读写）----
  async _clipSentinel() {
    await this.page.evaluate(() => navigator.clipboard.writeText('__WAIT_SHARE__')).catch(() => {});
  }
  async _pollClipboardUrl(timeoutMs) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      await this.page.waitForTimeout(600);
      let clip = '';
      try { clip = await this.page.evaluate(() => navigator.clipboard.readText()); } catch {}
      if (clip && clip !== '__WAIT_SHARE__') {
        const m = String(clip).match(/https?:\/\/[^\s]+/);
        if (m) return m[0];
      }
    }
    return '';
  }

  // C 对话分享链接：点“分享”→“全选”→“生成链接”，链接写入剪贴板，主 frame 读取。
  async extractConversationShareLink() {
    const btnSel = this.platform.shareBtnSelector;
    const genSel = this.platform.shareGenerateSelector;
    if (!btnSel || !genSel) { this._warnShare('未配置分享按钮或生成按钮选择器'); return ''; }
    const ctx = this._ctx();
    const run = async () => {
      let lastReason = '未知';
      try {
        // 先清理可能开着的产物预览/弹窗，避免挡住顶栏分享按钮
        await this.page.keyboard.press('Escape').catch(() => {});
        await this.page.waitForTimeout(300);

        const boxSel = this.platform.shareCheckboxSelector || '.chat-share-panel__checkbox';
        const panel = ctx.locator(this.platform.sharePanelSelector || '.chat-share-panel').last();
        const allChecked = async () => (await panel.locator(boxSel).evaluateAll(shareSelectionState)).allChecked;

        // 打开面板→确保全选→生成链接→读剪贴板；面板偶发打不开/不复制，失败就重开重试
        for (let round = 0; round < 3; round++) {
          const btn = ctx.locator(btnSel).first();
          try {
            await btn.waitFor({ state: 'visible', timeout: 5000 });
            await btn.click({ timeout: 5000 });
          } catch {
            lastReason = `分享按钮未就绪或点击失败(${btnSel})`;
            await this.page.keyboard.press('Escape').catch(() => {});
            continue;
          }

          const gen = ctx.locator(genSel).first();
          try { await gen.waitFor({ state: 'visible', timeout: 5000 }); }
          catch { lastReason = `分享面板未打开(${genSel} 不可见)`; await this.page.keyboard.press('Escape').catch(() => {}); await this.page.waitForTimeout(500); continue; }

          // 勾选全部内容再生成链接（用户明确流程）：主动点「全选」，点到全部勾选为止——
          // 多轮对话一次全选常只到部分选中，需再点一次（ensureAllSelected 自适应单轮 1 次/多轮 2 次）。
          const selectAllSel = this.platform.shareSelectAllSelector;
          if (selectAllSel) {
            await ensureAllSelected({
              isAllChecked: allChecked,
              clickSelectAll: () => ctx.locator(selectAllSel).first().click({ timeout: 3000 }).catch(() => {}),
              sleep: (ms) => this.page.waitForTimeout(ms),
            });
          }
          // 只补勾列表项，不能把部分选中的「全部」当成普通项反复切换。
          if (!(await allChecked())) {
            const boxes = panel.locator('.chat-share-panel__item').locator(boxSel);
            const nb = await boxes.count().catch(() => 0);
            for (let i = 0; i < nb; i++) {
              const box = boxes.nth(i);
              let checked = true;
              try { checked = (await box.evaluateAll(shareSelectionState)).checked[0]; } catch {}
              if (!checked) { await box.click({ timeout: 2000 }).catch(() => {}); await this.page.waitForTimeout(150); }
            }
          }

          if (!(await allChecked())) {
            lastReason = '未能确认全部对话已勾选，未生成不完整分享';
            await this.page.keyboard.press('Escape').catch(() => {});
            continue;
          }
          const clipboardReady = await this.page.evaluate(() => navigator.clipboard.writeText('__WAIT_SHARE__').then(() => true)).catch(() => false);
          try { await gen.click({ timeout: 5000 }); }
          catch { lastReason = '生成链接按钮点击失败'; await this.page.keyboard.press('Escape').catch(() => {}); continue; }

          // DOM 和本轮已清空的剪贴板交替读取，避免先空等 DOM 12 秒而错过复制结果。
          const panelSel = this.platform.sharePanelSelector || '.chat-share-panel';
          const directDeadline = Date.now() + 22000;
          let link = '';
          while (Date.now() < directDeadline) {
            link = await this._readShareUrlFromPanel(panelSel);
            if (!link && clipboardReady) {
              const clip = await this.page.evaluate(() => navigator.clipboard.readText()).catch(() => '');
              link = pickShareUrl({ text: clip });
            }
            if (link) break;
            await this.page.waitForTimeout(600);
          }
          if (link) { await this.page.keyboard.press('Escape').catch(() => {}); return link; }

          lastReason = clipboardReady ? '面板与剪贴板均未取到分享 URL' : '面板未取到分享 URL，剪贴板写入权限不可用，已拒绝读取可能残留的旧链接';
          await this.page.keyboard.press('Escape').catch(() => {});
          await this.page.waitForTimeout(500);
        }
        // 失败:dump 面板 DOM 供定位真实的链接元素(下次可精确直读/补选择器)
        let dump = '';
        try {
          dump = await this._liveFrame().locator(this.platform.sharePanelSelector || '.chat-share-panel').first()
            .evaluate((el) => (el.outerHTML || '').slice(0, 1200)).catch(() => '');
        } catch (_) {}
        this._warnShare(`${lastReason}(重试 3 轮仍空)。分享面板 DOM 片段(供补链接选择器):\n${dump}`);
        return '';
      } catch (e) {
        this._warnShare(`抓取异常: ${(e.message || '').split('\n')[0]}`);
        await this.page.keyboard.press('Escape').catch(() => {});
        return '';
      }
    };
    const p = _shareLock.then(run, run);
    _shareLock = p.catch(() => {});
    return p;
  }

  // 会话分享链接抓取失败时打一条 warn(带任务标识)。原实现双重静默吞错,真机无从定位「有些没链接」。
  _warnShare(msg) {
    if (this.logger) this.logger.warn(`       ↳ [${this.label}] 会话分享链接未抓到:${msg}`);
  }

  // 直读分享面板 DOM 里已生成的链接(不碰剪贴板):扫描面板内 input/textarea value、a[href]、可见文本,
  // 交 pickShareUrl 按优先级挑首个 http URL。彻底避开剪贴板失焦/权限/并发污染(真机 run-300 的坑)。
  async _readShareUrlFromPanel(panelSel) {
    try {
      const cands = await this._liveFrame().evaluate((sel) => {
        const root = document.querySelector(sel);
        if (!root) return {};
        return {
          inputs: [...root.querySelectorAll('input, textarea')].map(e => e.value || ''),
          hrefs: [...root.querySelectorAll('a[href]')].map(a => a.getAttribute('href') || ''),
          text: root.innerText || '',
        };
      }, panelSel);
      return pickShareUrl(cands);
    } catch {
      return '';
    }
  }

  // D 产物分享链接：打开预览（产物卡片 或 顶栏「预览」按钮）→点「分享」→在分享弹窗「分享文件」抓永久链接。
  // 新版弹窗（section.share-link__modal）：链接异步生成在只读输入框 input.share-link__url，顶部
  // 「通过链接可访问内容」开关默认开启；优先直读 input 的 value（不碰剪贴板、不受并发污染），直读不到
  // 再点「复制链接」按钮读剪贴板兜底。旧版弹窗（创建链接+有效期）在新弹窗未出现时作为回退兜底。
  // 返回 { link, hasCard }：hasCard 以「预览分享入口是否出现」为准，区分「本来无产物」与「有产物却没抓到」。
  async extractArtifactShareLink() {
    const cardSel = this.platform.artifactCardSelector;
    const shareSel = this.platform.artifactShareActionSelector;
    const previewBtnSel = this.platform.artifactPreviewBtnSelector; // 顶栏「预览」按钮（备选打开途径）
    const modalSel = this.platform.artifactShareModalSelector || '.share-link__modal';    // 分享弹窗容器
    const urlSel = this.platform.artifactShareUrlSelector || 'input.share-link__url';     // 只读链接输入框
    const copySel = this.platform.artifactCopyLinkSelector || '.share-link__action--primary'; // 「复制链接」按钮
    const switchSel = this.platform.artifactAccessSwitchSelector || '.share-link__switch';     // 访问开关
    const onHint = this.platform.artifactAccessOnHint || '#icon-share-link-switch-on-track';   // 开关 on 态信号(svg use href)
    const createSel = this.platform.artifactCreateLinkSelector;     // 旧版「创建链接」（回退兜底）
    if (!cardSel || !shareSel) return { link: '', hasCard: false };
    const ctx = this._ctx();
    const run = async () => {
      let hasCard = false;
      try {
        // 确保预览已打开（分享入口出现）。打开途径优先产物卡片，其次顶栏「预览」按钮。
        let share = ctx.locator(shareSel).first();
        if ((await share.count()) > 0) {
          hasCard = true; // 预览已开着
        } else {
          const card = ctx.locator(cardSel).first();
          const previewBtn = previewBtnSel ? ctx.locator(previewBtnSel).first() : null;
          const cardN = await card.count().catch(() => 0);
          const btnN = previewBtn ? await previewBtn.count().catch(() => 0) : 0;
          if (cardN === 0 && btnN === 0) return { link: '', hasCard: false }; // 无任何产物入口 = 无产物
          // 有卡片/预览按钮：轮询点击直到分享入口出现（预览完成后会自动收起，故必要时重点）
          const openDeadline = Date.now() + 12000;
          while (Date.now() < openDeadline && (await share.count()) === 0) {
            if (cardN > 0) await card.click({ timeout: 4000, force: true }).catch(() => {});
            else if (previewBtn) await previewBtn.click({ timeout: 4000, force: true }).catch(() => {});
            await this.page.waitForTimeout(1500);
            share = ctx.locator(shareSel).first();
          }
          hasCard = (await share.count()) > 0; // 以分享入口是否出现为准：出现=确有产物
        }
        if (await share.count() === 0) return { link: '', hasCard };

        // ② 打开分享弹窗 → 抓链接。弹窗没开才点「分享」（弹窗已开时再点会把它关掉）。
        for (let round = 0; round < 3; round++) {
          const modal = ctx.locator(modalSel).first();
          const modalOpen = (await modal.count().catch(() => 0)) > 0 && (await modal.isVisible().catch(() => false));
          if (!modalOpen) await share.click({ timeout: 5000, force: true }).catch(() => {});
          try { await modal.waitFor({ state: 'visible', timeout: 6000 }); }
          catch {
            // 新弹窗没出现：可能平台回退到旧 UI，退回旧「创建链接+永久有效」流程试一次
            const legacy = await this._grabArtifactLinkLegacy(ctx, createSel);
            if (legacy) { await this.page.keyboard.press('Escape').catch(() => {}); return { link: legacy, hasCard: true }; }
            await this.page.waitForTimeout(500); continue;
          }

          // 抓链接前先确认「通过链接可访问内容」开关处于 on 态（track 的 svg use href 含 on-track）——
          // 该平台开关/选中态的可靠信号在 svg use 上，class/aria 不稳（见 nami-share-dialog-selection-signal）；
          // 未开则点开、轮询等 on 态。开关开启后链接才生成，故直读与点复制前都要 ensureOn。
          const ensureOn = () => this._ensureShareAccessOn(modal, switchSel, onHint);
          await ensureOn();

          // 抓链接：优先直读 input.share-link__url 的 value，直读不到再点「复制链接」（点前再确认 on 态）读剪贴板。
          const link = await this._grabModalShareUrl(modal, urlSel, copySel, ensureOn);
          if (link) { await this.page.keyboard.press('Escape').catch(() => {}); return { link, hasCard: true }; }

          await this.page.keyboard.press('Escape').catch(() => {});
          await this.page.waitForTimeout(800);
        }
        await this.page.keyboard.press('Escape').catch(() => {});
        return { link: '', hasCard };
      } catch {
        await this.page.keyboard.press('Escape').catch(() => {});
        return { link: '', hasCard };
      }
    };
    const p = _shareLock.then(run, run);
    _shareLock = p.catch(() => {});
    return p;
  }

  // 新分享弹窗抓链接：链接异步生成在 input.share-link__url（生成中 aria-busy=true / value 空）。
  // 优先轮询直读 input 的 value（不碰剪贴板、不受并发污染，最稳）；直读不到再点「复制链接」按钮，
  // 点后继续「直读 input + 读剪贴板」双路取链接。全程不 Esc（关弹窗会中断生成）。
  // ensureOn（可选）：点「复制链接」前调用，确认访问开关处于 on 态（否则链接不可访问/不生成）。
  async _grabModalShareUrl(modal, urlSel, copySel, ensureOn) {
    const readInput = async () => {
      if (!urlSel) return '';
      try {
        const inp = modal.locator(urlSel).first();
        if ((await inp.count().catch(() => 0)) === 0) return '';
        if ((await inp.getAttribute('aria-busy').catch(() => '')) === 'true') return ''; // 生成中，还没出链接
        const val = ((await inp.inputValue().catch(() => '')) || '').trim();
        const m = val.match(/https?:\/\/\S+/);
        return m ? m[0] : '';
      } catch { return ''; }
    };
    // 1) 先直读若干秒（链接打开弹窗后多为自动异步生成）
    const directDeadline = Date.now() + 15000;
    while (Date.now() < directDeadline) {
      const v = await readInput();
      if (v) return v;
      await this.page.waitForTimeout(800);
    }
    // 2) 直读拿不到 → 点「复制链接」触发/复制，再「直读 input + 读剪贴板」双路长轮询
    if (copySel) {
      const copyBtn = modal.locator(copySel).first();
      if ((await copyBtn.count().catch(() => 0)) > 0) {
        // 点「复制链接」前再确认开关处于 on 态（svg use href 含 on-track），未开则先开——按需求严格前置。
        if (ensureOn) await ensureOn();
        await this._clipSentinel();
        await copyBtn.click({ timeout: 5000, force: true }).catch(() => {});
        const deadline = Date.now() + 20000;
        while (Date.now() < deadline) {
          const v = await readInput();
          if (v) return v;
          let clip = '';
          try { clip = await this.page.evaluate(() => navigator.clipboard.readText()); } catch {}
          if (clip && clip !== '__WAIT_SHARE__') { const m = String(clip).match(/https?:\/\/\S+/); if (m) return m[0]; }
          await this.page.waitForTimeout(700);
        }
      }
    }
    return '';
  }

  // 确认/开启「通过链接可访问内容」开关，判据是 track 的 svg <use> href 是否含 on 态标识（onHint，
  // 默认 #icon-share-link-switch-on-track）——该平台开关状态的可靠信号在 svg use 上，class/aria 不稳
  // （见 nami-share-dialog-selection-signal）。已是 on 态直接返回；未开则点开并轮询等 on 态（最多点 3 次）。
  async _ensureShareAccessOn(modal, switchSel, onHint) {
    if (!switchSel) return true;                              // 未配开关选择器 → 视为无需处理
    const sw = modal.locator(switchSel).first();
    if ((await sw.count().catch(() => 0)) === 0) return true; // 弹窗无此开关 → 跳过
    const hint = onHint || '#icon-share-link-switch-on-track';
    // 读开关内所有 svg use 的 href（含 xlink:href 兼容），任一含 onHint = 已开启（on 态）。
    const isOn = async () => {
      try {
        return await sw.evaluate((el, h) => {
          for (const u of el.querySelectorAll('use')) {
            const href = u.getAttribute('href') || u.getAttribute('xlink:href') || '';
            if (href.includes(h)) return true;
          }
          return false;
        }, hint);
      } catch { return false; }
    };
    if (await isOn()) return true;
    // 未开：点开，轮询等 on 态出现（点击切换有动画/异步）
    for (let i = 0; i < 3; i++) {
      await sw.click({ timeout: 3000 }).catch(() => {});
      const deadline = Date.now() + 3000;
      while (Date.now() < deadline) {
        await this.page.waitForTimeout(400);
        if (await isOn()) {
          if (this.logger) this.logger.info(`       ↳ [${this.label}] 分享访问开关已确认为 on 态`);
          return true;
        }
      }
    }
    if (this.logger) this.logger.warn(`       ↳ [${this.label}] 分享访问开关未能确认为 on 态（链接可能不可访问）`);
    return false;
  }

  // 旧版分享弹窗兜底：点「创建链接」（先切「永久有效」）→ 轮询剪贴板。仅当新弹窗未出现时调用一次。
  async _grabArtifactLinkLegacy(ctx, createSel) {
    if (!createSel) return '';
    const create = ctx.locator(createSel).first();
    if ((await create.count().catch(() => 0)) === 0) return '';
    const permanentSel = this.platform.artifactPermanentSelector;
    const permanentText = this.platform.artifactPermanentText || '永久有效';
    try {
      // 切「永久有效」（旧弹窗默认「7天内有效」，不切拿到的是 7 天限时链接）
      if (permanentSel) {
        const title = ctx.locator(permanentSel).filter({ hasText: permanentText }).first();
        if ((await title.count().catch(() => 0)) > 0) {
          let clickTarget = title.locator('xpath=ancestor-or-self::*[contains(@class,"option") or @role="radio"][1]').first();
          if ((await clickTarget.count().catch(() => 0)) === 0) clickTarget = title;
          await clickTarget.click({ timeout: 3000, force: true }).catch(() => {});
          await this.page.waitForTimeout(400);
        }
      }
      await create.scrollIntoViewIfNeeded({ timeout: 2000 }).catch(() => {});
      await this._clipSentinel();
      await create.click({ timeout: 5000, force: true }).catch(() => {});
      // 确认创建已启动（is-loading / 弹窗关闭 / 剪贴板已出链接），再长轮询（期间不要 Esc）
      let started = false, early = '';
      for (let k = 0; k < 4 && !started; k++) {
        await this.page.waitForTimeout(1000);
        try {
          const cls = (await create.getAttribute('class').catch(() => '')) || '';
          if (/is-loading/.test(cls) || (await create.count()) === 0) started = true;
        } catch { started = true; }
        let clip = '';
        try { clip = await this.page.evaluate(() => navigator.clipboard.readText()); } catch {}
        if (clip && clip !== '__WAIT_SHARE__') { const m = String(clip).match(/https?:\/\/\S+/); if (m) { early = m[0]; break; } }
      }
      if (early) return early;
      if (!started) return '';
      return await this._pollClipboardUrl(90000);
    } catch { return ''; }
  }

  // 同一回答的首次读取、刷新和补抓共用等待预算，不能每次重新等 30 秒。
  async extractBeanCost({ reload = true } = {}) {
    const timeout = Math.max(0, this.execution.beanCostTimeoutMs ?? 30000);
    const attempt = this._beanCostAttempt ||= { deadline: null, reloaded: false, expectedTurn: '', warned: false };
    attempt.deadline ??= Date.now() + timeout;
    const remaining = () => Math.max(0, attempt.deadline - Date.now());
    // 真多轮/自动续作保留现有视图和各轮计费边界，不刷新重排回答组。
    const canReload = reload && !attempt.reloaded && (remaining() > 0 || timeout === 0 && !attempt.warned) && !this.multiTurn
      && !this._workContinuation?.costGroupIndexes?.length && this.execution.beanCostReloadOnce !== false;
    const first = await this._pollBeanCost(attempt.expectedTurn, {
      timeoutMs: canReload ? Math.min(5000, Math.floor(remaining() / 2)) : remaining(),
    });
    if (first.value) return first;
    let result = first;
    if (canReload) {
      const turn = await this._beanCostTurnKey().catch(() => '');
      if (turn) {
        attempt.reloaded = true;
        attempt.expectedTurn = turn;
        try {
          if (this.logger) this.logger.info(`       ↳ [${this.label}] 当前回答暂未取到算力豆（${first.reason}），刷新核对后重读；共用 ${timeout}ms 等待预算`);
          const frame = this._liveFrame();
          const options = { waitUntil: 'domcontentloaded', timeout: Math.max(1, Math.min(remaining(), this.execution.timeout || 60000)) };
          if (frame === this.page.mainFrame()) await this.page.reload(options);
          else await frame.goto(frame.url(), options);
          this.frame = await this._waitForFrame(Math.max(1, remaining()));
          result = await this._pollBeanCost(turn, { timeoutMs: remaining() });
        } catch (e) {
          result = { ...first, reason: `刷新未恢复：${e.message.split('\n')[0]}` };
        }
      } else if (remaining() > 0) {
        result = await this._pollBeanCost('', { timeoutMs: remaining() });
      }
    }
    if (!result.value && !attempt.warned) {
      attempt.warned = true;
      if (this.logger) this.logger.warn(`       ↳ [${this.label}] 算力豆未取到：${result.reason}；保留空值，后续补抓不重新累计等待`);
    }
    return { value: result.value, raw: result.raw };
  }

  // Locator 与页面操作使用相同的 frame，并能穿透 open shadow DOM。
  // 仅以会话和用户提问识别轮次；刷新可能合并工具回答组，不能将回答容器数量当作身份。
  async _beanCostTurnKey() {
    const ctx = this._ctx();
    const groups = ctx.locator(this.platform.answerGroupSelector || '.chat-group.assistant');
    const users = await ctx.locator(this.platform.userGroupSelector || '.chat-group.user').allTextContents();
    if (await groups.count() <= this._baseGroups() || !users.length || !users.at(-1).trim()) return '';
    const url = new URL(this._liveFrame().url());
    const session = url.searchParams.get('sid');
    return JSON.stringify({ url: session ? `${url.origin}${url.pathname}?sid=${session}` : url.href,
      users: users.map(text => text.replace(/[\s\u200b\ufeff]+/g, ' ').trim()) });
  }

  async _pollBeanCost(expectedTurn = '', { timeoutMs = this.execution.beanCostTimeoutMs ?? 30000 } = {}) {
    const groupSel = this.platform.answerGroupSelector || '.chat-group.assistant';
    const sel = this.platform.beanCostSelector || '.chat-token-cost';
    const retryGap = Math.max(1, this.execution.beanCostRetryGapMs ?? 1000);
    const deadline = Date.now() + Math.max(0, timeoutMs);
    const baseGroups = this._baseGroups();
    let raw = '', reason = '未找到本轮回答';
    do {
      try {
        if (expectedTurn && await this._beanCostTurnKey() !== expectedTurn) {
          raw = ''; reason = '刷新后目标会话或用户轮次尚未恢复';
        } else {
          const groups = this._ctx().locator(groupSel);
          const n = await groups.count();
          const indexes = [...(this._workContinuation?.costGroupIndexes || []), n - 1];
          const rows = [];
          if (n > baseGroups && new Set(indexes).size === indexes.length) {
            for (const index of indexes) {
              let text = '';
              if (index >= baseGroups && index < n) {
                const footers = groups.nth(index).locator(sel);
                for (let i = await footers.count() - 1; i >= 0; i--) {
                  if (await footers.nth(i).isVisible()) {
                    text = (await footers.nth(i).innerText({ timeout: 500 })).trim(); break;
                  }
                }
              }
              rows.push(text);
            }
          }
          raw = rows.join('\n');
          // 不读账号总额、历史轮次或 tokens。跨节点空白/零宽字符不影响算力豆识别。
          const values = rows.map(row => row.replace(/[\u200b-\u200d\ufeff]/g, '').replace(/\s+/g, ' ')
            .match(/(?:^|[^\d.,+\-])(\d+(?:,\d{3})*(?:\.\d+)?)\s*算力豆/)?.[1].replace(/,/g, ''));
          if (values.length && values.every(v => v !== undefined)) {
            if (values.length === 1) return { value: values[0], raw };
            const scale = Math.max(...values.map(v => (v.split('.')[1] || '').length));
            const total = values.reduce((sum, v) => {
              const [whole, fraction = ''] = v.split('.');
              return sum + BigInt(whole + fraction.padEnd(scale, '0'));
            }, 0n).toString().padStart(scale + 1, '0');
            const value = scale ? `${total.slice(0, -scale)}.${total.slice(-scale)}`.replace(/\.?0+$/, '') : total;
            if (this.logger) this.logger.info(`       ↳ [${this.label}] 本条测评 ${values.length} 轮算力豆合计：${values.join(' + ')} = ${value}`);
            return { value, raw };
          }
          reason = !rows.length ? `未找到本轮回答（回答组 ${n}，发送前 ${baseGroups}）`
            : rows.some(row => !row) ? '本轮回答中未找到可见消费栏'
            : `消费栏尚无有效豆数：${raw.slice(0, 160)}`;
        }
      } catch (error) { reason = `页面读取失败：${error.message.split('\n')[0]}`; }
      const remaining = deadline - Date.now();
      if (remaining <= 0) break;
      await this.page.waitForTimeout(Math.min(retryGap, remaining));
    } while (true);
    return { value: '', raw, reason };
  }

  // 多轮对话：在「同一对话」里按顺序连发 turns（已按 turnIndex 排好的同会话用例数组）。
  // 首轮走正常 init（新建对话）；后续轮因 this.page 已存在，sendMessage 里的 init 自动跳过，
  // 于是不新建对话、直接在当前对话追加提问，形成多轮上下文。每轮各自抓字段、返回一条 result。
  // 逐轮回调 onTurnDone(result, testCase) 便于「每轮完成即回填对应行」。整段多轮跑完由调用方 close。
  async runConversation(turns, onTurnDone) {
    // 多轮标记：turns>1 即多轮会话。会话期内禁用通用 _reloadAndRefill，避免整页重载打断后续发送。
    // 算力豆在多轮内同样只原地等待/读取，保留上下文和各轮计费边界。
    this.multiTurn = turns.length > 1;
    const results = [];
    for (const testCase of turns) {
      const isFollowUp = (testCase.turnIndex || 0) > 0;
      const isLastTurn = (testCase.turnIndex || 0) === turns.length - 1; // 末轮才抓分享链接/产物
      let result;
      try {
        result = await this.runWithRetry(testCase, { isFollowUp, isLastTurn });
      } catch (e) {
        // 单轮异常不得中断整个会话：记为失败结果，继续后续轮（上下文可能已断，但仍如实记录）
        const msg = (e && e.message) ? e.message.split('\n')[0] : String(e);
        result = {
          caseId: testCase.caseId, row: testCase.row, account: testCase.account,
          question: testCase.question, success: false, incomplete: true,
          completeReason: 'exception', answer: `[执行异常] ${msg}`,
          shareLink: '', artifactShareLink: '', reportedDuration: '', beanCost: '',
          cost: '', durationMs: 0, missingFields: [], reloadRecoveredFields: []
        };
      }
      result.conversationId = testCase.conversationId;
      result.turnIndex = testCase.turnIndex;
      results.push(result);
      if (onTurnDone) { try { await onTurnDone(result, testCase); } catch (_) {} }
    }
    return results;
  }

  async runWithRetry(testCase, opts = {}) {
    const isFollowUp = !!opts.isFollowUp; // 多轮对话的后续轮：不新建对话、重试也不 reload，保住上下文
    const isLastTurn = opts.isLastTurn !== false; // 末轮抓全字段；中间轮跳过开面板抓取
    const retryTimes = this.execution.retryTimes || 0;
    const retryDelay = this.execution.retryDelay || 3000;
    // 补填后仍为空、且属于这些“关键字段”时，才整条重跑（新对话可稳定重生成分享链接）。
    // 耗时/算力豆多为抓取时序问题，重跑数分钟的 Agent 任务收益低，默认不因它们重跑。
    const rerunFields = this.execution.rerunOnMissingFields || ['conversationShareLink', 'artifactShareLink'];
    let lastResult = null;

    for (let attempt = 0; attempt <= retryTimes; attempt++) {
      // 首次执行的 init（打开页面+新对话）已并入 sendMessage 的发送段，在账号内串行化，
      // 保证“上一条发出去后再发下一条”。故此处不再单独 init。

      const result = await this.sendMessage(testCase.question, testCase.attachmentPaths || [], { isLastTurn, clarificationAnswers: testCase.clarificationAnswers });
      result.caseId = testCase.caseId;
      result.row = testCase.row;
      result.account = testCase.account;
      result.attempt = attempt + 1;
      lastResult = result;

      // 反问提交失败/仍在途时保留原对话，不能由通用重试刷新页面并另起任务。
      if (this._askForm?.pending || result.errorMessage?.startsWith('[NAMI_ASK_FORM]')) return result;

      // 完整 = 成功产出正文 且 无“关键字段”缺失。缺失但非关键（如耗时/算力豆）不强制重跑。
      const missingCritical = (result.missingFields || []).filter(f => rerunFields.includes(f));
      if (result.success && missingCritical.length === 0) return result;

      // follow-up 轮（多轮后续轮）不再整条重跑：重跑需 reload 当前对话页面，而平台 reload 后
      // 不一定保持在当前对话——重发 query 可能落到新对话/重复提问，丢掉多轮上下文（实测 CASE-3/4
      // follow-up 轮因分享链接空触发重跑，reload 后产生多余对话）。多轮场景下「对话状态连续」远比
      // 「补一个分享链接」重要，缺字段交给 _refillEmptyFields 就地补，补不上就留空。
      if (isFollowUp) return result;

      // 超时/中间态未完成：重跑一条超长任务大概率再次超时（空耗数小时），默认不重跑，直接如实返回，
      // 让用户针对性处理（专家反问已能自动应答，走到这里的多为平台侧异常/真超长任务）。
      if (result.incomplete && !this.execution.rerunOnIncomplete) {
        if (this.logger) this.logger.warn(`       ↳ ${testCase.caseId} 未完成(${result.completeReason})，按配置不整条重跑（rerunOnIncomplete=false）`);
        return result;
      }

      if (attempt < retryTimes) {
        if (this.logger && result.success && missingCritical.length > 0) {
          this.logger.warn(`       ↳ ${testCase.caseId} 关键字段仍空(${missingCritical.join(', ')})，整条重跑第 ${attempt + 2} 次`);
        }
        if (this.execution.takeScreenshotOnError && this.page) {
          try {
            const dir = path.resolve('./output/screenshots');
            fs.mkdirSync(dir, { recursive: true });
            await this.page.screenshot({ path: path.join(dir, `${testCase.caseId}_attempt${attempt + 1}.png`) });
          } catch (_) {}
        }
        await new Promise(r => setTimeout(r, retryDelay));
        try {
          await this.page.reload({ waitUntil: 'domcontentloaded' });
          this.frame = await this._waitForFrame(this.execution.timeout || 60000);
          // 多轮后续轮重试：reload 只刷新当前对话（保住已有多轮上下文），绝不能新建对话——
          // 新建会丢掉前几轮的对话历史，重发的这一轮就不再是「多轮」。故仅首轮/单轮才新建对话。
          if (!isFollowUp) await this._startNewConversation();
        } catch (e) {
          // 重试准备失败（多为账号登录态波动/VM 未就绪，reload 后找不到对话界面）：
          // 绝不向上抛——否则单条会连累整个批次崩溃退出(exit 1)。放弃本条重试，返回已有结果。
          const msg = (e.message || '').split('\n')[0];
          const hint = /找不到对话输入框|页面未加载完成/.test(msg) ? '（可能账号登录态失效，请重新录制该账号）' : '';
          if (this.logger) this.logger.warn(`       ↳ ${testCase.caseId} 重试准备失败，放弃重试${hint}: ${msg}`);
          return lastResult;
        }
      }
    }

    return lastResult;
  }

  async close() {
    // 绑定的外部主窗口（ownsPage=false，桌面场景）不关闭——那是客户端唯一的窗口，关了就没了。
    if (this.page && this.ownsPage !== false) await this.page.close();
    this.page = null;
    this.frame = null;
  }
}

module.exports = DialogRunner;
module.exports.isExtractingCritical = isExtractingCritical;
