import http from './http'
import { loadEvalQueryPages } from '@/utils/evalQueryPages'

export const login = (username, password) =>
  http.post('/auth/login', { username, password })

export const getMe = () => http.get('/auth/me')

export const listProjects = (includeInternal = false) =>
  http.get('/projects', { params: includeInternal ? { include_internal: true } : {} })
export const createProject = (data) => http.post('/projects', data)
export const updateProject = (id, data) => http.patch(`/projects/${id}`, data)

export const listMembers = (pid) => http.get(`/projects/${pid}/members`)
export const addMember = (pid, data) => http.post(`/projects/${pid}/members`, data)
export const updateMember = (pid, uid, data) => http.patch(`/projects/${pid}/members/${uid}`, data)
export const removeMember = (pid, uid) => http.delete(`/projects/${pid}/members/${uid}`)

export const listUsers = (keyword) => http.get('/users', { params: { keyword } })
export const createUser = (data) => http.post('/users', data)
export const updateUser = (id, data) => http.patch(`/users/${id}`, data)
export const resetPassword = (id, data) => http.patch(`/users/${id}/password`, data)

// ===== P1: 任务 / 日报 / 统计 =====
export const listTasks = (params) => http.get('/tasks', { params, paramsSerializer: { indexes: null } })
export const getTaskDetail = (id) => http.get('/tasks/' + id, { silent: true })
export const listTaskVersions = (project_id, withArchiveStatus = false) => http.get('/tasks/versions', { params: { project_id, with_archive_status: withArchiveStatus } })
const taskUploadOptions = data => (data.feature_html || data.requirement_file) ? { timeout: 120000 } : undefined
export async function downloadTaskRequirement(id, filename) {
  try {
    const response = await http.get('/tasks/' + id + '/requirement-file', {
      responseType: 'blob', returnResponse: true, silent: true, timeout: 120000,
    })
    _saveBlob(response.data, _filenameFromResp(response, filename))
  } catch (error) {
    throw new Error(await _blobErrorMsg(error))
  }
}
export async function downloadTaskFeatureReport(id, filename) {
  try {
    const response = await http.get('/tasks/' + id + '/feature-report', {
      responseType: 'blob', returnResponse: true, silent: true, timeout: 120000,
    })
    _saveBlob(response.data, _filenameFromResp(response, filename))
  } catch (error) {
    throw new Error(await _blobErrorMsg(error))
  }
}
export const createTask = (data) => http.post('/tasks', data, taskUploadOptions(data))
export const updateTask = (id, data) => http.patch(`/tasks/${id}`, data, taskUploadOptions(data))
export const deleteTask = (id) => http.delete(`/tasks/${id}`)
export const duplicateTasks = data => http.post('/tasks/duplicate', data)
export const copyYesterday = (project_id, target_date) => http.post('/tasks/copy', null, { params: { project_id, target_date } })

export const listReports = (project_id, date) => http.get('/daily-reports', { params: { project_id, date } })
export const upsertReport = (data) => http.post('/daily-reports', data)

export const teamActivity = project_id => http.get('/stats/team-activity', { params: { project_id } })
export const dailyStats = (project_id, date) => http.get('/stats/daily', { params: { project_id, date } })

// 首页跨项目汇总：今日 KPI + 近 7 天趋势（平台管理员看全部/成员看参与项目）
export const overviewStats = (date) => http.get('/stats/overview', { params: { date } })

// ===== P2: 工作量统计 + 遗留问题 =====
export const workloadStats = (project_id, from, to) => http.get('/stats/workload', { params: { project_id, from, to } })

// AI 战绩墙聚合（返回已解包 data）；params: { from: 'YYYY-MM-DD', to: 'YYYY-MM-DD' }
export const aiStats = (params) => http.get('/stats/ai', { params })
// AI 价值漏斗：生成→采纳→可自动化→执行→通过 + 真bug/选择器卡点/省时
export const aiFunnel = (days = 30, config = {}) => http.get('/stats/ai-funnel', { ...config, params: { days } })
export const listIssues = (project_id, status) => http.get('/issues', { params: { project_id, status } })
export const updateIssue = (id, data) => http.patch(`/issues/${id}`, data, { timeout: data.status === 'resolved' ? 160000 : 15000 })
export const reportIssueToGeelib = (id) => http.post(`/issues/${id}/report-geelib`, null, { timeout: 100000 })
export const getGeelibAccount = () => http.get('/auth/geelib')
export const authorizeGeelibAccount = () => http.post('/auth/geelib/authorize')
export const completeGeelibAccount = (data) => http.post('/auth/geelib/complete', data, { timeout: 40000 })
export const disconnectGeelibAccount = () => http.delete('/auth/geelib')

// ===== 测试工具广场 =====
export const listCategories = (include_inactive) => {
  const params = {}
  if (include_inactive) params.include_inactive = 'true'
  return http.get('/tools/categories', { params })
}
export const createCategory = (data) => http.post('/tools/categories', data)
export const updateCategory = (id, data) => http.patch(`/tools/categories/${id}`, data)
export const deleteCategory = (id) => http.delete(`/tools/categories/${id}`)
export const listTools = (params = {}) => {
  const p = {}
  if (params.category_id) p.category_id = params.category_id
  if (params.online_only) p.online_only = 'true'
  if (params.include_inactive) p.include_inactive = 'true'
  return http.get('/tools', { params: p })
}
export const createTool = (data) => http.post('/tools', data)
export const updateTool = (id, data) => http.patch(`/tools/${id}`, data)
export const deleteTool = (id) => http.delete(`/tools/${id}`)
export const toggleTool = (id) => http.patch(`/tools/${id}/toggle`)

