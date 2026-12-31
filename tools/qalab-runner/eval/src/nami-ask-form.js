// 纳米 Work 反问卡片：只操作卡片内部，不向主聊天输入框发送补充消息。
const TEXT_FIELDS = 'textarea, input:not([type]), input[type="text"], input[type="search"], [contenteditable="true"]';
const DEFAULT_SELECTED_HINTS = ['is-selected', 'selected', 'active', 'checked', 'chosen'];

function selectedHintsFor(platform = {}) {
  return [...new Set([
    ...(Array.isArray(platform.askFormSelectedHints) ? platform.askFormSelectedHints : []),
    ...DEFAULT_SELECTED_HINTS
  ])];
}

async function isSelectedOption(option, hints = DEFAULT_SELECTED_HINTS, timeout = 1500) {
  return option.evaluate((el, selectedHints) => {
    const truthy = value => ['true', '1', 'selected', 'active', 'checked', 'chosen'].includes(String(value || '').toLowerCase());
    const hasState = node => {
      if (!node || node.nodeType !== 1) return false;
      for (const name of [
        'aria-selected', 'aria-checked', 'aria-pressed', 'aria-current',
        'data-selected', 'data-checked', 'data-state', 'data-status', 'data-active'
      ]) {
        if (truthy(node.getAttribute(name))) return true;
      }
      if (node.checked === true || node.selected === true) return true;
      const raw = node.className;
      const classes = (typeof raw === 'string' ? raw : (raw && raw.baseVal) || '').toLowerCase();
      return selectedHints.some(hint => classes.includes(String(hint).toLowerCase()));
    };
    const walk = root => {
      if (!root) return false;
      const queue = [root];
      while (queue.length) {
        const node = queue.shift();
        if (hasState(node)) return true;
        if (node.shadowRoot) queue.push(node.shadowRoot);
        if (node.children) queue.push(...node.children);
      }
      return false;
    };
    if (walk(el)) return true;
    // 少量祖先兼容旧组件把状态写在 option 外层的可点击容器上，避免向题组继续扩大。
    let parent = el.parentElement;
    for (let depth = 0; parent && depth < 2; depth++, parent = parent.parentElement) {
      if (hasState(parent)) return true;
    }
    return false;
  }, hints, { timeout });
}

function newState(context = {}) {
  return { question: String(context.question || ''), answers: context.clarificationAnswers || {}, pending: null, history: [] };
}

function replyFor(state, key, title) {
  // 精确匹配测试提供的补充信息；不使用预期答案/评分标准生成回复。
  const configured = state.answers[key] ?? state.answers[title];
  if (typeof configured === 'string' && configured.trim()) return { text: configured.trim(), source: 'test_case' };
  return {
    text: '请依据原始需求中已明确的信息继续完成任务；未提供的信息请采用合理的示例假设，并在结果中明确标注为假设或待确认，不要表述为真实数据。保留原需求的目标和约束，不扩大任务范围。' +
      (state.question ? `\n原始需求：${state.question.slice(0, 2000)}` : ''),
    source: 'runner_default_assumption',
  };
}

