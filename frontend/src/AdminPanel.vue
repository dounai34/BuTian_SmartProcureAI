<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { request } from './api'

const props = defineProps({ accessKey: String })
const tab = ref('operations')
const operations = ref(null)
const history = ref([])
const spans = ref([])
const traceFilter = ref('')
const accounts = ref([])
const organizations = ref([])
const organizationName = ref('')
const form = ref({ name: '', display_name: '', role: 'buyer', organization_id: '' })
const issued = ref(null)
const busy = ref(false)
const error = ref('')
const roles = { buyer: '采购人员', requester: '需求人', approver: '审批人员', auditor: '审计人员' }
const queues = { documents: '文档解析 Worker', evaluation: '评估与审批 Worker' }
const transport = { REDIS: 'Redis', DATABASE: '数据库轮询', FALLBACK: 'Redis 不可用，数据库接管' }
const tasks = { documents: '文档解析', evaluation: '供应商评估', risk: '合同风险审查', policy_import: '制度导入', approval: '审批流程' }
const states = { QUEUED: '排队', SUBMITTED: '解析中', RUNNING: '运行中', READY: '已解析', FAILED: '失败', COMPLETED: '已完成', NEEDS_REVIEW: '待核', WAITING: '待审批', RESUMING: '恢复中' }
let timer

const api = (path, payload) => request(path, props.accessKey, payload)