// ===== QA Copilot：AI 生成测试点 =====
export const aiStatus = () => http.get('/ai/status')
export const listAiTasks = (project_id, limit = 20) => http.get('/ai/tasks', { params: { project_id, limit } })
export const listAiCases = (aid) => http.get(`/ai/tasks/${aid}/cases`)
// 跨批次查询测试点（用例库 / 日报已采纳用例共用）；params: project_id, task_id?, review_status?, category?, keyword?, limit?, offset?
// 返回 { items, total }（列表不含 script，需 script 走 getTestcase）
export const listCases = (params) => http.get('/ai/cases', { params })
// 取单条测试点完整信息(含 script)——列表已瘦身不含 script,详情/编辑按需取
export const getTestcase = (id) => http.get(`/ai/testcases/${id}`)
// 评审测试点：review_status ∈ 'adopted' | 'rejected' | 'pending'（返回已解包的测试点 data）
export const reviewTestcase = (id, review_status) => http.patch(`/ai/testcases/${id}`, { review_status })
// 设置测试点的自动化执行类型：exec_kind ∈ 'gui' | 'api' | 'cli'（下发到 runner 时决定怎么跑）
export const setCaseExecKind = (id, exec_kind) => http.patch(`/ai/testcases/${id}`, { exec_kind })
// 编辑测试点正文（title/steps/expected/category/priority,任意子集）
export const updateTestcase = (id, patch) => http.patch(`/ai/testcases/${id}`, patch)
// 删除测试点(级联清其清单项)
export const deleteTestcase = (id) => http.delete(`/ai/testcases/${id}`)
// 用例前置(关联用例):列出/挂/摘。执行主用例时前置会一并按序下发。
export const listPrereqs = (id) => http.get(`/ai/testcases/${id}/prereqs`)
export const addPrereq = (id, prereqCaseId, sortOrder) => http.post(`/ai/testcases/${id}/prereqs`, { prereq_case_id: prereqCaseId, ...(sortOrder != null ? { sort_order: sortOrder } : {}) })
export const removePrereq = (id, linkId) => http.delete(`/ai/testcases/${id}/prereqs/${linkId}`)
// 批量标记/取消回归(只改本项目用例;跨项目 id 后端忽略)。
export const bulkSetRegression = (project_id, ids, is_regression) =>
  http.patch('/ai/testcases/regression', { ids, is_regression }, { params: { project_id } })
// ===== 上线 checklist（漏斗末端：回归用例库勾选加入 → 待上线验证）=====
export const listReleaseChecklist = (project_id) => http.get('/release-checklist', { params: { project_id } })
export const addReleaseChecklist = (project_id, test_case_ids) =>
  http.post('/release-checklist/add', { test_case_ids }, { params: { project_id } })
export const removeReleaseChecklist = (project_id, test_case_ids) =>
  http.post('/release-checklist/remove', { test_case_ids }, { params: { project_id } })
// 按用例当前 steps/expected 重新生成结构化 script(仅 gui/e2e)
// 重生单条 script(方案2 P2 改入队):确定性回填快路径 job_id=null 直接返回;AI 路径返回 job_id → 轮询。
// opts.silent=true 抑制 POST 的拦截器 toast(批量逐条调用时用);job 失败统一抛错交调用方提示。
export async function genTestcaseScript(id, opts = {}) {
  const res = await http.post(`/ai/testcases/${id}/gen-script`, null, { silent: !!opts.silent, params: opts.forceRegenerate ? { force_regenerate: true } : undefined })
  if (res && res.job_id) return pollAiJob(res.job_id, { onTick: opts.onTick })   // AI 路径:等 worker 池跑完
  return res   // 快路径:已同步写回(含 case out)
}

// ===== 验收清单（测试点回流任务）=====
export const getChecklistSummary = (project_id, dates) => http.get('/tasks/checklist-summary', {
  params: { project_id, ...(Array.isArray(dates) ? { dates } : dates && typeof dates === 'object' ? dates : { date: dates }) },
  paramsSerializer: { indexes: null },
})
export const getTaskChecklist = (tid) => http.get(`/tasks/${tid}/checklist`)
export const attachChecklist = (tid, testCaseIds) => http.post(`/tasks/${tid}/checklist`, { test_case_ids: testCaseIds })
export const updateChecklistItem = (itemId, exec_status) => http.patch(`/checklist/${itemId}`, { exec_status })
export const checklistItemToIssue = (itemId, payload) => http.post(`/checklist/${itemId}/to-issue`, payload)
export const listAdoptableCases = (tid) => http.get(`/tasks/${tid}/adoptable-cases`)

// ===== 本地执行（勾选清单项下发目标机 → Claude Code 执行 → 回写）=====
// 前端只调 enqueue；拉取/认领/回写由 runner 用独立 token 完成。回写后 checklist_item.exec_status 自动更新。
export const enqueueExec = (project_id, runner, checklistItemIds) =>
  http.post('/exec-queue/enqueue', { project_id, runner, checklist_item_ids: checklistItemIds })
// 回归执行:直接按用例 id 下发(不依赖任务/采纳,不挂清单项)。release_id 可选:挂到目标发版做实体级质量统计。
export const enqueueCases = (project_id, runner, testCaseIds, release_id = null) =>
  http.post('/exec-queue/enqueue-cases', { project_id, runner, test_case_ids: testCaseIds, release_id })
// 对话测评:下发勾选的 query 到执行机(eval-queue,独立于 exec-queue 功能测试点执行)。
// payload: { project_id, runner, target_engine:'namiwork', eval_query_ids:[...] } → { run_ids, batch_id }
export const enqueueEvalQueries = (payload) => http.post('/eval-queue/enqueue', payload)
// 对话测评:某执行机上报的客户端设备(vm)列表,供下发时选目标设备。
export const listEvalDevices = (runner) => http.get('/eval-devices', { params: { runner } })
// 对话测评用例库:某项目历史生成的 eval_query 列表(再次触发验证用)。
// filters 可带 dimension(按维度) / eval_task_id(只看某测评任务用例集),二者可叠加。
export const listEvalQueries = (projectId, filters = {}) =>
  loadEvalQueryPages(params => http.get('/ai/eval-queries', { params }), { project_id: projectId, ...filters })

// ===== 对话测评判定（读 trace + 引擎判三维：思考/工具/产物）=====
// 单条触发判定；provider 可空（后端按默认引擎）。返回已解包的 _run_out（含 verdict/verdict_dims/is_abnormal）。
// 判定同步调 AI 引擎，较慢（常 30-60s），单独放宽超时到 90s（覆盖全局 15s 默认）。
// 对话测评维度注册表(从服务端拉取,避免前后端硬编码漂移)
export const listEvalDimensions = () => http.get('/ai/eval-dimensions')
// 被测产品(引擎)注册表:任务编辑时勾选测哪些产品(namiwork/workbuddy)
export const listEvalEngines = () => http.get('/ai/eval-engines')

