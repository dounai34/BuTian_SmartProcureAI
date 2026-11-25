<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { request } from './api'
import { openAttachmentOriginal, openOriginal } from './attachmentSource'
import { fulfillmentKinds } from './fulfillmentKinds'

const props = defineProps({
  project: { type: Object, required: true },
  accessKey: { type: String, required: true },
  buyer: Boolean,
  initialRunId: String,
})
const history = ref([])
const selectedId = ref('')
const run = ref(null)
const error = ref('')
const reviewError = ref('')
const busy = ref(false)
const showSettings = ref(false)
const review = ref(null)
const weights = ref({ price: 50, delivery: 30, technical: 20 })
const budget = props.project.requirements.find(version => version.published_at)?.constraints
const tieBreaker = ref('SHARED')
const taxIncluded = ref(budget?.max_budget != null ? budget.tax_included : true)
const useModel = ref(false)
const ruleId = ref('')
const rules = ref([])
let timer

const statusNames = { QUEUED: '等待计算', RUNNING: '正在计算', COMPLETED: '已完成', FAILED: '计算失败' }
const eligibilityNames = { ELIGIBLE: '准入合格', PENDING_REVIEW: '待核', INELIGIBLE: '不合格' }
const verdictNames = { PASS: '通过', FAIL: '不通过', UNKNOWN: '待核' }
const criterionReasons = { MISSING_MEASUREMENT_EVIDENCE: '缺少实测值或证据', UNIT_MISMATCH: '单位不一致', INVALID_MEASUREMENT: '数值无效', OUTSIDE_CRITERION: '证据值未达到规格门槛', REVIEW_PENDING: '待采购员确认' }
const tieNames = { SHARED: '保留并列', PRICE: '同分时低价优先', DELIVERY: '同分时短交期优先' }
const factorNames = { price: '价格', delivery: '交期', technical: '需求匹配' }
const scoringReasons = {
  BLOCKED: '准入条件未全部通过，暂停计分',
  TAX_BASIS_MISMATCH: '报价税口径与本次基准不一致，暂缓排名',
  TECHNICAL_PENDING: '仍有需求项待核，暂缓排名',
}

const canStart = computed(() =>
  props.project.requirements.some(version => version.published_at) && props.project.quotations.some(quote => !quote.voided_at),
)
const isPending = computed(() => ['QUEUED', 'RUNNING'].includes(run.value?.status))
const items = computed(() => Object.fromEntries((run.value?.snapshot.items || []).map(item => [item.id, item])))
const results = computed(() => {
  const snapshots = new Map((run.value?.snapshot.candidates || []).map(row => [row.quotation_version_id, row]))
  return (run.value?.result?.candidates || []).map(row => ({
    ...row, source: snapshots.get(row.quotation_version_id),
  })).sort((left, right) => (left.rank ?? Infinity) - (right.rank ?? Infinity))
})
const reviewEvidence = computed(() => {
  if (!review.value) return []
  const suggested = new Set(review.value.suggestedIds)
  return [...review.value.evidence].sort((left, right) => Number(suggested.has(right.id)) - Number(suggested.has(left.id)))
})
const path = computed(() => '/projects/' + props.project.id + '/evaluation-runs')

function api(url, body) {
  return request(url, props.accessKey, body)
}

async function loadHistory() {
  history.value = await api(path.value)
}

async function selectRun(id) {
  selectedId.value = id
  run.value = null
  if (!id) return
  const detail = await api('/evaluation-runs/' + id)
  if (selectedId.value === id) run.value = detail
}

function selectFromHistory(event) {
  error.value = ''
  selectRun(event.target.value).catch(cause => { error.value = cause.message })
}

async function refreshRun() {
  if (!isPending.value || busy.value) return
  const id = selectedId.value
  try {
    const detail = await api('/evaluation-runs/' + id)
    if (selectedId.value !== id) return
    run.value = detail
    if (!isPending.value) await loadHistory()
  } catch (cause) {
    error.value = cause.message
  }
}