async function perform(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

function refresh() {
  return perform(async () => {
    if (tab.value === 'operations') {
      const [metrics, samples] = await Promise.all([api('/operations'), api('/operations/history')])
      operations.value = metrics
      history.value = samples
    }
    else {
      const [accountRows, organizationRows] = await Promise.all([api('/accounts'), api('/organizations')])
      accounts.value = accountRows
      organizations.value = organizationRows
      if (!form.value.organization_id && organizations.value.length) form.value.organization_id = organizations.value[0].id
    }
  })
}

function findTrace() {
  return perform(async () => {
    const key = traceFilter.value.trim()
    const query = new URLSearchParams(key.includes('-') ? { task_id: key } : { correlation: key })
    spans.value = await api('/operations/history?' + query)
  })
}

function selectTab(next) {
  if (busy.value) return
  tab.value = next
  issued.value = null
  refresh()
}

function save() {
  return perform(async () => {
    issued.value = await api('/accounts', form.value)
    form.value = { name: '', display_name: '', role: 'buyer', organization_id: form.value.organization_id }
    accounts.value = await api('/accounts')
  })
}

function createOrganization() {
  return perform(async () => {
    const row = await api('/organizations', { name: organizationName.value })
    organizations.value = [...organizations.value, row]
    form.value.organization_id = row.id
    organizationName.value = ''
  })
}

function changeStatus(row) {
  return perform(async () => {
    const updated = await api('/accounts/' + row.name + '/status', { enabled: !row.enabled })
    accounts.value = accounts.value.map(item => item.name === row.name ? updated : item)
  })
}

async function rotate(row) {
  try {
    await ElMessageBox.confirm('轮换后，该账号的旧密钥会立即失效。', '轮换访问密钥', {
      confirmButtonText: '轮换', cancelButtonText: '取消', type: 'warning',
    })
  } catch { return }
  return perform(async () => { issued.value = await api('/accounts/' + row.name + '/rotate-key', {}) })
}

onMounted(() => {
  refresh()
  timer = setInterval(() => { if (tab.value === 'operations') refresh() }, 5000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <main class="admin-workspace">
    <nav class="tabs" aria-label="系统管理">
      <button type="button" :class="{ selected: tab === 'operations' }" @click="selectTab('operations')">运行监控</button>
      <button type="button" :class="{ selected: tab === 'accounts' }" @click="selectTab('accounts')">账号管理</button>
    </nav>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <section v-if="tab === 'operations'" class="panel">
      <div class="section-head">
        <h2>任务与 Worker</h2>
        <el-button size="small" plain :disabled="busy" @click="refresh">刷新</el-button>
      </div>
      <template v-if="operations">
        <p class="muted status-line">
          {{ operations.redis_configured ? 'Redis 已配置' : '数据库轮询模式' }}
          · 审批重试 {{ operations.approval_retrying }} 项
          <template v-if="operations.oldest_outbox_seconds !== null"> · 最久未投递 {{ operations.oldest_outbox_seconds }} 秒</template>
        </p>
        <article v-for="worker in operations.workers" :key="worker.queue" class="record">
          <div class="section-head">
            <h3>{{ queues[worker.queue] }}</h3>
            <el-tag :type="worker.stale ? 'danger' : worker.transport === 'FALLBACK' ? 'warning' : 'success'">
              {{ worker.stale ? '心跳超时' : transport[worker.transport] }}
            </el-tag>
          </div>
          <p class="muted">待投递 {{ worker.pending_outbox }} 项 · {{ worker.last_seen_seconds === null ? '暂无心跳' : '上次心跳 ' + worker.last_seen_seconds + ' 秒前' }}</p>
        </article>
        <table class="counts">
          <thead><tr><th scope="col">任务类型</th><th scope="col">状态计数</th></tr></thead>
          <tbody>
            <tr v-for="(counts, name) in operations.tasks" :key="name">
              <th scope="row">{{ tasks[name] }}</th>
              <td>
                <template v-if="Object.keys(counts).length">
                  <el-tag v-for="(count, status) in counts" :key="status" size="small"
                    :type="status === 'FAILED' ? 'danger' : 'info'">{{ states[status] || status }} {{ count }}</el-tag>
                </template>
                <span v-else class="muted">暂无任务</span>
              </td>
            </tr>
          </tbody>
        </table>
        <article class="record"><h3>最近 24 小时运行指标</h3>
          <el-table :data="history" size="small">
            <el-table-column prop="stage" label="阶段" min-width="180" />
            <el-table-column prop="samples" label="样本数" width="85" />
            <el-table-column prop="p95_ms" label="P95（毫秒）" width="115" />
            <el-table-column prop="failures" label="失败或重试" width="105" />
            <el-table-column prop="tokens" label="Token" width="85" />
          </el-table>
          <form class="admin-form" @submit.prevent="findTrace">
            <label>请求 ID 或任务 ID<el-input v-model="traceFilter" required maxlength="36" /></label>
            <el-button plain native-type="submit" :disabled="busy || !traceFilter.trim()">查询链路</el-button>
          </form>
          <el-table v-if="spans.length" :data="spans" size="small">
            <el-table-column prop="stage" label="阶段" min-width="185" />
            <el-table-column prop="outcome" label="结果" width="120" />
            <el-table-column prop="duration_ms" label="耗时（毫秒）" width="125" />
            <el-table-column prop="trace_id" label="请求 ID" min-width="175" />
          </el-table>
        </article>
      </template>
    </section>
    <section v-else class="panel">
      <h2>账号管理</h2>
      <form class="record admin-form" @submit.prevent="createOrganization">
        <label>组织名称<el-input v-model="organizationName" required maxlength="120" /></label>
        <el-button plain native-type="submit" :loading="busy">创建组织</el-button>
      </form>
      <form class="record admin-form" @submit.prevent="save">
        <label>登录账号<el-input v-model="form.name" required maxlength="80" placeholder="例如 buyer-team" /></label>
        <label>显示名称<el-input v-model="form.display_name" required maxlength="100" /></label>
        <label>所属组织<select v-model="form.organization_id" required><option v-for="row in organizations" :key="row.id" :value="row.id">{{ row.name }}</option></select></label>
        <label>角色<select v-model="form.role"><option v-for="(label, value) in roles" :key="value" :value="value">{{ label }}</option></select></label>
        <el-button type="primary" native-type="submit" :loading="busy">创建账号</el-button>
      </form>
      <article v-if="issued" class="record">
        <div class="section-head"><h3>{{ issued.name }} 的访问密钥</h3><el-button link @click="issued = null">关闭</el-button></div>
        <p class="muted">请复制并通过安全渠道交给账号使用人。此密钥仅在本次签发时显示。</p>
        <el-input :model-value="issued.access_key" readonly aria-label="新访问密钥" />
      </article>
      <el-table :data="accounts">
        <el-table-column prop="name" label="账号" min-width="130" />
        <el-table-column prop="display_name" label="显示名称" min-width="130" />
        <el-table-column label="组织" min-width="100"><template #default="{ row }">{{ organizations.find(org => org.id === row.organization_id)?.name }}</template></el-table-column>
        <el-table-column label="角色" width="100"><template #default="{ row }">{{ roles[row.role] }}</template></el-table-column>
        <el-table-column label="状态" width="90"><template #default="{ row }">{{ row.enabled ? '已启用' : '已停用' }}</template></el-table-column>
        <el-table-column label="操作" min-width="140">
          <template #default="{ row }">
            <el-button link :disabled="busy" @click="changeStatus(row)">{{ row.enabled ? '停用' : '启用' }}</el-button>
            <el-button link type="primary" :disabled="busy" @click="rotate(row)">轮换密钥</el-button>
          </template>
        </el-table-column>
      </el-table>
    </section>
  </main>
</template>

<style scoped>
.admin-workspace { max-width: 1040px; margin: 22px auto; padding: 0 20px; }
.status-line { margin: 12px 0; }
.admin-form { display: flex; align-items: end; flex-wrap: wrap; gap: 12px; margin-bottom: 14px; }
.admin-form label { display: grid; gap: 5px; font-size: 14px; flex: 1 1 140px; }
select { height: 32px; border: 1px solid #d6deeb; border-radius: 5px; background: #fff; color: #152439; }
.counts { width: 100%; border-collapse: collapse; margin-top: 16px; font-size: 14px; text-align: left; }
.counts th, .counts td { padding: 9px; border-bottom: 1px solid #e4eaf2; }
.counts td .el-tag { margin: 2px 5px 2px 0; }
</style>
