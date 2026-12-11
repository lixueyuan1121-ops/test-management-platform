import { parseArgs } from 'node:util';
import { apiFetch, login, resolveProjectId, loadPlatformConfig, findTaskIdByTicketId, syncPlatformStatus } from './platform-report';

/**
 * 立即把指定 ticketId 的平台任务同步为目标状态。
 * 用法：npx tsx lib/sync-ticket-status.ts --ticketId=<id> --platformStatus=<online|testing|pending>
 *
 * 由主 cron 在第 2.6.4 步之后调用，实现「状态更新后立刻同步到平台」。
 */
async function main() {
  const { values } = parseArgs({
    options: {
      ticketId: { type: 'string' },
      platformStatus: { type: 'string' },
    },
  });
  const ticketId = values.ticketId;
  const platformStatus = values.platformStatus;
  if (!ticketId || !platformStatus) {
    console.error('用法: sync-ticket-status.ts --ticketId=<id> --platformStatus=<online|testing|pending>');
    process.exit(1);
  }
  const allowed = ['online', 'testing', 'pending', 'blocked'];
  if (!allowed.includes(platformStatus)) {
    console.error(`platformStatus 必须为 ${allowed.join('/')}`);
    process.exit(1);
  }

  const cfg = loadPlatformConfig(process.cwd());
  if (!cfg || !cfg.enabled) {
    console.log('SKIP: platform 未启用或配置缺失');
    return;
  }

  const token = await login(cfg);
  const projectId = await resolveProjectId(cfg, token);
  const tasks = await apiFetch(cfg, 'GET', `/api/tasks?project_id=${projectId}`, undefined, token);
  const taskId = findTaskIdByTicketId(tasks, ticketId);
  if (!taskId) {
    console.error(`SKIP: 平台未找到 ticketId=${ticketId} 的任务`);
    return;
  }

  const cur = tasks.find((t: any) => t.id === taskId);
  const changed = await syncPlatformStatus(cfg, token, cur, platformStatus);
  console.log(changed ? `OK: 平台任务 ${taskId} 状态已更新为 ${platformStatus}` : `SKIP: 平台任务 ${taskId} 保留当前状态`);
}

main().catch((e) => {
  console.error('同步失败:', (e as Error).message);
  process.exit(1);
});
