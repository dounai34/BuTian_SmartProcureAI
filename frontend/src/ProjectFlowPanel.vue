<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { request } from './api'

const props = defineProps({ project: Object, accessKey: String, buyer: Boolean, canApprove: Boolean })
const emit = defineEmits(['open'])
const flow = ref(null)
const initialized = ref(false)
const history = ref([])
const showHistory = ref(false)
const error = ref('')
const busy = ref(false)
const form = ref(null)
const contracts = ref([])
const rules = ref([])
const root = '/projects/' + props.project.id
const stages = [
  { label: '需求与报价', tab: 'requirements', values: ['QUEUED', 'PREPARE'] },
  { label: '供应商评估', tab: 'evaluation', values: ['EVALUATING', 'EVALUATION_REVIEW', 'EVALUATION_FAILED', 'STALE'] },
  { label: '制度与合同', tab: 'compliance', values: ['CONTRACT_SELECTION', 'RISK_RUNNING', 'RISK_REVIEW', 'RISK_FAILED'] },
  { label: '人工审批', tab: 'approval', values: ['APPROVAL_READY', 'APPROVAL', 'RETURNED', 'REJECTED'] },
  { label: '报告归档', tab: 'approval', values: ['REPORT', 'COMPLETED'] },
]
const labels = {
  QUEUED: '等待检查', PREPARE: '准备材料', EVALUATING: '评估进行中', EVALUATION_REVIEW: '等待核验',
  CONTRACT_SELECTION: '等待合同', RISK_RUNNING: '审查进行中', RISK_REVIEW: '等待条文复核',
  APPROVAL_READY: '可人工送审', APPROVAL: '等待审批', REPORT: '报告归档中', COMPLETED: '已完成',
  REJECTED: '已驳回', RETURNED: '已退回', STALE: '输入已更新', ACCESS_BLOCKED: '等待接管',
  EVALUATION_FAILED: '评估失败', RISK_FAILED: '审查失败',
}
const position = computed(() => flow.value ? Math.max(0, stages.findIndex(item => item.values.includes(flow.value.stage))) : 0)
const tagType = computed(() => ['COMPLETED', 'APPROVAL_READY'].includes(flow.value?.stage) ? 'success'
  : ['REJECTED', 'EVALUATION_FAILED', 'RISK_FAILED'].includes(flow.value?.stage) ? 'danger' : 'warning')
const convenience = computed(() => props.project.requirements.find(row => row.published_at)?.constraints)
const quoteVersions = computed(() => props.project.quotations.filter(row => !row.voided_at)
  .map(row => ({ name: row.supplier_name, version: row.versions.at(-1) })))
let timer
let reading = false

async function refresh() {
  if (reading) return
  reading = true
  try {
    flow.value = await request(root + '/workflow', props.accessKey)
    initialized.value = true
    if (!form.value) error.value = ''
  } catch (cause) { error.value = cause.message }
  finally { reading = false }
}