// 对话测评用例手工 CRUD
export const createEvalQueryManual = (payload) => http.post('/ai/eval-queries/manual', payload)
// 占位符模板展开:base 题 {{变量}} × 取值列表笛卡尔积,批量生成变体题
export const expandEvalQuery = (payload) => http.post('/ai/eval-queries/expand', payload)
// AI 参数化:把一道具体题挖成 {{变量}} 模板 + 建议取值(供变体展开;不落库)
export const parameterizeEvalQuery = (payload) => http.post('/ai/eval-queries/parameterize', payload)
// 模板导入(CSV/TSV):{project_id, text?|feishu_url?, eval_task_id?, dry_run?}
// dry_run=true 仅解析预览(返回 count/skipped/preview,不落库);false 落库返回 count/skipped/attached/queries
export const importEvalQueries = (payload) => http.post('/ai/eval-queries/import', payload)
export const uploadEvalImportAttachment = (projectId, file) => {
  const data = new FormData()
  data.append('file', file)
  return http.post('/ai/eval-queries/import-attachment', data, { params: { project_id: projectId }, timeout: 120000 })
}
export const updateEvalQuery = (id, payload) => http.patch(`/ai/eval-queries/${id}`, payload)
export const deleteEvalQuery = (id) => http.delete(`/ai/eval-queries/${id}`)
export const batchDeleteEvalQueries = (payload) => http.post('/ai/eval-queries/batch-delete', payload)

// 测评任务(子分类:定制用例集合 + 整体执行 + 综合评价)
export const listEvalTasks = (projectId) => http.get('/eval-tasks', { params: { project_id: projectId } })
export const createEvalTask = (payload) => http.post('/eval-tasks', payload)
export const updateEvalTask = (id, payload) => http.patch(`/eval-tasks/${id}`, payload)
export const deleteEvalTask = (id) => http.delete(`/eval-tasks/${id}`)
export const runEvalTask = (id, payload) => http.post(`/eval-tasks/${id}/run`, payload)
// 定时执行配置(CI 回归守卫):{enabled, cron, runner};开启需 cron+runner
export const setEvalTaskSchedule = (id, payload) => http.patch(`/eval-tasks/${id}/schedule`, payload)
// 一键停止测评任务:当前批次未完成 run 收口 cancelled + 关定时
export const stopEvalTask = (id) => http.post(`/eval-tasks/${id}/stop`)
// 手动把卡在 pending/running 的未回填 run 标记为失败（收口用；已回填的后端会拒绝）
export const markEvalRunFailed = (taskId, runId) => http.post(`/eval-tasks/${taskId}/runs/${runId}/mark-failed`)
// 单条重跑失败用例：failed run 原地复位回 pending，执行机重新拉走（免整任务重跑）
export const retryEvalRun = (taskId, runId) => http.post(`/eval-tasks/${taskId}/runs/${runId}/retry`)
// 通用单条重跑（不限任务，普通题库下发的 failed run 用这个）
export const retryEvalRunAny = (runId) => http.post(`/eval-queue/${runId}/retry`)
export const stopEvalRun = (runId) => http.post(`/eval-queue/${runId}/stop`)
export const listEvalRunAttempts = (runId) => http.get(`/eval-queue/${runId}/attempts`)
// 批量重跑失败：{project_id, batch_id?, run_ids?} → {retried, run_ids}
export const retryFailedEvalRuns = (payload) => http.post('/eval-queue/retry-failed', payload)
export const listEvalTaskRuns = (id, batchId) => http.get(`/eval-tasks/${id}/runs`, { params: batchId ? { batch_id: batchId } : {} })
// 任务的执行批次历史(每次执行=一个批次:时间/条数/完成/通过率/均分,倒序);前端下拉切换查看某批
export const listEvalTaskBatches = (id) => http.get(`/eval-tasks/${id}/batches`)
export const requestEvalTaskSummary = (id, payload) => http.post(`/eval-tasks/${id}/summarize`, payload, { silent: true })
export const getEvalTaskSummaryStatus = (id, batchId, signal) => http.get(`/eval-tasks/${id}/summary-status`,
  { params: batchId ? { batch_id: batchId } : {}, silent: true, signal })

export async function streamEvalTaskSummary(taskId, payload, { onDone, onError, signal, onTick } = {}) {
  try {
    const { job_id } = await http.post(`/eval-tasks/${taskId}/summarize`, payload || {}, { silent: true })
    const r = await pollAiJob(job_id, { signal, onTick })
    if (r && r.skipped) onDone?.({ status: 'failed', msg: r.reason || '无可评素材' })
    else onDone?.({ status: 'done', summary_share_code: r?.share_code })
  } catch (e) {
    onError?.(e?.message || '生成失败')
  }
}

// 单条判定改入队(方案2 P2):POST 拿 job_id → 轮询取判定结果(与归因同款)。
// 返回 judge result {run_id,status,verdict,verdict_dims,verdict_reason,is_abnormal,...}。
export async function judgeEvalRun(runId, provider, { onTick } = {}) {
  const { job_id } = await http.post(`/eval-judge/${runId}`, { provider }, { silent: true })
  return pollAiJob(job_id, { onTick })
}
// 人工复核标注(失败收敛):mark = confirmed/false_positive/false_negative/null(清除),note 可空
export const reviewEvalRun = (runId, mark, note, judgmentId) => http.post(`/eval-judge/${runId}/review`, { mark, note, judgment_id: judgmentId })
export const listEvalJudgments = runId => http.get(`/eval-judge/${runId}/judgments`)
export const downloadEvalArtifact = (runId, artifactId) => http.get(`/eval-queue/${runId}/artifacts/${artifactId}`, { responseType: 'blob' })
// 判定质量统计(evaluator alignment):用复核标注反推 AI 判定准确率/误报率/漏报率,按引擎横评
export const evalJudgeQuality = (projectId) => http.get('/eval-judge/judge-quality', { params: { project_id: projectId } })
// 批量判定改入队(方案2 P2):POST 返回 {job_ids,count,skipped},每条 run 一个 job 由 worker 池并发跑。
// 调用方拿 job_ids 后自行轮询(见 pollAiJobs)。
export const judgeEvalBatch = (payload) => http.post('/eval-judge/batch', payload, { silent: true })
// 手动批量判定整批完成后补推推推通知(带在线报告链接)。payload: {project_id, task_id?, judged, failed}。
// 静默:通知失败不打扰用户(判定本身已成功)。
export const notifyEvalJudgeBatchDone = (payload) => http.post('/eval-judge/notify-batch-done', payload, { silent: true })

