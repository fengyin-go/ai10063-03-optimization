import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type {
  ActionResult, ContractRisk, ClassificationResult,
  DiffResult, EntryRow, OverviewResult, PageResult, ReviewSubmit,
  RulePagePayload, TemplateMatch,
} from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ---------------------------------------------------------------------------
// 合同审查 AI API
// ---------------------------------------------------------------------------

/** AI 条款分类 */
export async function classifyClause(
  contractId: number, clauseText: string,
): Promise<ClassificationResult> {
  const response = await request('/api/contract-ai/classify', {
    method: 'POST',
    body: JSON.stringify({ contract_id: contractId, clause_text: clauseText }),
  })
  if (!response.ok) throw new Error('AI条款分类失败')
  return await response.json()
}

/** 批量 AI 条款分类 */
export async function batchClassifyClauses(
  contractId: number, clauses: string[],
): Promise<{ contract_id: number; total: number; items: ClassificationResult[] }> {
  const query = new URLSearchParams({ contract_id: String(contractId), clauses: JSON.stringify(clauses) })
  const response = await request(`/api/contract-ai/batch-classify?${query}`)
  if (!response.ok) throw new Error('批量AI分类失败')
  return await response.json()
}

/** 人工复核提交 */
export async function submitReview(item: ReviewSubmit): Promise<Record<string, unknown>> {
  const response = await request('/api/contract-ai/review', {
    method: 'POST',
    body: JSON.stringify(item),
  })
  if (!response.ok) throw new Error('提交复核失败')
  return await response.json()
}

/** 获取待人工复核列表 */
export async function getPendingReviews(): Promise<{ total: number; items: Record<string, unknown>[] }> {
  const response = await request('/api/contract-ai/pending-reviews')
  if (!response.ok) throw new Error('获取待复核列表失败')
  return await response.json()
}

/** 合同文本比对 */
export async function compareContracts(
  contractId: number, original: string, revised: string,
): Promise<DiffResult> {
  const response = await request('/api/contract-ai/diff', {
    method: 'POST',
    body: JSON.stringify({ contract_id: contractId, original, revised }),
  })
  if (!response.ok) throw new Error('合同比对失败')
  return await response.json()
}

/** 查询AI模型状态 */
export async function getModelStatus(): Promise<{
  labels: string[]; builtin_samples: number; vote_pool: Record<string, unknown>[]
}> {
  const response = await request('/api/contract-ai/model-status')
  if (!response.ok) throw new Error('获取模型状态失败')
  return await response.json()
}

/** 合同风险评分 */
export async function computeContractRisk(
  contractId: number, clauses: string[],
): Promise<ContractRisk> {
  const response = await request(`/api/risk-label/compute/${contractId}`, {
    method: 'POST',
    body: JSON.stringify({ clauses }),
  })
  if (!response.ok) throw new Error('风险计算失败')
  return await response.json()
}

/** 条款模板匹配 */
export async function matchTemplate(clauseText: string): Promise<TemplateMatch> {
  const q = encodeURIComponent(clauseText)
  const response = await request(`/api/clause-dict/match?text=${q}`)
  if (!response.ok) throw new Error('模板匹配失败')
  return await response.json()
}

// ---------------------------------------------------------------------------
// 审查规则：版本化可恢复分页与复核工作流
// ---------------------------------------------------------------------------

/**
 * 规则清单单页请求：revision 为空读当前版本，否则续读指定旧版本。
 * 409 时把服务端的版本冲突信息原样抛出，供加载器提示用户选择。
 */
export async function fetchRulePage(
  page: number,
  size: number,
  revision: number | null,
): Promise<RulePagePayload> {
  const query = new URLSearchParams({ page: String(page), size: String(size) })
  if (revision !== null) query.set('revision', String(revision))
  const response = await request(`/api/rule_dict?${query.toString()}`)
  if (response.status === 409) {
    const detail = (await response.json()).detail
    throw Object.assign(new Error(detail?.message ?? '规则集合版本已变化'), {
      conflict: {
        kind: detail?.code === 'REVISION_MISSING' ? 'REVISION_MISSING' : 'REVISION_STALE',
        heldRevision: revision,
        currentRevision: detail?.current_revision,
        changeNote: detail?.change_note ?? '',
      },
    })
  }
  if (!response.ok) {
    throw new Error(`接口返回 ${response.status}，规则清单读取失败`)
  }
  return (await response.json()) as RulePagePayload
}

