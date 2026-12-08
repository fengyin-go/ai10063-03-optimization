<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <!-- 联调场景工具：稳定复现第二页首次故障、断连期间集合变化与更正发布 -->
    <div v-if="isRuleDict" class="scenario-bar" data-testid="scenario-bar">
      <span class="scenario-title">联调场景（仅本地）</span>
      <button class="btn" type="button" @click="armFailure">让第二页首次请求失败</button>
      <button class="btn" type="button" @click="mutateRules">断连期间移动201并新增同名规则</button>
      <button class="btn" type="button" @click="publishCorrection">发布201更正版本</button>
      <button class="btn ghost" type="button" @click="restartLoader">重置清单加载</button>
    </div>

    <!-- 断点续做状态条 -->
    <div v-if="isRuleDict" class="resume-bar" data-testid="resume-bar">
      <span data-testid="resume-progress">
        已加载 {{ ruleState.items.length }} / {{ ruleState.total || total }} 条 ·
        规则集合版本 rev {{ ruleState.revision ?? '—' }}
        <template v-if="ruleState.currentRevision && ruleState.currentRevision !== ruleState.revision">
          （现行 rev {{ ruleState.currentRevision }}）
        </template>
      </span>
      <span v-if="ruleState.status === 'loading'" class="hint">正在请求第 {{ ruleState.nextPage }} 页…</span>
      <button
        v-if="ruleState.status === 'failed'"
        class="btn primary"
        data-testid="resume-button"
        type="button"
        @click="resumeLoad"
      >
        网络恢复，从第 {{ ruleState.nextPage }} 页接着加载
      </button>
      <button
        v-if="ruleState.status === 'idle' && ruleState.items.length && ruleState.items.length < ruleState.total"
        class="btn"
        type="button"
        @click="resumeLoad"
      >
        继续加载第 {{ ruleState.nextPage }} 页
      </button>
    </div>

    <!-- 版本变化提示：由用户决定继续原版还是重载新版，不自动拼版 -->
    <div v-if="ruleState.conflict" class="conflict-banner" data-testid="version-conflict">
      <p>
        规则集合已变化：你中断时持有 rev {{ ruleState.conflict.heldRevision }}，
        当前为 rev {{ ruleState.conflict.currentRevision }}。{{ ruleState.conflict.changeNote }}
      </p>
      <div class="page-actions">
        <button class="btn" data-testid="continue-old-revision" type="button" @click="continueOldRevision">
          继续原版（已读记录保持不变）
        </button>
        <button class="btn primary" data-testid="reload-latest" type="button" @click="reloadLatest">
          重新载入新版（一套自洽清单）
        </button>
      </div>
    </div>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in displayRows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-if="isRuleDict"
              class="link"
              type="button"
              :data-testid="`review-${row.id}`"
              @click="openReview(row)"
            >
              规则复核
            </button>
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!displayRows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="meta.fields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <RuleReviewPanel
      v-if="reviewTarget"
      :rule-id="reviewTarget.ruleId"
      :pinned-revision="reviewTarget.revision"
      @close="reviewTarget = null"
    />

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text" data-testid="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'

import {
  armRulePageFailure,
  createEntry,
  downloadEntries,
  fetchRulePage,
  listEntries,
  moduleMeta,
  mutateRulesDuringDisconnect,
  publishRuleCorrection,
  runAction as applyAction,
} from '@/api/backend-service'
import { ResumableRuleListLoader, type LoaderState } from '@/api/rule-list-loader'
import type { EntryRow } from '@/data/types'
import RuleReviewPanel from '@/views/RuleReviewPanel.vue'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const isRuleDict = meta.key === 'rule_dict'

const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const reviewTarget = ref<{ ruleId: number; revision: number } | null>(null)

// -- 审查规则：可恢复的版本化加载器 ---------------------------------------
const initialRuleState: LoaderState = {
  status: 'idle',
  items: [],
  revision: null,
  currentRevision: null,
  total: 0,
  pageSize: 200,
  nextPage: 1,
  loadedPages: [],
  errorMessage: '',
  conflict: null,
  changeNote: '',
}
const ruleState = ref<LoaderState>({ ...initialRuleState })
let ruleLoader: ResumableRuleListLoader | null = null
let unsubscribeLoader: (() => void) | null = null