// 批量轮询一组 job 直到全部终态(done/failed/cancelled);onProgress 回传 {done,total}。返回 results 数组。
export async function pollAiJobs(jobIds, { interval = 2000, onProgress } = {}) {
  const results = []
  for (let i = 0; i < jobIds.length; i++) {
    try { results.push(await pollAiJob(jobIds[i], { interval })) }
    catch (e) { results.push({ error: e?.message || '失败' }) }
    onProgress?.({ done: i + 1, total: jobIds.length })
  }
  return results
}
// 异常会话（is_abnormal=判定 fail）列表，供复核/推送
export const listAbnormalEvalRuns = (projectId) => http.get('/eval-judge/abnormal', { params: { project_id: projectId } })
// eval 执行历史（子项2 端点 /eval-queue/history；此前未在 api 封装，新增）；返回 _to_out 列表（含 payload/status/verdict）
export const listEvalRuns = (projectId, batchId, runId) => http.get('/eval-queue/history', { params: { project_id: projectId, ...(batchId ? { batch_id: batchId } : {}), run_id: runId } })
// 批次趋势(每批次一个点:通过率/均分),测评结果页趋势曲线用
export const evalBatchTrend = (projectId) => http.get('/eval-queue/trend', { params: { project_id: projectId } })

// ===== 对话测评导出/推送 =====
// 导出到飞书表；payload: { project_id, sheet_url, abnormal_only?, batch_id?, start_row? } → { exported, sheet_url }
// 批量导出为顺序网络循环(N 行 × 飞书 PUT)，放宽超时到 300s（覆盖全局 15s 默认，参照 judge 端点）。
export const exportEvalFeishu = (payload) => http.post('/eval-export/feishu', payload, { timeout: 300000 })
// 推送勾选的测评结果到 multica；payload: { project_id, run_ids, batch_id? }
// 逐条推送(multica CLI/HTTP，每条可达 60s)，放宽超时到 300s（覆盖全局 15s 默认，参照 judge 端点）。
export const pushEvalMultica = (payload) => http.post('/eval-export/multica', payload, { timeout: 300000 })
// 待推 multica 的异常数（is_abnormal 且未 pushed）→ { pending }
export const evalMulticaPending = (projectId) => http.get('/eval-export/multica-pending', { params: { project_id: projectId } })
export const listMulticaResults = (params) => http.get('/eval-export/multica-results', { params })
export const listMulticaRetests = (runId) => http.get(`/eval-export/multica-results/${runId}/retests`)
export const createMulticaRetest = (payload) => http.post('/eval-export/multica-retest', payload)

// ===== 导出 Playwright 脚本（回归用例库 → 开发本地自测）=====
// 下载类接口用 responseType:'blob' + returnResponse:true —— 拿到完整响应（含头），
// 绕开 http.js 对 {code,msg,data} 的解包；错误 body 也成了 Blob，需手动读回 JSON 取 msg。

// 触发浏览器保存一个 Blob；文件名优先取响应头 Content-Disposition。
function _saveBlob(blob, filename) {
  const url = window.URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.URL.revokeObjectURL(url)
}

function _filenameFromResp(resp, fallback) {
  const cd = resp.headers?.['content-disposition'] || ''
  // 优先 RFC 5987 的 filename*（含 UTF-8 中文），回落普通 filename。
  const star = /filename\*=UTF-8''([^;]+)/i.exec(cd)
  if (star) { try { return decodeURIComponent(star[1]) } catch { /* 落到下面 */ } }
  const m = /filename="?([^";]+)"?/.exec(cd)
  return m ? m[1] : fallback
}

// blob 请求出错时后端返回的是 JSON 信封（被当 Blob 收），读回文本解析 msg。
async function _blobErrorMsg(error) {
  const data = error.response?.data
  if (data instanceof Blob) {
    try { const j = JSON.parse(await data.text()); return j.msg || '导出失败' } catch { return '导出失败' }
  }
  return error.message || '导出失败'
}

// 单条导出：下载一个 .spec.mjs。成功返回 true。
export async function exportPlaywrightOne(cid) {
  const resp = await http.get(`/ai/testcases/${cid}/export-playwright`, {
    responseType: 'blob', returnResponse: true,
  })
  _saveBlob(resp.data, _filenameFromResp(resp, `case-${cid}.spec.mjs`))
  return true
}

export async function downloadEvalCases(projectId, queryIds) {
  try {
    const response = await http.post('/ai/eval-queries/export', { project_id: projectId, query_ids: queryIds }, {
      responseType: 'blob', returnResponse: true, silent: true, timeout: 0,
    })
    const ext = response.data.type.includes('zip') ? 'zip' : 'md'
    _saveBlob(response.data, _filenameFromResp(response, '对话测评用例.' + ext))
  } catch (error) {
    throw new Error(await _blobErrorMsg(error))
  }
}

// 批量导出：下载 zip。返回被跳过的用例 id 数组（后端经 X-Export-Skipped 头告知）。
export async function exportPlaywrightBulk(ids) {
  const resp = await http.post('/ai/testcases/export-playwright', { ids }, {
    responseType: 'blob', returnResponse: true,
  })
  _saveBlob(resp.data, _filenameFromResp(resp, 'playwright-cases.zip'))
  const skipped = resp.headers?.['x-export-skipped']
  return skipped ? skipped.split(',').filter(Boolean) : []
}

