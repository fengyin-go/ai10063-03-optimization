<template>
  <div class="modal-backdrop" data-testid="rule-review-modal" @click.self="emit('close')">
    <section class="modal rule-review-modal">
      <header class="review-head">
        <h3>规则复核 · 编号 {{ ruleId }}</h3>
        <button class="btn ghost" type="button" @click="emit('close')">关闭</button>
      </header>

      <p v-if="loadError" class="error-text">{{ loadError }}</p>

      <template v-if="history">
        <div class="review-version-line">
          <span>当前生效版本：rev {{ history.current_revision }}</span>
          <span>历史快照：{{ history.snapshots.length }} 版</span>
          <span>确认痕迹：{{ history.confirmations.length }} 笔</span>
        </div>

        <h4>版本正文回查（按编号定位，重名不串）</h4>
        <div class="snapshot-list">
          <article
            v-for="snapshot in history.snapshots"
            :key="snapshot.revision"
            class="snapshot-card"
            :data-current="snapshot.is_current"
            :data-testid="`snapshot-${snapshot.revision}`"
          >
            <header>
              <strong>rev {{ snapshot.revision }}</strong>
              <span v-if="snapshot.is_current" class="tag tag-current">现行</span>
            </header>
            <p class="snapshot-name">{{ snapshot.rule_name }}</p>
            <dl class="snapshot-body">
              <template v-for="(value, key) in snapshot.rule_body" :key="String(key)">
                <dt>{{ key }}</dt>
                <dd>{{ value }}</dd>
              </template>
            </dl>
          </article>
        </div>

        <h4>版本确认工作流</h4>
        <form class="confirm-form" @submit.prevent="submitConfirmation">
          <label>
            <span>发起人</span>
            <input v-model="requester" data-testid="review-requester" required />
          </label>
          <label>
            <span>发起人角色</span>
            <select v-model="requesterRole" data-testid="review-requester-role">
              <option value="法务审查员">法务审查员</option>
              <option value="仅读查看员">仅读查看员</option>
            </select>
          </label>
          <label class="confirm-note">
            <span>复核说明</span>
            <input v-model="note" data-testid="review-note" placeholder="中断前选中该编号，发起版本确认" />
          </label>
          <button class="btn primary" data-testid="open-confirmation" type="submit" :disabled="working">
            按所选版本发起确认
          </button>
        </form>
        <p class="hint">
          待确认依据版本：rev {{ pinnedRevision }}
          <button class="link" type="button" @click="pinCurrent">改用当前生效版本</button>
        </p>

        <h4>确认待办与回执</h4>
        <form class="actor-bar" @submit.prevent>
          <label>
            <span>处置人</span>
            <input v-model="actorName" data-testid="actor-name" />
          </label>
          <label>
            <span>处置人角色</span>
            <select v-model="actorRole" data-testid="actor-role">
              <option value="规则负责人">规则负责人（有权确认新版）</option>
              <option value="法务主管">法务主管（有权确认新版）</option>
              <option value="法务审查员">法务审查员（无权，应被拒绝）</option>
            </select>
          </label>
        </form>
        <table v-if="history.confirmations.length" class="data-table confirm-table">
          <thead>
            <tr>
              <th>待办</th><th>依据版本</th><th>发起人</th><th>确认人</th><th>状态</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="record in history.confirmations" :key="record.id" :data-testid="`confirmation-${record.id}`">
              <td>#{{ record.id }}</td>
              <td>rev {{ record.revision }}</td>
              <td>{{ record.requester }}</td>
              <td>{{ record.confirmer ?? '—' }}</td>
              <td>{{ record.status }}</td>
              <td class="row-actions">
                <button class="link" type="button" @click="showReceipt(record.id)">回执</button>
                <template v-if="record.status === '待受理'">
                  <button class="link" type="button" @click="dispose(record.id, 'keep-historical')">
                    留作历史收尾
                  </button>
                  <button class="link" type="button" @click="dispose(record.id, 'return')">
                    退回发起人
                  </button>
                  <button class="link" type="button" @click="dispose(record.id, 'accept')">
                    受理确认
                  </button>
                </template>
                <button
                  v-if="record.status === '已退回发起人'"
                  class="link"
                  type="button"
                  @click="reconfirm(record.id)"
                >
                  阅更正后重新确认
                </button>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="hint">暂无确认待办。</p>

        <div v-if="receipt" class="receipt-box" data-testid="receipt-box">
          <h4>确认回执 {{ receipt.receipt?.receipt_no }}</h4>
          <dl class="snapshot-body">
            <dt>规则编号</dt><dd>{{ receipt.receipt?.rule_id }}</dd>
            <dt>依据版本</dt><dd>rev {{ receipt.receipt?.revision }}</dd>
            <dt>发起人</dt><dd>{{ receipt.receipt?.requester }}</dd>
            <dt>确认人</dt><dd>{{ receipt.receipt?.confirmer ?? '—' }}</dd>
            <dt>当前状态</dt><dd>{{ receipt.receipt?.status }}</dd>
            <dt>签发时间</dt><dd>{{ receipt.receipt?.issued_at }}</dd>
          </dl>
        </div>
      </template>
    </section>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'

