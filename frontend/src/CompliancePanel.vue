<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { request } from './api'
import { ElMessageBox } from 'element-plus'
import PolicyImports from './PolicyImports.vue'
import { openAttachmentOriginal, openOriginal } from './attachmentSource'

const props = defineProps({
  projectId: { type: String, default: '' },
  accessKey: { type: String, required: true },
  buyer: Boolean,
  initialRunId: String,
  organizationMode: Boolean,
})
const projectPath = '/projects/' + props.projectId
const policyPath = props.organizationMode ? '/organization/policy-versions' : projectPath + '/policy-versions'
const policies = ref([])
const evaluations = ref([])
const history = ref([])
const run = ref(null)
const selectedRun = ref('')
const evaluationId = ref('')
const contractGroups = ref([])
const contractIds = ref([])
const showStart = ref(false)
const loadingContracts = ref(false)
const policyForm = ref(null)
const decisionForm = ref(null)
const asOf = ref('')
const useModel = ref(false)
const busy = ref(false)
const error = ref('')
let timer
let selection = 0

const state = { QUEUED: '等待审查', RUNNING: '正在审查', COMPLETED: '已生成', FAILED: '审查失败' }
const verdicts = { UNKNOWN: '待核', RISK: '确认风险', NO_ISSUE: '未见风险' }
const retrieval = { LEXICAL: '条文检索', HYBRID: '条文 + 向量', LEXICAL_FALLBACK: '向量不可用，已使用条文检索' }
const reasons = { NO_CONTRACT: '没有可审查的合同摘录', NO_MATCH: '未找到相关摘录', REVIEW_REQUIRED: '已有候选摘录，等待复核' }
function sourcePages(row) {
  return [...new Set(row.source_refs?.map(ref => ref.page))]
}

async function openPolicyOriginal(row, page) {
  try {
    await openOriginal('/api/v1/organization/policy-imports/' + row.import_id + '/original', row.source, 'application/pdf', props.accessKey, page)
  } catch (cause) {
    error.value = cause.message
  }
}

const clauses = computed(() => new Map((run.value?.snapshot.clauses || []).map(row => [row.id, row])))
const reviewRows = computed(() => {
  if (!run.value?.result) return []
  const candidates = new Map(run.value.snapshot.candidates.map(row => [row.quotation_version_id, row]))
  const decisions = run.value.decisions || []
  return run.value.result.candidates.map(row => {
    const candidate = candidates.get(row.quotation_version_id)
    const evidence = new Map(candidate.evidence.map(item => [item.id, item]))
    return {
      ...candidate,
      modelStatus: row.model_status,
      findings: row.findings.map(item => {
        const audit = decisions.filter(decision => decision.quotation_version_id === row.quotation_version_id && decision.clause_id === item.clause_id)
        return { ...item, audit, decision: audit.at(-1), excerpts: item.candidate_evidence_ids.map(id => evidence.get(id)) }
      }),
    }
  })
})