export { _blobErrorMsg }
// 执行历史(独立"执行结果"页):按项目/任务/设备/verdict/status 筛,最新在前,不覆盖。
export const getExecRun = id => http.get(`/exec-queue/${id}`)
export const verifyCaseReplay = (project_id, caseId) => http.post('/exec-queue/enqueue-cases', { project_id, runner: 'auto', test_case_ids: [caseId], verification_runs: 2 })
export const listExecHistory = (params) => http.get('/exec-queue/history', { params })
// 人工纠偏执行结果:verdict 三态 pass/fail/blocked + 可选备注;后端打「[人工纠偏]」前缀并同步清单。
export const correctExecVerdict = (runId, verdict, reason) =>
  http.patch(`/exec-queue/${runId}/verdict`, { verdict, reason })

// 重试:对该 run 的用例重新入队,执行机将重跑。返回 { run_id, batch_id }。
export const retryExecRun = (runId) => http.post(`/exec-queue/${runId}/retry`)

// 我的执行设备(成员登记自有 runner,拿专属 token)。token 仅注册/重置时返回明文。
export const listReleases = (params) => http.get('/releases', { params })
export const listReleaseProducts = (project_id) => http.get('/releases/products', { params: { project_id } })
export const createReleaseProduct = (data) => http.post('/releases/products', data)
export const releaseStats = (project_id) => http.get('/releases/stats', { params: { project_id } })
// 版本质量档案：每版一张记分卡(通过率/真bug/遗留问题/红黄绿)
export const releaseQuality = (project_id, limit = 6) =>
  http.get('/releases/quality', { params: { project_id, limit } })
export const getRelease = (id) => http.get(`/releases/${id}`)
export const createRelease = (data) => http.post('/releases', data)
export const updateRelease = (id, data) => http.patch(`/releases/${id}`, data)
export const deleteRelease = (id) => http.delete(`/releases/${id}`)
// 对话测评维度通过率(能力画像雷达)
export const evalDimensionStats = (project_id, days = 30, byEngine = false) =>
  http.get('/eval-judge/dimension-stats', { params: { project_id, days, ...(byEngine ? { by_engine: true } : {}) } })
// ===== 选择器注册表（语义选择器单源）=====
// listSelectors 返回 { shared:[...], by_sub:{ 子产品: [...] }, scope:{sub_product,vm_iframe,scan_branch} }；每个 key_out 含 candidates(数组)。
// 传 sub_product 使返回的 scope 对应该作用域（回显扫描分支/vm_iframe）。
export const listSelectors = (project_id, sub_product = '') => http.get('/selectors/manage', { params: { project_id, sub_product } })
export const createSelector = (body) => http.post('/selectors', body)
export const patchSelector = (id, body) => http.patch(`/selectors/${id}`, body)
export const getSelectorHistory = id => http.get(`/selectors/${id}/history`)
export const restoreSelector = (id, body) => http.post(`/selectors/${id}/restore`, body)
export const remapCaseSelector = body => http.post('/ai/testcases/remap-selector', body)
export const deleteSelector = (id) => http.delete(`/selectors/${id}`)
// 批量删除选择器 key（逐个联动降级引用它的可执行用例）。返回 { deleted, downgraded, missing }
export const batchDeleteSelectors = (ids) => http.post('/selectors/batch-delete', { ids })
// 批量设置选择器 key 的 page（页面分组，逗号分隔多页；空串=清空）。返回 { updated, page, missing }
export const batchSetSelectorDescription = (data) => http.post('/selectors/batch-description', data)
export const renameSelectorPage = (data) => http.post('/selectors/rename-page', data)
export const batchSetSelectorPage = (ids, page) => http.post('/selectors/batch-page', { ids, page })
// 手动/脚本导入注册表到 (project_id, sub_product) 作用域。body: { project_id, sub_product, registry, vm_iframe?, overwrite? }
// 返回 { imported, updated, skipped, invalid }
export const importSelectors = (body) => http.post('/selectors/import', body)
export const setSelectorScope = (body) => http.put('/selectors/scope', body)
// 一键扫描并导入:平台机器本机拉已配分支代码扫 data-testid → 导入当前作用域 → 联动回填。
// 未配分支/找不到代码副本/没装 git/git 失败 → 后端返回明确中文提示(拦截器弹出)。
// 成功返回 { imported, updated, skipped, invalid, branch, head, scanned, auto_desc, restored }
export const scanBranchImport = (body) => http.post('/selectors/scan-branch', body)
// 删除前影响范围预览：该 key 被哪些可执行用例引用。返回 { count, cases:[{id,title,exec_kind}] }
export const selectorUsage = (id) => http.get(`/selectors/${id}/usage`)
// 批量确定性回填「选择器待补」用例（补 key 后联动复活，不调 AI）。返回 { restored, remaining }
export const backfillTestcases = (project_id) => http.post('/ai/testcases/backfill', null, { params: { project_id } })
// 导入内置纳米Work注册表（仅项目 admin）；返回 { imported, skipped }
export const importLegacySelectors = (project_id) => http.post('/selectors/import-legacy', null, { params: { project_id } })

// 模块入口:登记每个模块从首页到达的导航链(nav_keys + ready_key)。
export const listModules = (project_id, sub_product = '') => http.get('/modules', { params: { project_id, sub_product } })
export const saveModule = (body) => http.post('/modules', body)
export const deleteModule = (mid) => http.delete(`/modules/${mid}`)

// ===== 项目级 api 测试环境（base_url/鉴权/接口契约，供 api 用例生成与执行）=====
// readApiEnv 返回 { base_url, auth_type, auth, contract } 或 null（仅项目 admin，含被测系统凭据）。
export const readApiEnv = (project_id) => http.get('/api-env', { params: { project_id } })
// upsertApiEnv body: { project_id, base_url?, auth_type?, auth?(对象), contract?(字符串) }
export const upsertApiEnv = (body) => http.put('/api-env', body)
// parseCurl body: { curl } → { parsed, contract_line, script_seed }（鉴权头已剥离，不回真实 token）
export const parseCurl = (curl) => http.post('/api-env/parse-curl', { curl })
// importOpenapi body: { project_id, spec(对象或JSON串) } → { base_url, contract, count }（仅粘贴，不服务端拉 URL）
export const importOpenapi = (project_id, spec) => http.post('/api-env/import-openapi', { project_id, spec })
// getApiContract：成员可读的接口清单（不含鉴权凭据），供生成页展示辅助圈定。→ { base_url, contract, has_contract }
export const getApiContract = (project_id) => http.get('/api-env/contract', { params: { project_id } })