async function configure() {
  busy.value = true
  error.value = ''
  try {
    const [available, ...documents] = await Promise.all([
      request(root + '/rule-sets', props.accessKey),
      ...quoteVersions.value.map(({version}) => request('/quotation-versions/' + version.id + '/attachments', props.accessKey)),
    ])
    rules.value = available
    contracts.value = documents.flatMap((rows, index) => rows
      .filter(row => row.purpose !== 'QUOTATION' && ['READY', 'NEEDS_REVIEW'].includes(row.status))
      .map(row => ({ id: row.id, name: quoteVersions.value[index].name + ' / ' + row.name })))
    const previous = flow.value?.settings
    form.value = {
      restart: !flow.value ? 'current' : ['STALE', 'EVALUATION_FAILED', 'COMPLETED'].includes(flow.value.stage) ? 'evaluation'
        : ['RISK_FAILED', 'RETURNED', 'REJECTED'].includes(flow.value.stage) ? 'risk' : 'current',
      evaluation: previous?.evaluation ? { ...previous.evaluation } :
        { tax_included: convenience.value?.max_budget != null ? convenience.value.tax_included : true, rule_set_id: null, suggest_with_model: false },
      risk_use_model: previous?.risk_use_model ?? false,
      attachment_ids: (previous?.attachment_ids || []).filter(id => contracts.value.some(row => row.id === id)),
    }
  } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

async function save() {
  busy.value = true
  error.value = ''
  try {
    flow.value = await request(root + '/workflow', props.accessKey, form.value)
    form.value = null
    if (showHistory.value) await loadHistory()
  } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

async function loadHistory() {
  try { history.value = await request(root + '/workflow/history', props.accessKey) }
  catch (cause) { error.value = cause.message }
}

function toggleHistory() {
  showHistory.value = !showHistory.value
  if (showHistory.value) loadHistory()
}

function open(tab, revision = flow.value) {
  const id = { evaluation: revision?.evaluation_run_id, compliance: revision?.risk_run_id,
    approval: revision?.approval_task_id }[tab]
  emit('open', { tab, id, evaluationId: revision?.evaluation_run_id, riskId: revision?.risk_run_id })
}

onMounted(() => { refresh(); timer = setInterval(refresh, 4000) })
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="panel flow-panel">
    <div class="section-head">
      <div class="heading-stack"><h2>采购流程</h2><p class="muted">查看当前进度，进入需要人工处理的环节。</p></div>
      <el-button v-if="buyer" type="primary" :loading="busy" :disabled="!initialized || ['APPROVAL', 'REPORT'].includes(flow?.stage)" @click="configure">
        {{ flow ? '流程配置与续跑' : '启动流程' }}
      </el-button>
    </div>
    <p v-if="error && !form" class="error" role="alert">{{ error }}</p>
    <div class="flow-progress">
      <div v-for="(step, index) in stages" :key="step.label" class="flow-step"
        :class="{ active: flow && position === index, done: flow && (position > index || flow.stage === 'COMPLETED') }">
        <span class="flow-dot" aria-hidden="true">{{ flow && (position > index || flow.stage === 'COMPLETED') ? '✓' : '' }}</span>
        <button type="button" :aria-current="flow && position === index ? 'step' : undefined" :disabled="step.tab === 'approval' && !canApprove" @click="open(step.tab)">{{ step.label }}</button>
      </div>
    </div>
    <div v-if="initialized" class="flow-status">
      <span class="status-light" :class="flow ? tagType : 'info'" aria-hidden="true"></span>
      <div>
        <strong>{{ flow ? labels[flow.stage] : '尚未启动' }}</strong>
        <p class="muted">{{ flow?.note || '发布需求、登记报价并完成附件解析后，流程会自动发起评估。' }}</p>
      </div>
      <el-button v-if="flow && (stages[position].tab !== 'approval' || canApprove)" link type="primary" @click="open(stages[position].tab)">查看当前环节</el-button>
    </div>
    <el-button v-if="flow" link type="primary" @click="toggleHistory">{{ showHistory ? '收起流程历史' : '流程历史' }}</el-button>
    <div v-if="showHistory">
      <p v-if="!history.length" class="muted">暂无归档的流程版本</p>
      <article v-for="row in history" :key="row.id" class="record">
        <strong>{{ labels[row.snapshot.stage] }}</strong>
        <p class="muted">{{ row.snapshot.note }} · {{ new Date(row.archived_at).toLocaleString('zh-CN') }} · {{ row.archived_by }}</p>
        <el-button v-if="row.snapshot.evaluation_run_id" link @click="open('evaluation', row.snapshot)">评估记录</el-button>
        <el-button v-if="row.snapshot.risk_run_id" link @click="open('compliance', row.snapshot)">合同审查</el-button>
        <el-button v-if="canApprove && row.snapshot.approval_task_id" link @click="open('approval', row.snapshot)">审批记录</el-button>
      </article>
    </div>
  </section>

  <el-dialog :model-value="!!form" title="流程配置与续跑" width="min(600px, 94vw)" @update:model-value="ok => { if (!ok && !busy) form = null }">
    <el-form v-if="form" label-position="top" @submit.prevent="save">
      <el-form-item v-if="flow" label="续跑阶段">
        <el-select v-model="form.restart">
          <el-option value="current" label="从当前进度继续" />
          <el-option value="evaluation" label="重新评估并建立新快照" />
          <el-option value="risk" label="保留评估，重新审查合同" />
        </el-select>
      </el-form-item>
      <el-form-item label="评估规则">
        <el-select v-model="form.evaluation.rule_set_id" placeholder="使用默认权重" clearable>
          <el-option v-for="row in rules" :key="row.id" :value="row.id" :label="row.name + ' V' + row.version" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="!form.evaluation.rule_set_id" label="价格比较口径">
        <el-switch v-model="form.evaluation.tax_included" active-text="含税" inactive-text="未税" />
      </el-form-item>
      <el-form-item label="合同附件">
        <el-select v-model="form.attachment_ids" multiple filterable placeholder="可在评估后补选合同" style="width: 100%">
          <el-option v-for="row in contracts" :key="row.id" :value="row.id" :label="row.name" />
        </el-select>
      </el-form-item>
      <label class="flow-consent"><input v-model="form.evaluation.suggest_with_model" type="checkbox" /> 允许将需求与报价摘录发送给模型生成核验提示</label>
      <label class="flow-consent"><input v-model="form.risk_use_model" type="checkbox" /> 允许将合同与制度摘录发送给已配置的模型服务</label>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <div class="dialog-actions"><el-button :disabled="busy" @click="form=null">取消</el-button><el-button type="primary" native-type="submit" :loading="busy">保存并继续</el-button></div>
    </el-form>
  </el-dialog>
</template>