async function toggleSettings() {
  showSettings.value = !showSettings.value
  if (!showSettings.value) return
  try {
    rules.value = await api('/projects/' + props.project.id + '/rule-sets')
    if (!rules.value.some(row => row.id === ruleId.value)) ruleId.value = ''
  } catch (cause) { error.value = cause.message }
}

async function start() {
  if (busy.value) return
  error.value = ''
  busy.value = true
  try {
    const next = await api(path.value, {
      weights: Object.fromEntries(Object.entries(weights.value).map(([key, value]) => [key, Number(value)])),
      tax_included: taxIncluded.value,
      tie_breaker: tieBreaker.value,
      rule_set_id: ruleId.value || null,
      suggest_with_model: useModel.value,
    })
    run.value = next
    selectedId.value = next.id
    showSettings.value = false
    await loadHistory()
  } catch (cause) {
    error.value = cause.message
  } finally {
    busy.value = false
  }
}

function beginReview(candidate, finding) {
  reviewError.value = ''
  review.value = {
    candidateId: candidate.quotation_version_id,
    supplier: candidate.source.supplier_name,
    item: items.value[finding.item_id],
    verdict: finding.review?.verdict || finding.verdict,
    actualValue: finding.review?.actual_value || '',
    actualUnit: finding.review?.actual_unit || '',
    note: finding.review?.note || '',
    evidenceIds: [...(finding.review?.evidence_ids || [])],
    suggestedIds: finding.suggested_evidence_ids,
    evidence: candidate.source.evidence,
  }
}

async function saveReview() {
  if (busy.value || !review.value) return
  const current = review.value
  if (!current.note.trim() || (current.verdict !== 'UNKNOWN' && !current.evidenceIds.length)) {
    reviewError.value = '请填写核验说明。选择通过或不通过时，请同时选择原文证据。'
    return
  }
  reviewError.value = ''
  busy.value = true
  try {
    const next = await api('/evaluation-runs/' + run.value.id + '/reviews', { findings: [{
      quotation_version_id: current.candidateId, requirement_item_id: current.item.id,
      verdict: current.verdict, evidence_ids: current.evidenceIds, note: current.note,
      actual_value: current.actualValue.trim() || null, actual_unit: current.actualUnit.trim() || null,
    }] })
    review.value = null
    selectedId.value = next.id
    run.value = next
    await loadHistory()
  } catch (cause) {
    if (review.value) reviewError.value = cause.message
    else error.value = cause.message
  } finally {
    busy.value = false
  }
}

function locator(evidence) {
  return evidence.page ? '第 ' + evidence.page + ' 页' : evidence.sheet + '!' + evidence.cell
}

async function viewEvidence(evidence) {
  try {
    await openAttachmentOriginal(evidence.attachment_id, evidence.filename, evidence.media_type, props.accessKey, evidence.page, evidence.id)
  } catch (cause) {
    reviewError.value = cause.message
  }
}

async function openFulfillment(entry) {
  try {
    await openOriginal('/api/v1/evaluation-runs/' + run.value.id + '/fulfillment/' + entry.id + '/original',
      entry.document.filename, 'application/pdf', props.accessKey)
  } catch (cause) { error.value = cause.message }
}