// 设备探测：网页发起一次探测（discover/verify）→ 轮询查状态/结果。
// startProbe body: { project_id, sub_product, runner, params:{contains?, mode?} } → { id }
// getProbe(id) → { id, status(pending/running/done/failed), params, result, error, ... }
//   discover result: { groups:[{frame,url,total,elements:[{tag,type,text,candidates,best}]}] }
//   verify   result: { verify:{ key:bool } }
export const startProbe = (body) => http.post('/probe', body)
export const getProbe = (id) => http.get(`/probe/${id}`)

export const listMyDevices = () => http.get('/devices')
export const registerDevice = (runner_id, name, platform = 'web') => http.post('/devices', { runner_id, name, platform })
// ===== 录制生成 e2e 脚本 =====
// 发起录制 → runner 注入捕获;轮询看实时步骤;停止;保存为用例(组装 script+回填选择器+建 e2e)。
export const startRecord = (body) => http.post('/record', body)
export const getRecord = (id) => http.get(`/record/${id}`)
export const stopRecord = (id) => http.post(`/record/${id}/stop`)
export const saveRecordAsCase = (id, body) => http.post(`/record/${id}/save-as-case`, body)
export const deleteRecord = (id) => http.delete(`/record/${id}`)
export const updateDevice = (id, patch) => http.patch(`/devices/${id}`, patch)
export const resetDeviceToken = (id) => http.post(`/devices/${id}/reset-token`)
export const deleteDevice = (id) => http.delete(`/devices/${id}`)
// 设备看板只读聚合(平台管理员)：全平台设备 + 在线状态 + 各状态执行计数 + 执行中明细
export const getDeviceOverview = (config = {}) => http.get('/devices/overview', config)

// ===== 性能测试（nami-perfdog 采集结果的下发 / 回传 / 在线报告）=====
export const dispatchPerfJob = (data) => http.post('/perf/jobs', data)
export const listPerfRuns = (params) => http.get('/perf/runs', { params })
export const getPerfRun = (id) => http.get(`/perf/runs/${id}`)
export const perfReport = (params) => http.get('/perf/report', { params })
export const deletePerfRun = (id) => http.delete(`/perf/runs/${id}`)
// 报告集：把多次采集归入一个可命名、独立展示的报告
export const listPerfSets = () => http.get('/perf/report-sets')
export const createPerfSet = (name) => http.post('/perf/report-sets', { name })
export const renamePerfSet = (id, name) => http.patch(`/perf/report-sets/${id}`, { name })
export const deletePerfSet = (id) => http.delete(`/perf/report-sets/${id}`)
// 性能红线(阈值告警):{metricKey:{max?,min?}};传 {} 清空
export const setPerfThresholds = (id, thresholds) => http.patch(`/perf/report-sets/${id}/thresholds`, { thresholds })
// 交互采集控制：轮询提示/状态、点继续推进、取消采集
export const getPerfPrompt = (id) => http.get(`/perf/runs/${id}/prompt`)
export const signalPerfRun = (id) => http.post(`/perf/runs/${id}/signal`)
export const cancelPerfRun = (id) => http.post(`/perf/runs/${id}/cancel`)
// ===== Windows 签名校验（上传 → Windows 校验机执行 → 轮询结果）=====
export const signCheckStatus = (platform = 'windows') => http.get('/signcheck/status', { silent: true, params: { platform } })
export const listSignChecks = (params) => http.get('/signcheck', { params })
export const getSignCheck = (id, config) => http.get(`/signcheck/${id}`, config)
export const deleteSignCheck = (id) => http.delete(`/signcheck/${id}`)
// 请求体直接是文件原始字节（不走 multipart），文件名放 query；大文件不限时，进度走 onProgress
export const uploadSignCheck = (file, { onProgress, signal, platform = 'windows', teamId } = {}) => http.post('/signcheck', file, {
  params: { filename: file.name, platform, team_id: teamId || undefined }, headers: { 'Content-Type': 'application/octet-stream' },
  timeout: 0, onUploadProgress: onProgress, signal,
})
export const extractUrl = (url) => http.post('/ai/extract-url', { url }, { timeout: 180000 })
export const extractFile = (file, appendTo) => {
  const fd = new FormData()
  fd.append('file', file)
  return http.post('/ai/extract-file', fd, { timeout: 180000, params: appendTo ? { append_to: appendTo } : undefined })
}

// 测试点生成(方案2 P3b:改入队+轮询,不再 SSE 流式)。保持 onDone/onError 回调形状不变:
// POST 建 job → 轮询 /api/ai-jobs/{id};done 时 onDone({cases, meta, status})。
// onTick 回传真实阶段和已持久化的流式正文快照。signal 只停止等待，不中断后台执行。
export async function streamTestcases(payload, { onDone, onError, signal, onTick } = {}) {
  try {
    const { job_id } = await http.post('/ai/testcases', payload, { silent: true })
    const result = await pollAiJob(job_id, { signal, onTick })
    if (!result.cases && result.ai_task_id) {
      const [cases, coverage] = await Promise.all([listAiCases(result.ai_task_id), getRequirementCoverage(result.ai_task_id)])
      result.cases = cases; result.coverage = coverage
    }
    onDone?.({
      aiTaskId: result.ai_task_id,
      coverage: result.coverage || null,
      cases: result.cases || [],
      status: result.status || 'done',
      // 分片并行生成时,个别维度分片可能未产出(后端 partial_errors);用例照常落库,
      // 这里透传给页面提示"哪个维度没产出",避免用户以为覆盖是全的。
      partialErrors: result.partial_errors || [],
      meta: {
        case_count: result.case_count,
        duration_ms: result.duration_ms,
        cost_usd: result.cost_usd,
        output_tokens: result.output_tokens,
      },
    })
  } catch (e) {
    onError?.(e?.message || '生成失败')
  }
}