import {
  actOnConfirmation,
  fetchConfirmationReceipt,
  fetchRuleVersionHistory,
  openRuleConfirmation,
  reconfirmRule,
} from '@/api/backend-service'
import type { RuleConfirmation, RuleVersionHistory } from '@/data/types'

const props = defineProps<{ ruleId: number; pinnedRevision: number }>()
const emit = defineEmits<{ close: [] }>()

const history = ref<RuleVersionHistory | null>(null)
const loadError = ref('')
const working = ref(false)
const requester = ref('复核员甲')
const requesterRole = ref('法务审查员')
const note = ref('')
const pinnedRevision = ref(props.pinnedRevision)
const receipt = ref<RuleConfirmation | null>(null)
const actorName = ref('负责人乙')
const actorRole = ref('规则负责人')

async function refresh() {
  loadError.value = ''
  try {
    history.value = await fetchRuleVersionHistory(props.ruleId)
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '版本历史读取失败'
  }
}

function pinCurrent() {
  if (history.value) pinnedRevision.value = history.value.current_revision
}

async function submitConfirmation() {
  working.value = true
  loadError.value = ''
  try {
    await openRuleConfirmation({
      rule_id: props.ruleId,
      revision: pinnedRevision.value,
      requester: requester.value,
      requester_role: requesterRole.value,
      note: note.value,
    })
    await refresh()
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '确认发起失败'
  } finally {
    working.value = false
  }
}

async function dispose(recordId: number, action: 'accept' | 'keep-historical' | 'return') {
  loadError.value = ''
  try {
    // 处置人角色由界面选择；无权限时后端会拒绝并回显原因，不影响现行版本。
    await actOnConfirmation(recordId, action, actorName.value, actorRole.value)
    await refresh()
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '待办处置失败'
  }
}

async function reconfirm(recordId: number) {
  loadError.value = ''
  try {
    await reconfirmRule(recordId, requester.value, '已阅更正正文，重新确认')
    await refresh()
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '重新确认失败'
  }
}

async function showReceipt(recordId: number) {
  loadError.value = ''
  try {
    receipt.value = await fetchConfirmationReceipt(recordId)
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : '回执读取失败'
  }
}

watch(() => props.ruleId, refresh, { immediate: true })
</script>

<style scoped>
.rule-review-modal {
  width: min(880px, 100%);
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
.actor-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 10px;
}
.actor-bar label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.actor-bar input,
.actor-bar select {
  font: inherit;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 7px;
  min-width: 180px;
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
.hint {
  color: var(--muted);
  font-size: 12px;
}
</style>
