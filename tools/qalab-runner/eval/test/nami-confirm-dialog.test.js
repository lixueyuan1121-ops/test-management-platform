const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
const DialogRunner = require('../src/dialog-runner');
const platform = require('../config/default.config').platform;

let browser;

before(async () => { browser = await chromium.launch({ headless: true }); });
after(async () => { await browser?.close(); });

test('selects and submits a choice dialog rendered in an open shadow root', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());

  await page.setContent('<openclaw-app></openclaw-app>');
  await page.evaluate(() => {
    const root = document.querySelector('openclaw-app').attachShadow({ mode: 'open' });
    root.innerHTML = `
      <div class="n-modal" role="dialog">
        <h3>[单选] 这份 PPT 主要用于哪种场景？</h3>
        <div class="question-group">
          <div role="radio" aria-checked="false">经销商招商路演</div>
          <div role="radio" aria-checked="false">内部战略评审</div>
          <div role="radio" aria-checked="false">董事会/投资人汇报</div>
          <div role="radio" aria-checked="false">其它</div>
        </div>
        <button class="submit" disabled>提交</button>
      </div>`;

    const options = [...root.querySelectorAll('[role="radio"]')];
    const submit = root.querySelector('.submit');
    for (const option of options) {
      option.onclick = () => {
        for (const item of options) item.setAttribute('aria-checked', String(item === option));
        submit.disabled = false;
      };
    }
    submit.onclick = () => {
      window.submitCount = (window.submitCount || 0) + 1;
      root.querySelector('.n-modal').remove();
    };
  });

  const runner = new DialogRunner(null, platform, {}).attachToPage(page);
  runner.frame = page;

  assert.equal(await runner._dismissConfirmDialogs(), true);
  assert.equal(await page.evaluate(() => window.submitCount || 0), 1);
  assert.equal(await page.locator('.n-modal').count(), 0);
});

test('selects hidden native radios through visible labels and handles each question group', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());

  await page.setContent('<openclaw-app></openclaw-app>');
  await page.evaluate(() => {
    const root = document.querySelector('openclaw-app').attachShadow({ mode: 'open' });
    root.innerHTML = `
      <div class="n-modal" role="dialog">
        <div class="question-group"><label><input type="radio" name="purpose" value="招商">招商</label><label><input type="radio" name="purpose" value="评审">评审</label></div>
        <div class="question-group"><label><input type="radio" name="audience" value="客户">客户</label><label><input type="radio" name="audience" value="内部">内部</label></div>
        <button class="submit" disabled>提交</button>
      </div>`;
    const inputs = [...root.querySelectorAll('input')];
    const submit = root.querySelector('.submit');
    for (const input of inputs) input.addEventListener('change', () => {
      submit.disabled = !inputs.every(item => item.checked || [...root.querySelectorAll(`input[name="${item.name}"]`)].some(option => option.checked));
    });
    submit.onclick = () => { window.submitCount = (window.submitCount || 0) + 1; root.querySelector('.n-modal').remove(); };
  });

  const runner = new DialogRunner(null, platform, {}).attachToPage(page);
  runner.frame = page;
  assert.equal(await runner._dismissConfirmDialogs(), true);
  assert.equal(await page.evaluate(() => window.submitCount || 0), 1);
  assert.equal(await page.locator('.n-modal').count(), 0);
});

test('ignores a hidden stale modal and operates on the topmost visible modal', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());

  await page.setContent('<openclaw-app></openclaw-app>');
  await page.evaluate(() => {
    const root = document.querySelector('openclaw-app').attachShadow({ mode: 'open' });
    root.innerHTML = `
      <div class="n-modal stale" role="dialog" style="display:none"><button>提交</button></div>
      <div class="n-modal current" role="dialog"><div role="radio" aria-checked="false">继续执行</div><div role="radio" aria-checked="false">停止</div><button class="submit" disabled>提交</button></div>`;
    const current = root.querySelector('.current');
    const options = [...current.querySelectorAll('[role="radio"]')];
    const submit = current.querySelector('.submit');
    options[0].onclick = () => { options[0].setAttribute('aria-checked', 'true'); submit.disabled = false; };
    submit.onclick = () => { window.submitCount = (window.submitCount || 0) + 1; current.remove(); };
  });

  const runner = new DialogRunner(null, platform, {}).attachToPage(page);
  runner.frame = page;
  assert.equal(await runner._dismissConfirmDialogs(), true);
  assert.equal(await page.evaluate(() => window.submitCount || 0), 1);
  assert.equal(await page.locator('.stale').count(), 1);
});

test('does not let the broad legacy tool selector swallow a regular choice modal', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());

  await page.setContent('<openclaw-app></openclaw-app>');
  await page.evaluate(() => {
    const root = document.querySelector('openclaw-app').attachShadow({ mode: 'open' });
    root.innerHTML = `<div class="panel" role="dialog">
      <div class="question-group"><div role="radio" aria-checked="false">允许</div><div role="radio" aria-checked="false">拒绝</div></div>
      <button disabled>提交</button>
    </div>`;
    const options = [...root.querySelectorAll('[role="radio"]')];
    const submit = root.querySelector('button');
    options[0].onclick = () => { options[0].setAttribute('aria-checked', 'true'); submit.disabled = false; };
    submit.onclick = () => { window.submitCount = (window.submitCount || 0) + 1; root.querySelector('.panel').remove(); };
  });

  const runner = new DialogRunner(null, platform, {}).attachToPage(page);
  runner.frame = page;
  assert.equal(await runner._dismissConfirmDialogs(), true);
  assert.equal(await page.evaluate(() => window.submitCount || 0), 1);
  assert.equal(await page.locator('.panel').count(), 0);
});

test('keeps the dedicated tool confirmation path for its own card structure', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());

  await page.setContent('<openclaw-app></openclaw-app>');
  await page.evaluate(() => {
    const root = document.querySelector('openclaw-app').attachShadow({ mode: 'open' });
    root.innerHTML = `<tool-confirm-modal><div class="panel" role="dialog">
      <div class="opt">是，运行工作流</div><div class="opt">否</div><button class="btn-submit">提交</button>
    </div></tool-confirm-modal>`;
    const card = root.querySelector('tool-confirm-modal');
    const options = [...card.querySelectorAll('.opt')];
    const submit = card.querySelector('.btn-submit');
    options[0].onclick = () => options[0].classList.add('selected');
    submit.onclick = () => { window.submitCount = (window.submitCount || 0) + 1; card.remove(); };
  });

  const runner = new DialogRunner(null, platform, {}).attachToPage(page);
  runner.frame = page;
  assert.equal(await runner._dismissConfirmDialogs(), true);
  assert.equal(await page.evaluate(() => window.submitCount || 0), 1);
  assert.equal(await page.locator('tool-confirm-modal').count(), 0);
});

test('handles connector and model confirmation overlays by affirmative action text', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());

  await page.setContent(`<div class="confirm-overlay"><p>是否授权连接器并切换模型？</p>
    <button>取消</button><button id="approve">授权并切换</button></div>`);
  await page.locator('#approve').evaluate(button => {
    button.onclick = () => { window.approved = (window.approved || 0) + 1; button.closest('.confirm-overlay').remove(); };
  });

  const runner = new DialogRunner(null, platform, {}).attachToPage(page);
  runner.frame = page;
  assert.equal(await runner._dismissConfirmDialogs(), true);
  assert.equal(await page.evaluate(() => window.approved || 0), 1);
  assert.equal(await page.locator('.confirm-overlay').count(), 0);
});
