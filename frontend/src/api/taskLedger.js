import http from './http'
import { pollAiJob } from './index'

export async function generateTaskDigest(data, { onTick, signal } = {}) {
  const queued = await http.post('/task-ledger/digests/generate', data, { signal })
  if (!queued.job_id) return queued
  const result = await pollAiJob(queued.job_id, { onTick, signal })
  return http.get(`/task-ledger/digests/generations/${result.generation_id}`, { signal })
}
export const saveTaskDigest = data => http.post('/task-ledger/digests', data)
export const listTaskDigests = project_id => http.get('/task-ledger/digests', { params: { project_id } })
export const previewAppReleases = data => http.post('/task-ledger/app-releases/preview', data)
export const saveAppReleases = data => http.post('/task-ledger/app-releases', data)
export const fillTaskRelease = data => http.post('/task-ledger/releases', data)

// Expired Nami authentication can require one browser login and a verified retry.
export async function publishTaskDigest(data, onSaved) {
  const url = '/task-ledger/digests/publish', timeout = 510000
  const result = await http.post(url, data, { timeout, params: { defer_release: true } })
  if (!result.job_id) return result
  onSaved?.(result.id)
  await pollAiJob(result.job_id)
  return http.post(url, { ...data, id: result.id }, { timeout, params: { prepared_hash: result.source_sha256 } })
}
export const getSharedTaskDigest = code => http.get(`/task-ledger/digests/shared/${encodeURIComponent(code)}`, { silent: true })

export async function getDigestReleaseCopy(code, signal) {
  const url = '/task-ledger/digests/shared/' + encodeURIComponent(code) + '/release-copy'
  const request = () => http.post(url, null, { silent: true, signal, params: { compact: true } })
  const result = await request()
  if (!result.job_id) return result.highlights
  await pollAiJob(result.job_id, { signal })
  return (await request()).highlights
}