async function handleAskForm(runner) {
  const state = runner._askForm || (runner._askForm = newState());
  const P = runner.platform;
  const cards = runner._ctx().locator(P.askFormSelector || '.chat-ask-form-card, chat-question-form-card');
  let card;
  for (let i = await cards.count() - 1; i >= 0; i--) {
    if (await cards.nth(i).isVisible()) { card = cards.nth(i); break; }
  }
  const completePending = () => {
    if (state.pending) state.pending.record.status = 'card_closed_or_advanced';
    state.pending = null;
  };
  if (!card) { completePending(); return false; }
  const fail = message => new Error(`[NAMI_ASK_FORM] ${message}`);
  const readIdentity = () => card.evaluate(el => {
    // 无 questionKey 的旧组件用实例标识 + 题目区分；不包含会随填写变化的 value/选中态。
    const prop = '__qalabAskInstance';
    if (!el[prop]) el[prop] = `${Date.now()}-${Math.random()}`;
    const root = el.shadowRoot || el;
    const title = root.querySelector('.ask-form__title')?.textContent?.trim() || '';
    return { request: String(el.questionKey || ''), title,
      key: JSON.stringify([el.questionKey || el[prop], title,
        [...root.querySelectorAll('.ask-form__option-label')].map(e => e.textContent)]) };
  }, undefined, { timeout: runner.execution.askFormDomTimeoutMs ?? 1500 });
  const identity = await readIdentity().catch(() => null);
  if (!identity) return false;
  if (state.pending?.key === identity.key) {
    if (Date.now() - state.pending.submittedAt > (runner.execution.askFormSubmitTimeoutMs ?? 15000)) {
      state.pending.record.status = 'submit_timeout';
      throw fail('反问已点击提交，但卡片未关闭或进入下一题；已阻止重复提交和新建对话');
    }
    return true;
  }
  completePending();
  if (state.history.length >= (runner.execution.askFormMaxSubmissions ?? 30)) throw fail('反问次数达到上限，保留当前对话待检查');

  const record = { question: identity.title, request_key: identity.request, answers: [], selections: [],
    status: 'filling', started_at: new Date().toISOString() };
  state.history.push(record);
  try {
    const optionSel = P.askFormOptionSelector || '.ask-form__option';
    // 不同版本把选中态放在 option、内部 label/radio 或 open Shadow DOM 中。
    // 配置中的 is-selected 仍优先，同时保留通用语义状态，避免点击成功后因读错状态而报错。
    const selectedHints = selectedHintsFor(P);
    const selected = option => isSelectedOption(option, selectedHints, runner.execution.askFormDomTimeoutMs ?? 1500);
    const groups = card.locator(P.askFormOptionsGroupSelector || '.ask-form__options');
    const scopes = await groups.count() ? await groups.all() : [card];
    const submit = card.locator(P.askFormSubmitSelector || '.ask-form__btn--ok');
    const clickAndConfirm = async (option, otherWasSelected = false) => {
      const submitWasEnabled = await submit.isEnabled().catch(() => false);
      const hasTextField = await option.locator(TEXT_FIELDS).count().catch(() => 0) > 0;
      let didClick = false;
      const confirmSelection = async () => {
        const deadline = Date.now() + 1200;
        while (!await selected(option) && Date.now() < deadline) await runner.page.waitForTimeout(50);
        if (await selected(option)) return true;
        // 旧版反问卡片不暴露 selected/aria 状态，只在点击后放开提交按钮。
        // 仅对无输入项的选择题接受这个证据，避免把“其它”题误判成已完成。
        // 点击动作本身必须成功，防止提交按钮原本可用时吞掉点击失败。
        const accepted = didClick && !hasTextField && await submit.isEnabled().catch(() => false) &&
          (!submitWasEnabled || !otherWasSelected);
        if (accepted) runner.logger?.info(`       ↳ [${runner.label}] 反问第 1 项未暴露选中标记，已用提交按钮可用状态确认点击生效`);
        return accepted;
      };
      const targets = [
        // 先点真正的交互元素。部分版本的外层 .ask-form__option 只是布局容器，
        // 直接点它不会触发组件的选中逻辑。
        option.locator('input[type="radio"], input[type="checkbox"]').first(),
        option.locator('[role="radio"], [role="option"], [role="menuitemradio"], button, .ask-form__option-label').first(),
        option
      ];
      for (const target of targets) {
        if (await target.count().catch(() => 0) === 0 || !await target.isVisible().catch(() => false)) continue;
        try {
          const inputType = await target.getAttribute('type').catch(() => null);
          if (inputType === 'radio' || inputType === 'checkbox') await target.check({ force: true, timeout: 1200 });
          else await target.click({ force: true, timeout: 1200 });
          didClick = true;
        } catch (_) { continue; }
        if (await confirmSelection()) return true;
      }
      // Web Components 可能把可点击节点放在 Playwright 选择器看不到的开放子树里。
      // 通过 DOM click 再补一次，事件仍会沿真实 DOM 冒泡到组件。
      if (await option.count().catch(() => 0) > 0) {
        try {
          await option.evaluate(el => {
            const input = el.querySelector('input[type="radio"], input[type="checkbox"]');
            if (input && typeof input.click === 'function') input.click();
            else if (typeof el.click === 'function') el.click();
          });
          didClick = true;
          if (await confirmSelection()) return true;
        } catch (_) {}
      }
      return false;
    };
    for (const scope of scopes) {
      const options = scope.locator(optionSel);
      let chosen = null;
      let chosenIndex = -1;
      // 测评流程统一选择每道题的第一个可见选项，不沿用上一次卡片残留的答案。
      for (let i = 0; i < await options.count(); i++) {
        if (await options.nth(i).isVisible()) { chosen = options.nth(i); chosenIndex = i; break; }
      }
      if (chosen) {
        let otherWasSelected = false;
        for (let i = 0; i < await options.count(); i++) {
          const option = options.nth(i);
          if (i !== chosenIndex && await option.isVisible() && await selected(option)) {
            otherWasSelected = true; break;
          }
        }
        if (!await selected(chosen) && !await clickAndConfirm(chosen, otherWasSelected)) {
          throw fail('无法确认反问第 1 项已选中');
        }
      }
      if (chosen) record.selections.push((await chosen.locator('.ask-form__option-label').allTextContents()).join(' ').trim());
    }
    // 等待选中“其它”后 Lit 渲染输入框，支持 textarea / contenteditable 与多个输入。
    await runner.page.waitForTimeout(100);
    const filled = new Map();
    const fillFields = async () => {
      const fields = card.locator(TEXT_FIELDS);
      for (let i = 0; i < await fields.count(); i++) {
        const field = fields.nth(i);
        if (!await field.isVisible() || !await field.isEditable()) continue;
        const info = await field.evaluate(el => ({
          value: 'value' in el ? el.value : el.innerText,
          label: el.getAttribute('aria-label') || el.getAttribute('placeholder') || '',
          maxLength: el.maxLength ?? -1,
          singleLine: el.tagName === 'INPUT',
          // 未选中的其它选项可能仍挂着输入框，不可给它填内容。
          inactive: !!el.closest('.ask-form__option') &&
            !(el.closest('.ask-form__option').getAttribute('aria-selected') === 'true' ||
              el.closest('.ask-form__option').classList.contains('is-selected')),
        }));
        if (info.inactive) continue;
        const reply = info.value?.trim() ? { text: info.value, source: 'existing_input' }
          : replyFor(state, identity.request, identity.title);
        if (info.singleLine) reply.text = reply.text.replace(/[\r\n]+/g, ' ');
        if (info.maxLength >= 0 && reply.text.length > info.maxLength) throw fail(`输入框长度限制为 ${info.maxLength}，无法完整填写补充说明`);
        if (!info.value?.trim()) await field.fill(reply.text, { timeout: 3000 });
        const value = await field.evaluate(el => 'value' in el ? el.value : el.innerText);
        if (value !== reply.text) throw fail('反问输入内容校验失败');
        if (!filled.has(i)) {
          const evidence = { field: info.label, text: value, source: reply.source };
          filled.set(i, evidence); record.answers.push(evidence);
        } else if (filled.get(i).text !== value) throw fail('输入内容在等待提交时发生变化');
      }
    };
    const beforeFill = await readIdentity().catch(() => null);
    if (!beforeFill || beforeFill.key !== identity.key) {
      record.status = 'replaced';
      return false;
    }
    if (await submit.count() !== 1) throw fail('未找到唯一的反问提交按钮');
    const deadline = Date.now() + (runner.execution.askFormReadyTimeoutMs ?? 3000);
    // 部分版本选中其它后异步挂载输入，等待时持续检查，而不是盲点禁用按钮。
    do {
      const current = await readIdentity().catch(() => null);
      if (!current || current.key !== identity.key) {
        record.status = 'replaced';
        return false;
      }
      await fillFields();
      if (await submit.isEnabled()) break;
      await runner.page.waitForTimeout(100);
    } while (Date.now() < deadline);
    if (!await submit.isEnabled()) throw fail('填写后提交按钮仍不可用，请检查必填项或输入校验');
    const valid = await card.locator('input:visible, textarea:visible').evaluateAll(els => els.every(el => !el.checkValidity || el.checkValidity()));
    if (!valid) throw fail('反问表单未通过输入校验');
    const beforeSubmit = await readIdentity().catch(() => null);
    if (!beforeSubmit || beforeSubmit.key !== identity.key) {
      record.status = 'replaced';
      return false;
    }
    state.pending = { key: identity.key, submittedAt: Date.now(), record };
    await submit.click({ timeout: 2000 });
    record.status = 'submitted';
    record.submitted_at = new Date().toISOString();
    runner.logger?.info(`       ↳ [${runner.label}] 专家反问：已填写 ${record.answers.length} 项并提交，等待关闭或下一题`);
    return true;
  } catch (error) {
    const transient = /Timeout|detached|not attached|Target closed|execution context|not connected/i.test(error?.message || '');
    if (transient && Date.now() - Date.parse(record.started_at) < (runner.execution.askFormDomRetryMs ?? 8000)) {
      record.status = 'rerendering';
      runner.logger?.info(`       ↳ [${runner.label}] 反问卡片正在重渲染，稍后重新定位并继续`);
      return false;
    }
    record.status = 'failed'; record.error = error.message;
    throw error.message.startsWith('[NAMI_ASK_FORM]') ? error : fail(error.message.split('\n')[0]);
  }
}

module.exports = { TEXT_FIELDS, newState, handleAskForm, selectedHintsFor, isSelectedOption };
