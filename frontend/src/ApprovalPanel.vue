<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { request } from './api'
import { ElMessageBox } from 'element-plus'
import { openApprovalEvidence, openAttachmentOriginal } from './attachmentSource'

const props = defineProps({
  initialTaskId: String,
  currentName: String,
  initialEvaluationId: String,
  initialRiskId: String,
  projectId: { type: String, required: true },
  accessKey: { type: String, required: true },
  role: { type: String, required: true },
})
const project = '/projects/' + props.projectId
const tasks = ref([])
const task = ref(null)
const evaluations = ref([])
const risks = ref([])
const ranked = ref([])
const submitting = ref(false)
const form = ref({ evaluation_run_id: '', risk_run_id: '', quotation_version_id: '', reason: '' })
const decision = ref({ outcome: 'APPROVE', reason: '' })
const exportFormat = ref('pdf')
const batch = ref(null)
const reportFormats = ['pdf', 'docx', 'xlsx', 'html']
const busy = ref(false)
const error = ref('')
let timer
let refreshing = false
const statuses = { PENDING: '待审批', APPROVED: '已批准', REJECTED: '已驳回', RETURNED: '已退回', WITHDRAWN: '已撤回' }
const verdicts = { UNKNOWN: '待核', PASS: '通过', FAIL: '不通过', NO_ISSUE: '未见风险', RISK: '确认风险' }
const eligibility = { ELIGIBLE: '合格', INELIGIBLE: '不合格', PENDING_REVIEW: '待核' }
const outcomes = { APPROVE: '批准', RETURN: '退回补件', REJECT: '驳回', WITHDRAW: '撤回' }
const availableRisks = computed(() => risks.value.filter(row => row.evaluation_run_id === form.value.evaluation_run_id))
const pending = computed(() => tasks.value.some(row => row.status === 'PENDING'))

