<template>
  <section class="page" data-testid="release-panel">
    <header class="page-head">
      <div>
        <h2>港口现场放行面板</h2>
        <p class="page-desc">
          按港口核对放行收件：每条收件关联本港已确认的挂靠与港口审核回执，
          没有本港确认挂靠的申报不能放行。
        </p>
      </div>
      <div class="page-actions">
        <label class="filter-item">
          <span>办理港口</span>
          <select v-model="port" data-testid="release-port" @change="reload">
            <option v-for="item in ports" :key="item" :value="item">{{ item }}</option>
          </select>
        </label>
        <button class="btn" data-testid="release-refresh" type="button" @click="reload">刷新</button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" data-testid="release-error">{{ errorMessage }}</p>
    <p v-if="message" class="ok-text" data-testid="release-message">{{ message }}</p>

    <table class="data-table">
      <thead>
        <tr>
          <th>申报单</th>
          <th>航次</th>
          <th>审批状态</th>
          <th>本港挂靠</th>
          <th>确认到港</th>
          <th>港口审核回执</th>
          <th>放行依据</th>
          <th>收件状态</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="row in rows"
          :key="row.id"
          :data-testid="`release-row-${row.id}`"
          :data-status="String(inboxOf(row)?.status ?? '未进收件栏')"
        >
          <td>#{{ row.id }} {{ row.申报类型 }}</td>
          <td>{{ row.航次编号 }}</td>
          <td>{{ row.status }}</td>
          <td>{{ inboxOf(row)?.挂靠记录 ? `#${inboxOf(row)?.挂靠记录}` : '无本港确认' }}</td>
          <td>{{ inboxOf(row)?.确认到港 || '未确认' }}</td>
          <td>{{ inboxOf(row)?.回执编号 || '未签发' }}</td>
          <td>{{ inboxOf(row)?.放行依据 || '—' }}</td>
          <td>{{ inboxOf(row)?.status ?? '未进收件栏' }}</td>
          <td class="row-actions">
            <button
              class="link"
              type="button"
              :data-testid="`release-open-${row.id}`"
              @click="activeId = String(row.id)"
            >
              打开办理
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td colspan="9" class="empty-state">该港口暂无申报</td>
        </tr>
      </tbody>
    </table>

    <section v-if="active" class="release-detail" data-testid="release-detail">
      <h3>继续放行请求：申报单 #{{ active.id }}（{{ active.申报港口 }}）</h3>
      <dl class="release-facts">
        <div>
          <dt>本港确认挂靠</dt>
          <dd data-testid="release-port-call">
            {{ activeInbox?.挂靠记录 ? `#${activeInbox.挂靠记录}` : '无' }}
          </dd>
        </div>
        <div>
          <dt>确认到港事实</dt>
          <dd data-testid="release-arrival">{{ activeInbox?.确认到港 || '未确认' }}</dd>
        </div>
        <div>
          <dt>港口审核回执</dt>
          <dd data-testid="release-receipt">{{ activeInbox?.回执编号 || '未签发' }}</dd>
        </div>
        <div>
          <dt>放行判断</dt>
          <dd data-testid="release-verdict">{{ verdict }}</dd>
        </div>
      </dl>
      <div class="page-actions">
        <button
          class="btn"
          type="button"
          data-testid="release-to-inbox"
          :disabled="busy"
          @click="applyTo('放入放行收件栏')"
        >
          放入放行收件栏
        </button>
        <button
          class="btn"
          type="button"
          data-testid="release-approve"
          :disabled="busy"
          @click="applyTo('审核申报')"
        >
          审核申报签发回执
        </button>
        <button
          class="btn primary"
          type="button"
          data-testid="release-confirm"
          :disabled="busy || activeInbox?.status !== '可放行'"
          @click="applyTo('办理放行')"
        >
          凭回执办理放行
        </button>
      </div>
      <p class="page-desc">
        原港口：{{ active.原港口 || '—' }} · 原办理结果：{{ active.原办理结果 || '—' }}
      </p>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { listEntries, runAction } from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const ports = ['北港', '南港']
const port = ref('北港')
const clearances = ref<EntryRow[]>([])
const inbox = ref<EntryRow[]>([])
const activeId = ref('')
const message = ref('')
const errorMessage = ref('')
const busy = ref(false)

const rows = computed(() => clearances.value)
const active = computed(() => rows.value.find((row) => String(row.id) === activeId.value) ?? null)

/** 收件栏条目按申报单号关联，未进收件栏返回 null。 */
function inboxOf(row: EntryRow): EntryRow | null {
  return inbox.value.find((item) => String(item.申报单号) === String(row.id)) ?? null
}

const activeInbox = computed(() => (active.value ? inboxOf(active.value) : null))

const verdict = computed(() => {
  const row = active.value
  if (!row) return ''
  const item = activeInbox.value
  if (!item) return '尚未进收件栏：先放入收件栏再核对本港确认挂靠'
  if (item.status === '可放行') {
    return `允许沿 ${item.确认到港} 到港事实在${port.value}办理放行`
  }
  if (item.status === '已阻断') {
    return `收件仍在等新到港事实：${item.放行结论}`
  }
  return String(item.放行结论)
})

async function applyTo(action: string) {
  if (!active.value) return
  busy.value = true
  message.value = ''
  errorMessage.value = ''
  try {
    const result = await runAction('clearance', Number(active.value.id), action)
    message.value = result.message
    if (!result.ok) errorMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '办理失败'
  } finally {
    busy.value = false
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const clearancePage = await listEntries('clearance', { 申报港口: port.value })
    clearances.value = clearancePage.items
    const inboxPage = await listEntries('release_inbox', { 申报港口: port.value })
    inbox.value = inboxPage.items
    if (!activeId.value || !rows.value.some((row) => String(row.id) === activeId.value)) {
      activeId.value = rows.value.length ? String(rows.value[0].id) : ''
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '放行收件读取失败'
  }
}

onMounted(reload)
</script>