// SSE 流式生成对话测评 query：与 streamTestcases 同构（有意复制，两条 SSE 消费链路隔离，
// 与后端 ai_eval.py 独立于 api/ai.py 一致），仅 URL 不同（/api/ai/eval-queries）。
// done 帧字段为 queries（而非 testcases 的 cases）；onDone 收到整包 evt，由调用方读 evt.queries。
// 对话测评 query 生成(方案2 P3b:改入队+轮询)。保持 onDone/onError 形状:
// done 时 onDone({queries, meta, status, attached})。onTick 回传排队位次。
export async function streamEvalQueries(payload, { onDone, onError, signal, onTick } = {}) {
  try {
    const { job_id } = await http.post('/ai/eval-queries', payload, { silent: true })
    const r = await pollAiJob(job_id, { signal, onTick })
    onDone?.({
      queries: r.queries || [],
      status: r.status || 'done',
      attached: r.attached || 0,
      meta: { case_count: r.case_count, duration_ms: r.duration_ms,
              cost_usd: r.cost_usd, output_tokens: r.output_tokens },
    })
  } catch (e) {
    onError?.(e?.message || '生成失败')
  }
}

// ===== 反馈测试模块 =====
// 导入记录（机器人 ingest 批次；手动上传兜底见页面 fetch multipart）
export const feedbackImports = () => http.get('/feedback/imports')
// 重新触发某批次补 script（续补中断的）
export const refillScripts = (iid) => http.post(`/feedback/imports/${iid}/refill`)
// 反馈用例
export const feedbackCases = (params) => http.get('/feedback/cases', { params })
export const feedbackCase = (cid) => http.get(`/feedback/cases/${cid}`)
export const updateFeedbackCase = (cid, data) => http.patch(`/feedback/cases/${cid}`, data)
// 重补 script 同步调 claude CLI，耗时数十秒~数分钟，单独放大超时（全局默认 15s 不够）
export const regenFeedbackScript = (cid) => http.post(`/feedback/cases/${cid}/gen-script`, null, { timeout: 300000 })
export const deleteFeedbackCase = (cid) => http.delete(`/feedback/cases/${cid}`)
export const runFeedbackCases = (case_ids, runner) => http.post('/feedback/cases/run', { case_ids, runner })
// 回归用例集
export const feedbackSets = () => http.get('/feedback/sets')
export const createFeedbackSet = (data) => http.post('/feedback/sets', data)
export const updateFeedbackSet = (sid, data) => http.patch(`/feedback/sets/${sid}`, data)
export const deleteFeedbackSet = (sid) => http.delete(`/feedback/sets/${sid}`)
export const feedbackSetCases = (sid) => http.get(`/feedback/sets/${sid}/cases`)
export const addFeedbackSetCases = (sid, case_ids) => http.post(`/feedback/sets/${sid}/cases`, { case_ids })
export const removeFeedbackSetCases = (sid, case_ids) => http.delete(`/feedback/sets/${sid}/cases`, { data: { case_ids } })
export const runFeedbackSet = (sid) => http.post(`/feedback/sets/${sid}/run`)
export const setFeedbackSchedule = (sid, cron, enabled) => http.patch(`/feedback/sets/${sid}/schedule`, { cron, enabled })
// 回归结果
export const feedbackRuns = (set_id) => http.get('/feedback/runs', { params: { set_id } })
export const feedbackRunDetail = (rid) => http.get(`/feedback/runs/${rid}`)
// 回归防线日历(GitHub 贡献墙式:每天跑批状态 + 连续值守天数)
export const defenseCalendar = (weeks = 12, config = {}) => http.get('/feedback/defense-calendar', { ...config, params: { weeks } })

// 测试计划
export const testPlans = (project_id) => http.get('/test-plans', { params: { project_id } })
export const createTestPlan = (data) => http.post('/test-plans', data)
export const getTestPlan = (plan_id) => http.get(`/test-plans/${plan_id}`)
export const updateTestPlan = (plan_id, data) => http.patch(`/test-plans/${plan_id}`, data)
export const deleteTestPlan = (plan_id) => http.delete(`/test-plans/${plan_id}`)
export const planCandidateCases = (plan_id, params) => http.get(`/test-plans/${plan_id}/candidate-cases`, { params })
export const addPlanCases = (plan_id, case_ids) => http.post(`/test-plans/${plan_id}/cases`, { case_ids })
export const seedPlanMobileSmoke = (plan_id) => http.post(`/test-plans/${plan_id}/mobile-smoke`)
export const removePlanCases = (plan_id, case_ids) => http.delete(`/test-plans/${plan_id}/cases`, { data: { case_ids } })
export const runTestPlan = (plan_id, runner) => http.post(`/test-plans/${plan_id}/run`, { runner })
export const setTestPlanSchedule = (plan_id, cron, enabled) => http.patch(`/test-plans/${plan_id}/schedule`, { cron, enabled })
export const testPlanRuns = (params) => http.get('/test-plans/runs', { params })
export const testPlanRunDetail = (run_id) => http.get(`/test-plans/runs/${run_id}`)

// 运行时自学习选择器(self-healing 评审)
export const listLearnedSelectors = (project_id, status = 'pending') =>
  http.get('/selectors/learned', { params: { project_id, status } })
export const reviewLearnedSelector = (id, action) => http.patch(`/selectors/learned/${id}`, { action })

// 需求覆盖(需求↔用例↔发版追溯)
export const listRequirements = (params) => http.get('/requirements', { params })
export const createRequirement = (data) => http.post('/requirements', data)
export const updateRequirement = (rid, data) => http.patch(`/requirements/${rid}`, data)
export const deleteRequirement = (rid) => http.delete(`/requirements/${rid}`)
export const requirementCases = (rid) => http.get(`/requirements/${rid}/cases`)
export const linkRequirementCases = (rid, case_ids) => http.post(`/requirements/${rid}/cases`, { case_ids })
export const unlinkRequirementCases = (rid, case_ids) => http.delete(`/requirements/${rid}/cases`, { data: { case_ids } })