function bindRuleLoader(loader: ResumableRuleListLoader) {
  unsubscribeLoader?.()
  ruleLoader = loader
  unsubscribeLoader = loader.subscribe((state) => {
    ruleState.value = state
    rows.value = state.items as EntryRow[]
    total.value = state.total
    errorMessage.value = state.errorMessage
  })
}

async function startRuleLoader() {
  const loader = new ResumableRuleListLoader(fetchRulePage, 200)
  bindRuleLoader(loader)
  await loader.start()
}

function resumeLoad() {
  void ruleLoader?.resume()
}

function continueOldRevision() {
  void ruleLoader?.continueHeldRevision()
}

function reloadLatest() {
  void ruleLoader?.reloadLatest()
}

function restartLoader() {
  void startRuleLoader()
}

async function armFailure() {
  errorMessage.value = ''
  try {
    await armRulePageFailure(2)
    // 若清单已完整，重新开始以便观察第二页失败；否则直接续下一页触发故障。
    if (ruleState.value.status === 'complete') {
      await startRuleLoader()
    }
    await ruleLoader?.resume()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '场景编排失败'
  }
}

async function mutateRules() {
  errorMessage.value = ''
  try {
    await mutateRulesDuringDisconnect()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '规则变更编排失败'
  }
}

async function publishCorrection() {
  errorMessage.value = ''
  try {
    await publishRuleCorrection(201)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '更正发布编排失败'
  }
}

function openReview(row: EntryRow) {
  // 复核按中断前选中的编号 + 清单所标示版本定位，重名规则不会串。
  reviewTarget.value = {
    ruleId: Number(row.id),
    revision: ruleState.value.revision ?? ruleState.value.currentRevision ?? 1,
  }
}

const displayRows = computed(() => rows.value)

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === (meta.statuses.includes('已确认') ? '已确认' : meta.statuses[meta.statuses.length - 1])).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

let requestNumber = 0
async function reload() {
  if (isRuleDict) {
    // 写操作或筛选后规则集合可能已提升版本，重新载入一套自洽的最新清单。
    await startRuleLoader()
    return
  }
  const current = ++requestNumber
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    if (current !== requestNumber) return
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    if (current === requestNumber) errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(() => {
  if (isRuleDict) {
    void startRuleLoader()
  } else {
    void reload()
  }
})

onUnmounted(() => {
  unsubscribeLoader?.()
})
</script>

<style scoped>
.scenario-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  background: #fff7ed;
  border: 1px solid #fdba74;
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 12px;
  font-size: 13px;
}
.scenario-title {
  font-weight: 700;
  color: #9a3412;
}
.resume-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  background: #ecfdf3;
  border: 1px solid #86efac;
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 12px;
  font-size: 13px;
}
.conflict-banner {
  background: #fef2f2;
  border: 1px solid #fca5a5;
  border-radius: 10px;
  padding: 12px 14px;
  margin-bottom: 12px;
}
.conflict-banner p {
  margin: 0 0 8px;
  color: #991b1b;
  font-size: 13px;
}
.hint {
  color: var(--muted);
  font-size: 12px;
}
.review-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.review-version-line {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12px;
  color: var(--muted);
  margin-bottom: 10px;
}
.snapshot-list {
  display: grid;
  gap: 10px;
  max-height: 280px;
  overflow: auto;
  margin-bottom: 12px;
}
.snapshot-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px;
  background: #fafbfc;
}
.snapshot-card[data-current='true'] {
  border-color: var(--brand);
  background: #f0f7ff;
}
.snapshot-card header {
  display: flex;
  gap: 8px;
  align-items: center;
}
.tag-current {
  background: var(--brand);
  color: #fff;
  border-radius: 999px;
  padding: 1px 8px;
  font-size: 11px;
}
.snapshot-name {
  font-weight: 600;
  margin: 6px 0;
}
.snapshot-body {
  display: grid;
  grid-template-columns: 110px 1fr;
  gap: 2px 10px;
  font-size: 12px;
  margin: 0;
}
.snapshot-body dt {
  color: var(--muted);
}
.snapshot-body dd {
  margin: 0;
  word-break: break-all;
}
.confirm-form {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  margin-bottom: 8px;
}
.confirm-form label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.confirm-form .confirm-note {
  grid-column: 1 / -1;
}
.confirm-form button {
  grid-column: 1 / -1;
}
.confirm-table {
  font-size: 12px;
}
.receipt-box {
  margin-top: 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  background: #fafbfc;
}
</style>