/** 按编号 + 版本取规则正文；名称重复时也不会落到后来新增的规则。 */
export async function fetchRuleForReview(
  ruleId: number,
  revision: number | null,
): Promise<EntryRow> {
  const query = revision !== null ? `?revision=${revision}` : ''
  const response = await request(`/api/rule_dict/${ruleId}${query}`)
  if (!response.ok) throw new Error('规则正文读取失败')
  return await response.json()
}

export type ConfirmationInput = {
  rule_id: number
  revision: number
  requester: string
  requester_role: string
  note?: string
}

export async function openRuleConfirmation(input: ConfirmationInput) {
  const response = await request('/api/rule-review/confirmations', {
    method: 'POST',
    body: JSON.stringify(input),
  })
  if (!response.ok) throw new Error('版本确认发起失败')
  return (await response.json()) as import('@/data/types').RuleConfirmation
}

export async function actOnConfirmation(
  recordId: number,
  action: 'accept' | 'keep-historical' | 'return',
  actor: string,
  role: string,
) {
  const response = await request(`/api/rule-review/confirmations/${recordId}/${action}`, {
    method: 'POST',
    body: JSON.stringify({ actor, role }),
  })
  const body = await response.json()
  if (!response.ok) throw new Error(body?.detail ?? '确认待办处置失败')
  return body as import('@/data/types').RuleConfirmation
}

export async function reconfirmRule(recordId: number, requester: string, note = '') {
  const response = await request(`/api/rule-review/confirmations/${recordId}/reconfirm`, {
    method: 'POST',
    body: JSON.stringify({ requester, note }),
  })
  if (!response.ok) throw new Error('重新确认失败')
  return (await response.json()) as import('@/data/types').RuleConfirmation
}

export async function listRuleConfirmations(status?: string) {
  const query = status ? `?status=${encodeURIComponent(status)}` : ''
  const response = await request(`/api/rule-review/confirmations${query}`)
  if (!response.ok) throw new Error('确认待办读取失败')
  return (await response.json()) as import('@/data/types').RuleConfirmation[]
}

export async function fetchConfirmationReceipt(recordId: number) {
  const response = await request(`/api/rule-review/confirmations/${recordId}/receipt`)
  if (!response.ok) throw new Error('确认回执读取失败')
  return (await response.json()) as import('@/data/types').RuleConfirmation
}

export async function fetchRuleVersionHistory(ruleId: number) {
  const response = await request(`/api/rule-review/rules/${ruleId}/history`)
  if (!response.ok) throw new Error('规则版本历史读取失败')
  return (await response.json()) as import('@/data/types').RuleVersionHistory
}

// ---------------------------------------------------------------------------
// 联调场景控制：复现第二页首次故障与断连期间的规则集合变化
// ---------------------------------------------------------------------------

export async function armRulePageFailure(page: number): Promise<void> {
  const response = await request('/api/test-scenario/fail-page-once', {
    method: 'POST',
    body: JSON.stringify({ module: 'rule_dict', page }),
  })
  if (!response.ok) throw new Error('故障场景编排失败')
  await response.json()
}

export async function mutateRulesDuringDisconnect(): Promise<{
  revision: number
  moved_rule_id: number
  duplicate_rule_id: number
  duplicate_name: string
  total: number
}> {
  const response = await request('/api/test-scenario/mutate-rules', {
    method: 'POST',
    body: JSON.stringify({ move_rule_id: 201, duplicate_name_of: 201 }),
  })
  if (!response.ok) throw new Error('规则集合变更编排失败')
  return await response.json()
}

export async function publishRuleCorrection(ruleId = 201): Promise<{
  revision: number
  rule_id: number
  rule: EntryRow
}> {
  const response = await request(`/api/test-scenario/publish-correction?rule_id=${ruleId}`, {
    method: 'POST',
  })
  if (!response.ok) throw new Error('更正版本发布编排失败')
  return await response.json()
}