const api = (path, body) => request(path, props.accessKey, body)
const newClause = () => ({ number: '', title: '', text: '', required: true })
const locator = row => row.page ? '第 ' + row.page + ' 页' : row.sheet + '!' + row.cell
const stamp = value => new Date(value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z').toLocaleString()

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

async function hydrate() {
  if (props.organizationMode) {
    policies.value = await api(policyPath)
    return
  }
  const [policyRows, evaluationRows, riskRows] = await Promise.all([
    api(projectPath + '/policy-versions'),
    api(projectPath + '/evaluation-runs'),
    api(projectPath + '/risk-review-runs'),
  ])
  policies.value = policyRows
  evaluations.value = evaluationRows.filter(row => row.status === 'COMPLETED')
  history.value = riskRows
}

function newPolicy() {
  error.value = ''
  policyForm.value = { code: '', title: '', source: '', effective_from: '', effective_until: '', clauses: [newClause()],
    ...(props.organizationMode ? { category: '' } : {}) }
}

function fromImport(row) {
  newPolicy()
  Object.assign(policyForm.value, { import_id: row.id, source: row.filename, clauses: row.clauses })
}

function savePolicy() {
  return perform(async () => {
    const form = policyForm.value
    await api(policyPath, { ...form, effective_until: form.effective_until || null,
      ...(props.organizationMode ? { category: form.category || null } : {}) })
    policyForm.value = null
    policies.value = await api(policyPath)
  })
}

async function publish(policy) {
  if (policy.import_id) {
    try { await ElMessageBox.confirm('请确认已对照 PDF 原件校对条文和页码。', '发布导入制度', {confirmButtonText:'确认发布', cancelButtonText:'返回'}) }
    catch { return }
  }
  return perform(async () => {
    const published = await api((props.organizationMode ? '/organization' : '') + '/policy-versions/' + policy.id + '/publish', policy.import_id ? {confirmed:true} : null)
    if (!published) return
    policies.value = policies.value.map(row => row.id === policy.id ? published : row)
  })
}

async function chooseEvaluation(id) {
  const requestId = ++selection
  evaluationId.value = id
  contractIds.value = []
  contractGroups.value = []
  loadingContracts.value = !!id
  error.value = ''
  if (!id) return
  try {
    const detail = await api('/evaluation-runs/' + id)
    const groups = await Promise.all(detail.snapshot.candidates.map(async candidate => {
      const files = await api('/quotation-versions/' + candidate.quotation_version_id + '/attachments')
      return { ...candidate, files: files.filter(row => row.purpose !== 'QUOTATION' && ['READY', 'NEEDS_REVIEW'].includes(row.status)) }
    }))
    if (requestId === selection) contractGroups.value = groups
  } catch (cause) {
    if (requestId === selection) error.value = cause.message
  } finally {
    if (requestId === selection) loadingContracts.value = false
  }
}

function toggleStart() {
  showStart.value = !showStart.value
  if (showStart.value && !evaluationId.value && evaluations.value.length) chooseEvaluation(evaluations.value[0].id)
}

async function selectRisk(id) {
  selectedRun.value = id
  if (!id) return
  try {
    const result = await api('/risk-review-runs/' + id)
    if (selectedRun.value === id) run.value = result
  } catch (cause) {
    if (selectedRun.value === id) selectedRun.value = run.value?.id || ''
    throw cause
  }
}

function start() {
  return perform(async () => {
    if (contractIds.value.length > 40) throw new Error('一次最多选择 40 份合同')
    const next = await api(projectPath + '/risk-review-runs', {
      evaluation_run_id: evaluationId.value, attachment_ids: contractIds.value,
      as_of: asOf.value || null, use_model: useModel.value,
    })
    run.value = next
    selectedRun.value = next.id
    showStart.value = false
    history.value = await api(projectPath + '/risk-review-runs')
  })
}

function beginDecision(candidate, finding) {
  error.value = ''
  decisionForm.value = {
    candidate,
    finding,
    verdict: finding.decision?.verdict || 'UNKNOWN',
    note: finding.decision?.note || '',
    evidenceIds: [...(finding.decision?.evidence_ids || [])],
  }
}

function submitDecision() {
  return perform(async () => {
    const form = decisionForm.value
    if (form.verdict !== 'UNKNOWN' && !form.evidenceIds.length) throw new Error('请选择支持该结论的合同证据')
    const saved = await api('/risk-review-runs/' + selectedRun.value + '/decisions', {
      quotation_version_id: form.candidate.quotation_version_id, clause_id: form.finding.clause_id,
      verdict: form.verdict, evidence_ids: form.evidenceIds, note: form.note,
    })
    run.value = { ...run.value, decisions: [...(run.value.decisions || []), saved] }
    decisionForm.value = null
  })
}

async function original(row) {
  error.value = ''
  try {
    await openAttachmentOriginal(row.attachment_id, row.filename, row.media_type, props.accessKey, row.page, row.id)
  } catch (cause) {
    error.value = cause.message
  }
}

async function refresh() {
  if (busy.value || !['QUEUED', 'RUNNING'].includes(run.value?.status)) return
  try {
    const id = run.value.id
    const updated = await api('/risk-review-runs/' + id)
    if (selectedRun.value !== id || !['QUEUED', 'RUNNING'].includes(run.value?.status)) return
    run.value = updated
    if (!['QUEUED', 'RUNNING'].includes(updated.status)) history.value = await api(projectPath + '/risk-review-runs')
  } catch (cause) {
    error.value = cause.message
  }
}

onMounted(async () => {
  timer = setInterval(refresh, 2000)
  await perform(async () => {
    await hydrate()
    if (history.value[0]) await selectRisk(props.initialRunId || history.value[0].id)
  })
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="panel compliance">
    <div class="section-head">
      <h2>{{ organizationMode ? '组织制度库' : '制度与合同风险审查' }}</h2>
      <el-button v-if="buyer && !organizationMode" type="primary" :disabled="busy" @click="toggleStart">发起审查</el-button>
    </div>
    <p v-if="error && !policyForm && !decisionForm" class="error" role="alert">{{ error }}</p>

    <PolicyImports v-if="organizationMode" :access-key="accessKey" @draft="fromImport" />
    <details class="record" :open="organizationMode || !policies.length">
      <summary>{{ organizationMode ? '组织制度' : '项目与适用组织制度' }}（{{ policies.length }} 个版本）</summary>
      <el-button v-if="buyer" class="inline-action" size="small" plain :disabled="busy" @click="newPolicy">录入制度</el-button>
      <p v-if="!policies.length" class="muted">暂无制度。采购人员可以录入正式条文及来源。</p>
      <details v-for="policy in policies" :key="policy.id" class="record">
        <summary>{{ policy.code }} · {{ policy.title }} · V{{ policy.version }} · {{ policy.published_at ? '已发布' : '草稿' }}</summary>
        <p class="muted">{{ policy.scope === 'ORGANIZATION' ? (policy.category || '全部品类') : '项目制度' }} · {{ policy.source }} · {{ policy.effective_from }} 起{{ policy.effective_until ? '，至 ' + policy.effective_until : '' }}</p>
        <div v-for="clause in policy.clauses" :key="clause.id" class="clause-text">
          <strong>{{ clause.number }} {{ clause.title }} · {{ clause.required === false ? '选审' : '必审' }}</strong>
          <el-button v-for="page in sourcePages(clause)" :key="page" link type="primary" @click="openPolicyOriginal(policy, page)">原件第 {{ page }} 页</el-button>
          <p>{{ clause.text }}</p>
        </div>
        <el-button v-if="buyer && !policy.published_at" size="small" :disabled="busy" @click="publish(policy)">发布制度版本</el-button>
      </details>
    </details>

    <form v-if="showStart" class="record settings" @submit.prevent="start">
      <p v-if="!evaluations.length" class="muted">请先完成一次供应商评估。</p>
      <template v-else>
        <label>评估记录
          <select :value="evaluationId" @change="chooseEvaluation($event.target.value)">
            <option v-for="row in evaluations" :key="row.id" :value="row.id">{{ stamp(row.created_at) }} · 需求 V{{ row.requirement_version }}</option>
          </select>
        </label>
        <label>制度适用基准日（留空为当天）
          <el-input v-model="asOf" type="date" />
        </label>
        <p v-if="loadingContracts" class="muted">正在读取已解析附件…</p>
        <p v-else class="muted">勾选要审查的合同附件。缺少合同摘录的供应商将保留待核。</p>
        <fieldset v-for="group in contractGroups" :key="group.quotation_version_id">
          <legend>{{ group.supplier_name }} · 报价 V{{ group.version }}</legend>
          <p v-if="!group.files.length" class="muted">该版本暂无已解析附件。</p>
          <label v-for="file in group.files" :key="file.id" class="checkbox">
            <input v-model="contractIds" type="checkbox" :value="file.id" />{{ file.name }}
          </label>
        </fieldset>
        <label class="checkbox"><input v-model="useModel" type="checkbox" />允许将条文和合同摘录发送给已配置的模型服务</label>
        <div><el-button type="primary" native-type="submit" :loading="busy" :disabled="loadingContracts || !evaluationId">检索并审查</el-button></div>
      </template>
    </form>

    <label v-if="history.length" class="history">审查记录
      <select :value="selectedRun" :disabled="busy" @change="perform(() => selectRisk($event.target.value))">
        <option v-for="entry in history" :key="entry.id" :value="entry.id">{{ stamp(entry.created_at) }} · {{ state[entry.status] }}</option>
      </select>
    </label>
    <p v-else-if="!showStart && !organizationMode" class="empty">暂无合同审查记录</p>
    <div v-if="run" class="run-line">
      <el-tag>{{ state[run.status] }}</el-tag><span>基准日 {{ run.snapshot.as_of }} · {{ run.snapshot.clauses.length }} 条制度</span>
      <span v-if="run.result">{{ retrieval[run.result.retrieval_mode] }}</span>
    </div>
    <p v-if="run?.error" class="error">{{ run.error }}</p>

    <article v-for="candidate in reviewRows" :key="candidate.quotation_version_id" class="record">
      <h3>{{ candidate.supplier_name }} · 报价 V{{ candidate.version }}</h3>
      <p v-if="candidate.modelStatus === 'UNAVAILABLE'" class="muted">模型建议暂不可用，可查看已检索的合同证据。</p>
      <details v-for="finding in candidate.findings" :key="finding.clause_id" class="finding">
        <summary>
          <strong>{{ clauses.get(finding.clause_id).number }} {{ clauses.get(finding.clause_id).title }} · {{ clauses.get(finding.clause_id).required === false ? '选审' : '必审' }}</strong>
          <el-tag :type="finding.decision?.verdict === 'RISK' ? 'danger' : finding.decision?.verdict === 'NO_ISSUE' ? 'success' : 'warning'">
            {{ verdicts[finding.decision?.verdict || finding.status] }}
          </el-tag>
        </summary>
        <p class="muted">{{ clauses.get(finding.clause_id).policy_title }} V{{ clauses.get(finding.clause_id).policy_version }} · {{ clauses.get(finding.clause_id).source }}</p>
        <div v-if="clauses.get(finding.clause_id).import_id">
          <div v-for="page in sourcePages(clauses.get(finding.clause_id))" :key="page">
            <el-button v-if="buyer" link type="primary" @click="openPolicyOriginal(clauses.get(finding.clause_id), page)">制度原件第 {{ page }} 页</el-button>
            <span v-else class="muted">制度原件第 {{ page }} 页</span>
          </div>
        </div>
        <p class="excerpt">{{ clauses.get(finding.clause_id).text }}</p>
        <p v-if="!finding.decision" class="muted">{{ reasons[finding.reason] }}</p>
        <p v-if="finding.suggestion" class="excerpt">模型提示 · {{ finding.suggestion.summary }}</p>
        <div v-for="excerpt in finding.excerpts" :key="excerpt.id" class="excerpt">
          <el-button link type="primary" @click="original(excerpt)">{{ excerpt.filename }} · {{ locator(excerpt) }}</el-button>
          <p>{{ excerpt.text }}</p>
        </div>
        <details v-if="finding.audit.length" class="audit">
          <summary>人工复核记录（{{ finding.audit.length }}）</summary>
          <div v-for="entry in [...finding.audit].reverse()" :key="entry.id" class="excerpt">
            <p>{{ verdicts[entry.verdict] }} · {{ entry.reviewed_by }} · {{ stamp(entry.reviewed_at) }}</p>
            <p>{{ entry.note }}</p>
            <template v-for="evidenceId in entry.evidence_ids" :key="evidenceId">
              <el-button v-if="candidate.evidence.find(item => item.id === evidenceId)" link type="primary"
                @click="original(candidate.evidence.find(item => item.id === evidenceId))">
                {{ locator(candidate.evidence.find(item => item.id === evidenceId)) }}
              </el-button>
            </template>
          </div>
        </details>
        <el-button v-if="buyer" size="small" plain :disabled="busy" @click="beginDecision(candidate, finding)">人工复核</el-button>
      </details>
    </article>

    <el-dialog :model-value="!!policyForm" title="录入制度草稿" width="min(720px, 94vw)"
      :show-close="!busy" :close-on-click-modal="false" @update:model-value="open => { if (!open && !busy) policyForm = null }">
      <form v-if="policyForm" class="settings" @submit.prevent="savePolicy">
        <label>制度编号<el-input v-model="policyForm.code" required maxlength="40" /></label>
        <label>制度名称<el-input v-model="policyForm.title" required maxlength="120" /></label>
        <label v-if="organizationMode">适用品类（留空适用全部）<el-input v-model="policyForm.category" maxlength="80" /></label>
        <label>原文件名称及出处<el-input v-model="policyForm.source" required maxlength="300" /></label>
        <div class="date-grid">
          <label>生效日<el-input v-model="policyForm.effective_from" type="date" required /></label>
          <label>失效日（可选）<el-input v-model="policyForm.effective_until" type="date" /></label>
        </div>
        <fieldset v-for="(clause, index) in policyForm.clauses" :key="index" class="settings">
          <legend>条文 {{ index + 1 }}</legend>
          <label>原条文编号<el-input v-model="clause.number" required maxlength="40" /></label>
          <label>条文主题<el-input v-model="clause.title" required maxlength="100" /></label>
          <label class="checkbox"><input v-model="clause.required" type="checkbox" /> 必审条款</label>
          <label>原条文内容<el-input v-model="clause.text" type="textarea" required maxlength="2500" /></label>
          <div v-if="policyForm.clauses.length > 1"><el-button text type="danger" @click="policyForm.clauses.splice(index, 1)">移除此条</el-button></div>
        </fieldset>
        <div v-if="!policyForm.import_id"><el-button plain :disabled="policyForm.clauses.length >= 25" @click="policyForm.clauses.push(newClause())">添加条文</el-button></div>
        <p v-if="error" class="error">{{ error }}</p>
        <div class="dialog-actions"><el-button type="primary" native-type="submit" :loading="busy">保存草稿</el-button></div>
      </form>
    </el-dialog>

    <el-dialog :model-value="!!decisionForm" title="复核合同风险" width="min(680px, 94vw)"
      :show-close="!busy" :close-on-click-modal="false" @update:model-value="open => { if (!open && !busy) decisionForm = null }">
      <form v-if="decisionForm" class="settings" @submit.prevent="submitDecision">
        <p class="muted">{{ decisionForm.candidate.supplier_name }} · {{ clauses.get(decisionForm.finding.clause_id).title }}</p>
        <label>核验结论<select v-model="decisionForm.verdict">
          <option v-for="(label, value) in verdicts" :key="value" :value="value">{{ label }}</option>
        </select></label>
        <label>合同证据（最多 5 条）
          <el-select v-model="decisionForm.evidenceIds" multiple filterable :multiple-limit="5" placeholder="请选择摘录">
            <el-option v-for="row in decisionForm.candidate.evidence" :key="row.id" :value="row.id"
              :label="`${row.filename} · ${locator(row)} · ${row.text.slice(0, 45)}`" />
          </el-select>
        </label>
        <div v-for="row in decisionForm.candidate.evidence.filter(item => decisionForm.evidenceIds.includes(item.id))" :key="row.id" class="excerpt">
          <el-button link type="primary" @click="original(row)">{{ row.filename }} · {{ locator(row) }}</el-button>
          <p>{{ row.text }}</p>
        </div>
        <label>核验说明<el-input v-model="decisionForm.note" type="textarea" required maxlength="500" /></label>
        <p v-if="error" class="error">{{ error }}</p>
        <div class="dialog-actions"><el-button type="primary" native-type="submit" :loading="busy">保存复核</el-button></div>
      </form>
    </el-dialog>
  </section>
</template>

<style scoped>
.compliance { display: grid; gap: 10px; }
.compliance .record { margin-top: 0; }
summary { cursor: pointer; padding: 4px 0; overflow-wrap: anywhere; }
.settings { display: grid; gap: 10px; }
.settings label:not(.checkbox), .history { display: grid; gap: 5px; font-size: 14px; }
.checkbox { display: flex; align-items: center; gap: 6px; overflow-wrap: anywhere; font-size: 14px; }
select { min-width: 0; width: 100%; min-height: 32px; padding: 4px 8px; background: #fff; color: #152439; border: 1px solid #d6deeb; border-radius: 5px; }
fieldset { min-width: 0; border: 1px solid #e4eaf2; border-radius: 8px; padding: 10px; }
.muted, .inline-action, .audit { margin: 8px 0; }
.clause-text, .finding { border-top: 1px solid #e4eaf2; margin-top: 9px; padding-top: 8px; }
.finding summary strong { margin-right: 9px; }
.excerpt, .clause-text p { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 13px; }
.excerpt { background: #f5f7fa; padding: 8px; margin: 6px 0; border-radius: 5px; }
.run-line { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; color: #5d6e83; font-size: 13px; }
.date-grid { display: flex; flex-wrap: wrap; gap: 10px; }
</style>