const percentage = value => value == null ? '待核' : value + '%'
const displayedTime = value => new Date(value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z').toLocaleString()

onMounted(async () => {
  timer = setInterval(refreshRun, 2000)
  try {
    await loadHistory()
    if (history.value.length) await selectRun(props.initialRunId || history.value[0].id)
  } catch (cause) {
    error.value = cause.message
  }
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="panel">
    <div class="section-head">
      <h2>供应商评估</h2>
      <el-button v-if="buyer" type="primary" :disabled="busy || !canStart" @click="toggleSettings">发起评估</el-button>
    </div>
    <p v-if="buyer && !canStart" class="muted lead">请先发布采购需求，并登记至少一家供应商的报价。</p>

    <form v-if="showSettings" class="record settings" @submit.prevent="start">
      <p class="muted">使用最新已发布需求，以及每家供应商的最新报价。新评估会保留独立记录。</p>
      <label>规则集<select v-model="ruleId"><option value="">本次手动设置</option>
        <option v-for="row in rules" :key="row.id" :value="row.id">{{ row.name }} V{{ row.version }}</option>
      </select></label>
      <div v-if="!ruleId" class="settings-grid">
        <label v-for="(label, key) in factorNames" :key="key">{{ label }}权重（%）
          <el-input v-model="weights[key]" type="number" min="0" max="100" step="1" required />
        </label>
        <label>同分排序
          <select v-model="tieBreaker"><option v-for="(label, key) in tieNames" :key="key" :value="key">{{ label }}</option></select>
        </label>
        <label>价格比较口径
          <select v-model="taxIncluded"><option :value="true">含税</option><option :value="false">未税</option></select>
        </label>
      </div>
      <label class="checkbox"><input v-model="useModel" type="checkbox" />允许将证据摘录发送给配置的模型，以推荐证据</label>
      <el-button type="primary" native-type="submit" :loading="busy">开始计算</el-button>
    </form>

    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <label v-if="history.length" class="history">评估记录
      <select :value="selectedId" :disabled="busy" @change="selectFromHistory">
        <option v-for="entry in history" :key="entry.id" :value="entry.id">
          {{ displayedTime(entry.created_at) }} · 需求 V{{ entry.requirement_version }} · {{ statusNames[entry.status] }}
        </option>
      </select>
    </label>
    <p v-else-if="!showSettings" class="empty">暂无供应商评估记录</p>

    <template v-if="run">
      <div class="run-info">
        <el-tag :type="run.status === 'FAILED' ? 'danger' : run.status === 'COMPLETED' ? 'success' : 'info'">{{ statusNames[run.status] }}</el-tag>
        <span>需求 V{{ run.requirement_version }} · {{ run.candidate_count }} 家供应商</span>
        <span>规则 {{ run.snapshot.rule_set ? run.snapshot.rule_set.name + ' V' + run.snapshot.rule_set.version : run.snapshot.rule_version }}</span>
        <span>比较口径 {{ run.snapshot.tax_included ? '含税' : '未税' }}</span>
        <span v-for="(weight, key) in run.snapshot.weights" :key="key">{{ factorNames[key] }} {{ weight }}%</span>
      </div>
      <p v-if="run.error" class="error">{{ run.error }}</p>
      <p v-if="run.result?.baselines" class="muted lead">
        同组基准
        <span v-if="run.result.baselines.price !== null">最低报价 ¥{{ run.result.baselines.price }}</span>
        <span v-if="run.result.baselines.delivery !== null"> · 最短交期 {{ run.result.baselines.delivery }} 天</span>
      </p>
    </template>

    <article v-for="candidate in results" :key="candidate.quotation_version_id" class="record evaluation-card">
      <div class="section-head">
        <div class="record-title">
          <h3>{{ candidate.source.supplier_name }} · 报价 V{{ candidate.source.version }}</h3>
          <el-tag :type="candidate.eligibility === 'ELIGIBLE' ? 'success' : candidate.eligibility === 'INELIGIBLE' ? 'danger' : 'warning'">
            {{ eligibilityNames[candidate.eligibility] }}
          </el-tag>
        </div>
        <div v-if="candidate.rank" class="score"><span>第 {{ candidate.rank }} 名</span><strong>{{ candidate.score }}</strong> 分</div>
      </div>
      <p class="muted">报价 ¥{{ candidate.source.amount }}（{{ candidate.source.tax_included ? '含税' : '未税' }}） · 交期 {{ candidate.source.delivery_days }} 天</p>
      <p v-if="candidate.rank" class="muted">
        <span v-for="(value, key) in candidate.components" :key="key" class="component">{{ factorNames[key] }} {{ value }} 分</span>
      </p>
      <p v-else class="muted">{{ scoringReasons[candidate.scoring_status] }}</p>
      <p v-if="!candidate.source.evidence.length" class="muted">该报价版本暂无可核验证据。补充附件并完成解析后，可重新发起评估。</p>
      <p v-if="candidate.source.evidence_truncated" class="muted">本次评估收录最新附件的前 120 条证据。</p>
      <p v-if="candidate.matching.status === 'UNAVAILABLE'" class="muted">模型建议暂不可用，可继续人工核验。</p>
      <div v-for="row in candidate.constraint_findings || []" :key="row.code" class="finding">
        <div>
          <strong>{{ row.code === 'MAX_BUDGET' ? '预算上限' : '交期上限' }}</strong>
          <p class="muted" v-if="row.reason === 'TAX_BASIS_MISMATCH'">报价与预算税口径不一致</p>
          <p class="muted" v-else>报价 {{ row.actual }} · 上限 {{ row.limit }} {{ row.code === 'MAX_BUDGET' ? '元' : '天' }}</p>
        </div>
        <el-tag effect="plain" :type="row.verdict === 'FAIL' ? 'danger' : row.verdict === 'PASS' ? 'success' : 'warning'">{{ verdictNames[row.verdict] }}</el-tag>
      </div>
      <details v-if="candidate.source.fulfillment?.length" class="finding">
        <summary>历史履约证据（{{ candidate.source.fulfillment.length }}）</summary>
        <div v-if="candidate.source.fulfillment_metrics" class="performance-summary">
          <span>迟交率 <strong>{{ percentage(candidate.source.fulfillment_metrics.late_rate) }}</strong> · {{ candidate.source.fulfillment_metrics.late }}/{{ candidate.source.fulfillment_metrics.delivery_total }}</span>
          <span>验收通过率 <strong>{{ percentage(candidate.source.fulfillment_metrics.acceptance_rate) }}</strong> · {{ candidate.source.fulfillment_metrics.accepted }}/{{ candidate.source.fulfillment_metrics.acceptance_total }}</span>
          <span>违约 <strong>{{ candidate.source.fulfillment_metrics.breaches }}</strong> 条</span>
          <el-tag v-for="risk in candidate.source.fulfillment_metrics.risks" :key="risk.kind" type="warning" effect="plain">
            {{ fulfillmentKinds[risk.kind] }} · {{ risk.record_ids.length }} 条
          </el-tag>
        </div>
        <p v-for="entry in candidate.source.fulfillment" :key="entry.id" class="muted">
          {{ entry.occurred_on }} · {{ fulfillmentKinds[entry.kind] }} · {{ entry.reference }} · {{ entry.source }}<span v-if="entry.notes"> · {{ entry.notes }}</span>
          <el-button v-if="entry.document" link type="primary" @click="openFulfillment(entry)">查看履约原件</el-button>
        </p>
      </details>
      <details v-for="row in candidate.qualification_findings || []" :key="row.name" class="finding">
        <summary>必备资质 · {{ row.name }} · {{ verdictNames[row.verdict] }}</summary>
        <p v-if="!row.certificates.length" class="muted">{{ row.reason === 'UNLINKED' ? '报价尚未关联供应商档案' : '资质档案缺少对应证书' }}</p>
        <p v-if="row.reason === 'MISSING_ORIGINAL'" class="muted">待补续期原件</p>
        <p v-for="cert in row.certificates" :key="cert.id" class="muted">{{ cert.number }} · {{ cert.issuer }} · {{ cert.valid_from }} 至 {{ cert.valid_until || '日期待核' }} · {{ cert.source }}</p>
      </details>
      <div v-for="finding in candidate.findings" :key="finding.item_id" class="finding">
        <div>
          <h3>{{ items[finding.item_id].title }} <small>{{ items[finding.item_id].required ? '强制' : '可选' }}</small></h3>
          <p>{{ items[finding.item_id].specification }} · {{ items[finding.item_id].quantity }} {{ items[finding.item_id].unit }}</p>
          <p v-if="finding.criterion_reason" class="muted">{{ criterionReasons[finding.criterion_reason] }}</p>
          <p v-if="finding.review" class="muted">{{ finding.review.note }} · {{ displayedTime(finding.review.reviewed_at) }}</p>
          <p v-if="finding.suggested_evidence_ids.length" class="muted">模型推荐 {{ finding.suggested_evidence_ids.length }} 条证据</p>
        </div>
        <div class="finding-actions">
          <el-tag effect="plain" :type="finding.verdict === 'PASS' ? 'success' : finding.verdict === 'FAIL' ? 'danger' : 'info'">
            {{ verdictNames[finding.verdict] }}
          </el-tag>
          <el-button v-if="buyer" size="small" plain @click="beginReview(candidate, finding)">核验证据</el-button>
        </div>
      </div>
    </article>

    <el-dialog :model-value="!!review" width="min(720px, 94vw)"
      :title="review ? review.supplier + ' · ' + review.item.title : '核验证据'"
      :show-close="!busy" :close-on-click-modal="!busy" :close-on-press-escape="!busy"
      @update:model-value="open => { if (!open) review = null }">
      <form v-if="review" class="review-form" @submit.prevent="saveReview">
        <label>核验结论
          <select v-model="review.verdict">
            <option value="UNKNOWN">待核</option><option value="PASS">通过</option><option value="FAIL">不通过</option>
          </select>
        </label>
        <template v-if="review.item.technical_criterion">
          <p class="muted">规格要求 {{ { EQUAL: '等于', MIN: '至少', MAX: '至多', RANGE: '范围' }[review.item.technical_criterion.operator] }}
            {{ [review.item.technical_criterion.value, review.item.technical_criterion.minimum, review.item.technical_criterion.maximum].filter(value => value != null).join(' ～ ') }}
            {{ review.item.technical_criterion.unit }}</p>
          <label>证据中的规格值 <el-input v-model="review.actualValue" maxlength="120" /></label>
          <label>证据中的单位 <el-input v-model="review.actualUnit" maxlength="24" /></label>
        </template>
        <p v-if="!reviewEvidence.length" class="muted">暂无证据，可保存为「待核」。</p>
        <div v-else class="evidence-options" aria-label="可引用证据">
          <div v-for="evidence in reviewEvidence" :key="evidence.id" class="evidence-option">
            <label class="checkbox">
              <input v-model="review.evidenceIds" type="checkbox" :value="evidence.id"
                :disabled="review.evidenceIds.length >= 8 && !review.evidenceIds.includes(evidence.id)" />
              {{ evidence.filename }} · {{ locator(evidence) }}
            </label>
            <el-tag v-if="review.suggestedIds.includes(evidence.id)" effect="plain" size="small">模型推荐</el-tag>
            <el-button link type="primary" @click="viewEvidence(evidence)">查看原件</el-button>
            <p>{{ evidence.text }}</p>
          </div>
        </div>
        <label>核验说明
          <el-input v-model="review.note" type="textarea" maxlength="500" required />
        </label>
        <p v-if="reviewError" class="error" role="alert">{{ reviewError }}</p>
        <div class="dialog-actions"><el-button native-type="submit" type="primary" :loading="busy">保存并重新评估</el-button></div>
      </form>
    </el-dialog>
  </section>
</template>

<style scoped>
.lead, .history, .run-info { margin-top: 12px; }
.settings, .review-form { display: grid; gap: 12px; }
.settings-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 10px; }
.settings-grid label, .review-form > label, .history { display: grid; gap: 5px; font-size: 14px; }
select { min-width: 0; min-height: 32px; padding: 4px 8px; background: #fff; color: #152439; border: 1px solid #d6deeb; border-radius: 5px; }
.checkbox { display: flex; align-items: center; gap: 6px; font-size: 14px; }
.run-info { display: flex; align-items: center; flex-wrap: wrap; gap: 9px 14px; color: #5d6e83; font-size: 13px; }
.score { color: #225abe; text-align: right; }
.score span { display: block; font-size: 12px; }
.score strong { font-size: 22px; }
.component { margin-right: 10px; }
.finding { display: flex; justify-content: space-between; align-items: start; gap: 10px; padding: 11px 0; border-top: 1px solid #e4eaf2; }
.finding h3 small { color: #5d6e83; font-size: 12px; font-weight: 400; }
.finding p { margin-top: 4px; font-size: 13px; overflow-wrap: anywhere; }
.finding-actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
.evidence-options { display: grid; gap: 8px; max-height: 280px; overflow: auto; }
.evidence-option { padding: 8px; border: 1px solid #e4eaf2; border-radius: 8px; overflow-wrap: anywhere; }
.evidence-option p { margin-top: 5px; white-space: pre-wrap; font-size: 13px; }
</style>