const api = (path, body) => request(path, props.accessKey, body)
const taskPath = id => '/approval-tasks/' + id
const stamp = value => new Date(value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z').toLocaleString()
const locator = row => row.page ? '第 ' + row.page + ' 页' : row.sheet + '!' + row.cell

async function perform(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (cause) {
    error.value = cause.message
  } finally {
    busy.value = false
  }
}

async function refreshTasks() {
  tasks.value = await api(project + '/approval-tasks')
}

async function selectTask(id) {
  task.value = await api(taskPath(id))
  decision.value = { outcome: 'APPROVE', reason: '' }
}

function showSubmit() {
  return perform(async () => {
    const [evaluationRows, riskRows] = await Promise.all([
      api(project + '/evaluation-runs'), api(project + '/risk-review-runs'),
    ])
    evaluations.value = evaluationRows.filter(row => row.status === 'COMPLETED')
    risks.value = riskRows.filter(row => row.status === 'COMPLETED')
    if (evaluations.value.some(row => row.id === props.initialEvaluationId)) {
      await hydrateCandidates(props.initialEvaluationId)
      if (availableRisks.value.some(row => row.id === props.initialRiskId)) form.value.risk_run_id = props.initialRiskId
    }
    submitting.value = true
  })
}

async function hydrateCandidates(id) {
  form.value.evaluation_run_id = id
  form.value.risk_run_id = ''
  form.value.quotation_version_id = ''
  ranked.value = []
  if (!id) return
  const run = await api('/evaluation-runs/' + id)
  const candidates = new Map(run.snapshot.candidates.map(row => [row.quotation_version_id, row]))
  ranked.value = run.result.candidates
    .filter(row => row.eligibility === 'ELIGIBLE' && row.scoring_status === 'RANKED')
    .map(row => ({ ...candidates.get(row.quotation_version_id), ...row }))
    .sort((a, b) => a.rank - b.rank)
}

function selectEvaluation(id) {
  return perform(() => hydrateCandidates(id))
}

function submit() {
  return perform(async () => {
    task.value = await api(project + '/approval-tasks', form.value)
    submitting.value = false
    form.value = { evaluation_run_id: '', risk_run_id: '', quotation_version_id: '', reason: '' }
    ranked.value = []
    await refreshTasks()
  })
}

function submitDecision() {
  return perform(async () => {
    const { version, snapshot_hash } = task.value
    task.value = await api(taskPath(task.value.id) + '/decisions', { ...decision.value, version, snapshot_hash })
    await refreshTasks()
  })
}

async function withdraw() {
  const { id, version, snapshot_hash } = task.value
  let reason
  try {
    const result = await ElMessageBox.prompt('撤回后可按最新材料重新提交申请。', '撤回送审', {
      inputType: 'textarea', confirmButtonText: '确认撤回', cancelButtonText: '取消',
      inputValidator: value => !!value?.trim() && value.trim().length <= 500 || '请输入 1–500 字的撤回原因',
    })
    reason = result.value.trim()
  } catch { return }
  return perform(async () => {
    task.value = await api(taskPath(id) + '/withdraw', { version, snapshot_hash, reason })
    await refreshTasks()
  })
}

function makeReport() {
  return perform(async () => {
    const report = await api(taskPath(task.value.id) + '/report', {})
    task.value = { ...task.value, report }
  })
}

async function downloadFile(path, name, body) {
  const headers = { Authorization: 'Bearer ' + props.accessKey }
  if (body) headers['Content-Type'] = 'application/json'
  const response = await fetch('/api/v1' + path, { headers, method: body ? 'POST' : 'GET', body: body ? JSON.stringify(body) : undefined })
  if (!response.ok) throw new Error((await response.json().catch(() => null))?.message || '下载失败，请重试')
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function download() {
  const id = task.value.report.id
  return perform(() => downloadFile('/reports/' + id + '/download?format=' + exportFormat.value,
    'smartprocure-' + id + '.' + exportFormat.value))
}

function prepareBatch() {
  return perform(async () => { batch.value = { rows: await api(project + '/reports'), ids: [], format: 'pdf' } })
}

function exportBatch() {
  return perform(() => downloadFile(project + '/reports/export', '采购报告合集.zip',
    { report_ids: batch.value.ids, format: batch.value.format }))
}

function original(row, download = false) {
  return perform(() => task.value.status === 'PENDING'
    ? openAttachmentOriginal(row.attachment_id, row.filename, row.media_type, props.accessKey, row.page, row.id)
    : openApprovalEvidence(task.value.id, row, props.accessKey, download))
}

async function refreshWorkflow() {
  if (busy.value || refreshing || !['QUEUED', 'WAITING', 'RESUMING'].includes(task.value?.workflow_status)) return
  const id = task.value.id
  refreshing = true
  try {
    const updated = await api(taskPath(id))
    if (busy.value || task.value?.id !== id || task.value.version > updated.version) return
    tasks.value = tasks.value.map(row => row.id === updated.id ? updated : row)
    task.value = updated
  } catch {
    // Keep the current form and try the next refresh.
  } finally {
    refreshing = false
  }
}

onMounted(() => {
  perform(async () => {
    await refreshTasks()
    if (tasks.value.length) await selectTask(props.initialTaskId || tasks.value[0].id)
  })
  timer = setInterval(refreshWorkflow, 2500)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="panel approval">
    <div class="section-head">
      <h2>采购审批与报告</h2>
      <div class="action-row">
        <el-button plain :disabled="busy" @click="prepareBatch">批量导出</el-button>
        <el-button v-if="role === 'buyer'" type="primary" :disabled="busy || pending || submitting" @click="showSubmit">提交采购建议</el-button>
      </div>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <form v-if="submitting" class="record approval-form" @submit.prevent="submit">
      <label>供应商评估
        <select required :disabled="busy" :value="form.evaluation_run_id" @change="selectEvaluation($event.target.value)">
          <option value="">请选择已完成的评估</option>
          <option v-for="row in evaluations" :key="row.id" :value="row.id">需求 V{{ row.requirement_version }} · {{ stamp(row.created_at) }}</option>
        </select>
      </label>
      <label>合同风险审查
        <select v-model="form.risk_run_id" required :disabled="busy || !form.evaluation_run_id">
          <option value="">请选择同一评估的审查</option>
          <option v-for="row in availableRisks" :key="row.id" :value="row.id">{{ stamp(row.created_at) }}</option>
        </select>
      </label>
      <label>推荐供应商
        <select v-model="form.quotation_version_id" required :disabled="busy || !form.evaluation_run_id">
          <option value="">请选择已排名供应商</option>
          <option v-for="row in ranked" :key="row.quotation_version_id" :value="row.quotation_version_id">
            第 {{ row.rank }} 名 · {{ row.supplier_name }} · 报价 V{{ row.version }} · {{ row.score }} 分
          </option>
        </select>
      </label>
      <p class="muted">推荐供应商的适用制度条文均需完成人工复核，待核和确认风险会阻止提交。</p>
      <label>推荐理由<el-input v-model="form.reason" type="textarea" required maxlength="500" /></label>
      <div class="dialog-actions">
        <el-button :disabled="busy" @click="submitting = false">取消</el-button>
        <el-button type="primary" native-type="submit" :loading="busy">送审</el-button>
      </div>
    </form>

    <p v-if="!tasks.length && !submitting && !busy" class="empty">暂无审批任务</p>
    <label v-if="tasks.length" class="task-picker">审批记录
      <select :value="task?.id" :disabled="busy" @change="perform(() => selectTask($event.target.value))">
        <option v-for="row in tasks" :key="row.id" :value="row.id">{{ row.supplier_name }} · {{ statuses[row.status] }} · {{ stamp(row.created_at) }}</option>
      </select>
    </label>
    <template v-if="task">
      <article class="record">
        <div class="section-head">
          <h3>{{ task.supplier_name }} · 报价 V{{ task.snapshot.selected.version }}</h3>
          <el-tag :type="task.status === 'APPROVED' ? 'success' : 'info'">{{ statuses[task.status] }}</el-tag>
        </div>
        <p class="muted">第 {{ task.snapshot.selected.rank }} 名 · {{ task.snapshot.selected.score }} 分 · 需求 V{{ task.snapshot.evaluation.requirement_version }}</p>
        <p class="text">{{ task.submitted_by }} 推荐 · {{ task.snapshot.reason }}</p>
        <p v-if="task.status === 'PENDING' && task.pending_approvers?.length" class="muted">本级待签 {{ task.pending_approvers.join('、') }}</p>
        <ol v-if="task.reviewers?.length">
          <li v-for="entry in task.reviewers" :key="entry.actor">第 {{ entry.step }} 级 · {{ entry.actor }} ·
            {{ outcomes[entry.outcome] || (task.status === 'PENDING' ? '未签' : '流程已结束') }}
            <span v-if="entry.decided_at"> · {{ stamp(entry.decided_at) }} · {{ entry.reason }}</span></li>
        </ol>
        <el-button v-if="role === 'buyer' && task.status === 'PENDING' && currentName === task.submitted_by"
          plain type="warning" :disabled="busy" @click="withdraw">撤回送审</el-button>
        <p v-if="task.decision" class="text">{{ outcomes[task.decision.outcome] }} · {{ task.decision.actor }} · {{ stamp(task.decision.decided_at) }} · {{ task.decision.reason }}</p>
      </article>

      <details class="record">
        <summary>供应商评分与排名</summary>
        <el-table :data="task.snapshot.standings">
          <el-table-column prop="supplier_name" label="供应商" min-width="130" />
          <el-table-column prop="amount" label="报价（元）" min-width="95" />
          <el-table-column prop="delivery_days" label="交期（天）" min-width="90" />
          <el-table-column label="准入" min-width="90"><template #default="{ row }">{{ eligibility[row.eligibility] }}</template></el-table-column>
          <el-table-column prop="score" label="总分" min-width="70" />
          <el-table-column prop="rank" label="排名" min-width="70" />
        </el-table>
      </details>

      <details v-if="task.snapshot.evaluation.rule_set" class="record"><summary>规则集与资质准入</summary>
        <p>{{ task.snapshot.evaluation.rule_set.name }} V{{ task.snapshot.evaluation.rule_set.version }}</p>
        <p v-for="finding in task.snapshot.selected.qualifications" :key="finding.name">{{ finding.name }} · {{ verdicts[finding.verdict] }}
          <span v-for="cert in finding.certificates" :key="cert.id"> · {{ cert.number }} {{ cert.source }}（至 {{ cert.valid_until || '待核' }}）</span>
        </p>
      </details>
      <details v-for="group in [{ title: '需求核验', rows: task.snapshot.selected.requirements }, { title: '合同风险复核', rows: task.snapshot.selected.risks }]"
        :key="group.title" class="record">
        <summary>{{ group.title }}（{{ group.rows.length }}）</summary>
        <div v-for="row in group.rows" :key="row.id" class="finding">
          <h3>{{ row.number }} {{ row.title }} · {{ verdicts[row.verdict] }}</h3>
          <p v-if="row.source" class="muted">{{ row.policy_title }} V{{ row.policy_version }} · {{ row.source }}</p>
          <p class="text">{{ row.text || row.specification }}</p>
          <p v-if="row.note" class="muted">{{ row.reviewed_by }} · {{ row.note }}</p>
          <div v-for="span in row.evidence" :key="span.id" class="excerpt">
            <el-button link type="primary" :disabled="busy" @click="original(span)">{{ span.filename }} · {{ locator(span) }}</el-button>
            <el-button v-if="task.status !== 'PENDING'" link :disabled="busy" @click="original(span, true)">下载原件</el-button>
            <p class="text">{{ span.text }}</p>
          </div>
        </div>
      </details>

      <p v-if="task.workflow_retry_at" class="muted workflow-note">审批流程将由 Worker 自动重试。</p>
      <p v-else-if="task.workflow_status === 'QUEUED'" class="muted workflow-note">正在准备审批检查点。</p>
      <p v-else-if="task.workflow_status === 'RESUMING'" class="muted workflow-note">审批决定已保存，流程正在恢复。</p>
      <form v-if="role === 'approver' && task.status === 'PENDING' && task.workflow_status === 'WAITING' && task.pending_approvers?.includes(currentName)" class="record approval-form" @submit.prevent="submitDecision">
        <label>审批决定
          <select v-model="decision.outcome" required>
            <option value="APPROVE">批准</option><option value="RETURN">退回补件</option><option value="REJECT">驳回</option>
          </select>
        </label>
        <label>审批说明<el-input v-model="decision.reason" type="textarea" required maxlength="500" /></label>
        <div class="dialog-actions"><el-button type="primary" native-type="submit" :loading="busy">确认{{ outcomes[decision.outcome] }}</el-button></div>
      </form>
      <div v-if="task.status === 'APPROVED' && (task.report || (task.workflow_status === null && role !== 'auditor'))" class="report-actions">
        <div v-if="task.report" class="action-row">
          <el-select v-model="exportFormat" aria-label="报告格式" style="width: 110px">
            <el-option v-for="value in reportFormats" :key="value" :value="value" :label="value.toUpperCase()" />
          </el-select>
          <el-button type="primary" :loading="busy" @click="download">下载正式报告</el-button>
        </div>
        <el-button v-else type="primary" :loading="busy" @click="makeReport">生成正式报告</el-button>
      </div>
    </template>
    <el-dialog :model-value="!!batch" title="批量导出正式报告" width="min(550px, 94vw)"
      @update:model-value="value => { if (!value && !busy) batch = null }">
      <el-form v-if="batch" :disabled="busy" label-position="top" @submit.prevent="exportBatch">
        <el-form-item label="报告（最多 10 份）">
          <el-select v-model="batch.ids" multiple :multiple-limit="10" filterable placeholder="选择本项目的已归档报告" style="width:100%">
            <el-option v-for="row in batch.rows" :key="row.id" :value="row.id"
              :label="row.supplier + ' · V' + row.version + ' · ' + stamp(row.created_at)" />
          </el-select>
        </el-form-item>
        <el-form-item label="格式"><el-select v-model="batch.format">
          <el-option v-for="value in reportFormats" :key="value" :value="value" :label="value.toUpperCase()" />
        </el-select></el-form-item>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <div class="dialog-actions"><el-button type="primary" native-type="submit" :loading="busy" :disabled="!batch.ids.length">下载 ZIP</el-button></div>
      </el-form>
    </el-dialog>
  </section>
</template>

<style scoped>
.approval-form, .task-picker { display: grid; gap: 10px; }
.approval-form label { display: grid; gap: 5px; }
.task-picker { margin-top: 14px; }
select { width: 100%; min-height: 34px; padding: 4px 8px; border: 1px solid #d6deeb; border-radius: 6px; background: #fff; color: #152439; }
summary { cursor: pointer; }
.text { white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.55; }
.finding { border-top: 1px solid #e4eaf2; margin-top: 9px; padding-top: 8px; }
.excerpt { background: #f5f7fa; padding: 8px; margin: 6px 0; border-radius: 5px; font-size: 13px; }
.report-actions, .workflow-note { margin-top: 15px; }
</style>