export const analyzeRequirement = (payload) => http.post('/ai/requirements/analyze', payload)
export const listRequirementAnalyses = (params) => http.get('/ai/requirements/analyses', { params })
export const getRequirementAnalysis = (id) => http.get(`/ai/requirements/analyses/${id}`)
export const retryRequirementAnalysis = (id) => http.post(`/ai/requirements/analyses/${id}/retry`, {}, { silent: true })
export const getRequirementOutput = (id, partId) => http.get(`/ai/requirements/analyses/${id}/outputs/${partId}`)
export const saveRequirementDraft = (id, payload) => http.patch(`/ai/requirements/analyses/${id}`, payload)
export const confirmRequirement = (id, payload) => http.post(`/ai/requirements/analyses/${id}/confirm`, payload)
export const getRequirementCoverage = (id) => http.get(`/ai/requirements/coverage/${id}`)
export const getRequirementImage = (sourceId, materialId) => http.get(`/ai/requirements/sources/${sourceId}/images/${materialId}`, { responseType: 'blob' })

// ===== AI 任务队列(方案2):POST 特性端点拿 job_id → 轮询 GET /ai-jobs/{id} 取结果 =====
// 统一轮询助手:done→resolve result;failed/cancelled→reject;onTick 回传 {status,queue_position}
// 供「排队第 N 位/生成中…」展示。silent:true 让拦截器不弹错,错误由调用方统一提示。
const _sleep = (ms) => new Promise((r) => setTimeout(r, ms))

export async function pollAiJob(jobId, { interval = 2000, signal, onTick } = {}) {
  while (true) {
    if (signal?.aborted) throw new Error('已取消')
    const job = await http.get(`/ai-jobs/${jobId}`, { silent: true, signal })
    if (signal?.aborted) throw new Error('已取消')
    onTick?.(job)
    if (job.status === 'done') return job.result
    if (job.status === 'failed') throw new Error(job.error || 'AI 任务失败')
    if (job.status === 'cancelled') throw new Error('任务已取消')
    await _sleep(interval)
  }
}

// 取消 AI 任务:仅 pending 可被后端取消(条件 UPDATE 释放队列位);running/终态 → 409(交调用方处理)。
// silent:让拦截器不弹 409 错,由调用方按「排队已取消 / 执行中无法中断」分别提示。
export const cancelAiJob = (jobId) => http.post(`/ai-jobs/${jobId}/cancel`, null, { silent: true })

// AI 失败归因:入队拿 job_id → 轮询取结果。结果 = {kind,confidence,reason,suggestion,provider,at,run_id}。
// 前置校验错误(404/400/503)由 POST 直接抛(silent 交调用方提示);onTick 供展示排队/进行中。
export async function triageExecRun(run_id, provider, { onTick } = {}) {
  const { job_id } = await http.post(`/exec-queue/${run_id}/triage`, null,
    { params: provider ? { provider } : {}, silent: true })
  return pollAiJob(job_id, { onTick })
}

// 失败聚类去噪（版本质量聚焦）
export const failClusterScope = (release_id) => http.get('/fail-clusters/scope', { params: { release_id } })
export const analyzeFailClusters = (data) => http.post('/fail-clusters/analyze', data)
export const listFailClusters = (release_id) => http.get('/fail-clusters', { params: { release_id } })
export const createIssueFromCluster = (id) => http.post(`/fail-clusters/${id}/create-issue`, {})

// RTS 回归智选
export const rtsCandidates = (release_id) => http.get('/rts/candidates', { params: { release_id } })
export const rtsAnalyze = (data) => http.post('/rts/analyze', data)
export const rtsRecommendation = (release_id) => http.get('/rts/recommendation', { params: { release_id } })

// ===== 对话式测试指挥官(Commander) =====
// ask body: { project_id, question, provider?, context? } → 返回已解包 data，形如
//   { type:'answer', answer, data?, provider? } / { type:'clarify', answer } / { type:'draft', intent, draft }
// 指挥官单轮要跑两跳 LLM（意图解析 + 叙事），数十秒远超网关/代理超时 → 走 ai_jobs 异步队列：
// POST 拿 job_id → 轮询 /ai-jobs/{id} 取 result（result 即后端信封，形如上）。onTick 供展示排队/进行中。
export async function commanderAsk(body, { onTick } = {}) {
  const { job_id } = await http.post('/commander/ask', body, { silent: true })
  return pollAiJob(job_id, { onTick })
}
// 能力清单（登录即可看）→ { capabilities:[{name,desc,params,kind}] }
export const commanderCapabilities = () => http.get('/commander/capabilities')

// Persistent goal → plan → authorized execution → evidence.
export const listTestMissions = (project_id) => http.get('/test-missions', { params: { project_id } })
export const createTestMission = (data) => http.post('/test-missions', data)
export const getTestMission = (id) => http.get(`/test-missions/${id}`)
export const decideTestMission = (id, data) => http.post(`/test-missions/${id}/decisions`, data)
export const testMissionMetrics = (params) => http.get('/test-missions/metrics', { params })

export const getMissionRunEvidence = (id, runId) => http.get(`/test-missions/${id}/runs/${runId}`)

export const cancelExecRun = (id) => http.post(`/exec-queue/${id}/cancel`)
export const clearDevicePending = (id) => http.post(`/devices/${id}/clear-pending`)

export const getSelectorAudit = params => http.get('/selector-audits', {params})
export const saveSelectorAuditSchedule = body => http.put('/selector-audits/schedule', body)
export const runSelectorAudit = body => http.post('/selector-audits/run', body)
export const cancelSelectorAudit = id => http.post(`/selector-audits/${id}/cancel`)

// ===== 提测执行（整份 md 下发到执行机，由 agent 执行）=====
export const listMdRuns = (params) => http.get('/md-runs', { params })
export const getMdRun = (id, config) => http.get(`/md-runs/${id}`, config)
export const getMdReportExecutors = (id) => http.get(`/md-runs/${id}/report-executors`, { silent: true })
export const createMdRetest = (id, data) => http.post(`/md-runs/${id}/retests`, data, { silent: true })
export const downloadMdEvidence = (runId, fileId) =>
  http.get(`/md-runs/${runId}/evidence/${fileId}`, { responseType: 'blob' })
export const createMdRun = (data) => http.post('/md-runs', data)
export const createMdRuns = (data) => http.post('/md-runs/batch', data)
export const cancelMdRun = (id) => http.post(`/md-runs/${id}/cancel`)
export const deleteMdRun = (id) => http.delete(`/md-runs/${id}`)
export const reportMdRunBugs = (id, data = {}) => http.post(`/md-runs/${id}/report-bugs`, data, { timeout: 0, silent: true })
