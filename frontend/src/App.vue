<script setup>
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { request } from './api'
import AttachmentPanel from './AttachmentPanel.vue'
import { ArrowRight, Box, Collection, FolderOpened, Plus, Search } from '@element-plus/icons-vue'
import { openOriginal } from './attachmentSource'

const RuleSetPanel = defineAsyncComponent(() => import('./RuleSetPanel.vue'))
const ApprovalPanel = defineAsyncComponent(() => import('./ApprovalPanel.vue'))
const AuditPanel = defineAsyncComponent(() => import('./AuditPanel.vue'))
const CompliancePanel = defineAsyncComponent(() => import('./CompliancePanel.vue'))
const EvaluationPanel = defineAsyncComponent(() => import('./EvaluationPanel.vue'))
const RequirementImports = defineAsyncComponent(() => import('./RequirementImports.vue'))
const ProjectGaps = defineAsyncComponent(() => import('./ProjectGaps.vue'))
const ProjectFlowPanel = defineAsyncComponent(() => import('./ProjectFlowPanel.vue'))
const SupplierDirectory = defineAsyncComponent(() => import('./SupplierDirectory.vue'))
const AdminPanel = defineAsyncComponent(() => import('./AdminPanel.vue'))
const QuotationComparison = defineAsyncComponent(() => import('./QuotationComparison.vue'))
const ProjectAccessPanel = defineAsyncComponent(() => import('./ProjectAccessPanel.vue'))

const key = ref('')
const actor = ref(null)
const inbox = ref(null)
const showInbox = ref(false)
const inboxError = ref('')
const inboxLabels = { GAP_DUE: '今日到期', GAP_OVERDUE: '已逾期', GAP_REVIEW: '补件待复核', APPROVAL: '审批待签' }
const projects = ref([])
const projectSearch = ref('')
const targetRun = ref('')
const approvalContext = ref(null)
const project = ref(null)
const tab = ref('workflow')
const busy = ref(false)
const error = ref('')
const dialog = ref('')
const form = ref(null)
const importedDueDate = ref('')
const editingRequirement = ref(null)
const quoteId = ref(null)
const attachmentVersion = ref(null)
const showProjectTrash = ref(false)
const showSuppliers = ref(false)
const organizationView = ref('')
const trashedProjects = ref([])
const trashDateFormatter = new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai',
})
let trashRefresh = 0
const trashTime = value => trashDateFormatter.format(new Date(value))
const buyer = computed(() => (project.value?.role || actor.value?.role) === 'buyer')
const currentRole = computed(() => project.value?.role || actor.value?.role)
const approver = computed(() => currentRole.value === 'approver')
const auditor = computed(() => currentRole.value === 'auditor')
const canCreate = computed(() => ['buyer', 'requester'].includes(actor.value?.role))
const canEditRequirement = computed(() => ['buyer', 'requester'].includes(currentRole.value))
const hasBuyerProject = computed(() => actor.value?.role === 'buyer' || projects.value.some(row => row.role === 'buyer'))
const roleLabels = { buyer: '采购人员', requester: '需求人', approver: '审批人员', auditor: '审计人员', admin: '系统管理员' }
const initialTab = () => auditor.value ? 'audit' : approver.value ? 'approval' : 'workflow'
const filteredProjects = computed(() => {
  const search = projectSearch.value.trim().toLowerCase()
  return search ? projects.value.filter(row => (row.name + ' ' + row.category).toLowerCase().includes(search)) : projects.value
})
const latestPublished = computed(() => project.value?.requirements.find(row => row.published_at))
const quoteCount = computed(() => project.value?.quotations.reduce((count, row) => count + row.versions.length, 0) || 0)
const activeQuotes = computed(() => (project.value?.quotations || []).filter(row => !row.voided_at))
const latestQuotes = computed(() => activeQuotes.value.map(row => ({
  name: row.supplier_name, ...row.versions.at(-1),
})).sort((left, right) => String(right.created_at).localeCompare(String(left.created_at))).slice(0, 5))
const item = () => ({ title: '', specification: '', quantity: '1', unit: '件', required: true, excerpt_ids: [], criterion: { operator: '', value: '', minimum: '', maximum: '', unit: '' } })
const emptyConstraints = () => ({ max_budget: '', tax_included: true, max_delivery_days: '' })
const suppliers = ref([])
const quote = () => ({ supplier_id: '', supplier_name: '', amount: '', delivery_days: '', tax_included: true })
const dialogTitle = computed(() => ({
  project: '新建采购项目', projectSettings: '编辑项目资料',
  requirement: editingRequirement.value ? '编辑需求草稿 V' + editingRequirement.value.version : '新增需求草稿',
  quotation: '登记供应商报价', revision: '新增报价版本', voidQuotation: '作废供应商报价',
}[dialog.value] || ''))

function api(path, body, method) {
  return request(path, key.value, body, method)
}

async function perform(action) {
  if (busy.value) return
  error.value = ''
  busy.value = true
  try {
    await action()
  } catch (cause) {
    error.value = cause.message
  } finally {
    busy.value = false
  }
}

async function refreshProjects() {
  projects.value = await api('/projects')
}

async function loadProject(id) {
  const detail = await api('/projects/' + id)
  if (project.value?.id !== id) { targetRun.value = ''; approvalContext.value = null }
  project.value = detail
}

function connect() {
  key.value = key.value.trim()
  return perform(async () => {
    const identity = await api('/me')
    if (identity.role !== 'admin') await refreshProjects()
    actor.value = identity
    if (projects.value.length) await loadProject(projects.value[0].id)
    tab.value = initialTab()
  })
}

async function loadInbox() {
  inbox.value = null
  inboxError.value = ''
  try { inbox.value = await api('/inbox') }
  catch (cause) { inboxError.value = cause.message }
}

function openInbox(entry) {
  showInbox.value = false
  return perform(async () => {
    showSuppliers.value = false
    organizationView.value = ''
    await loadProject(entry.project_id)
    tab.value = entry.target
    targetRun.value = entry.target === 'approval' ? entry.id : ''
    approvalContext.value = null
  })
}

function disconnect() {
  actor.value = null
  inbox.value = null
  showInbox.value = false
  key.value = ''
  project.value = null
  projects.value = []
  projectSearch.value = ''
  targetRun.value = ''
  showProjectTrash.value = false
  showSuppliers.value = false
  organizationView.value = ''
  trashedProjects.value = []
  error.value = ''
}

function openFromDirectory(id) {
  showSuppliers.value = false
  if (id) perform(async () => { await loadProject(id); tab.value = 'quotations' })
}

function open(kind, id = null) {
  error.value = ''
  editingRequirement.value = null
  importedDueDate.value = ''
  quoteId.value = id
  form.value = kind === 'project' ? { name: '', category: '' }
    : kind === 'requirement' ? { due_date: '', items: [item()], constraints: emptyConstraints() }
      : quote()
  dialog.value = kind
  if (kind === 'quotation') perform(async () => { suppliers.value = await api('/supplier-master') })
}

function importedDraft(draft) {
  open('requirement')
  Object.assign(form.value, draft, { items: draft.items.map(row => ({ ...item(), ...row })) })
  importedDueDate.value = draft.due_date
}

function editProject() {
  const { name, category, settings_revision } = project.value
  open('projectSettings')
  form.value = { name, category, settings_revision }
}

function openQuotationVoid(entry) {
  open('voidQuotation', entry.id)
  form.value = { supplier: entry.supplier_name, version: entry.versions.at(-1), reason: '' }
}

function editRequirement(version) {
  open('requirement')
  editingRequirement.value = version
  form.value.due_date = version.due_date
  form.value.constraints = {
    max_budget: version.constraints?.max_budget ?? '',
    max_delivery_days: version.constraints?.max_delivery_days ?? '',
    tax_included: version.constraints?.tax_included ?? true,
  }
  form.value.items = version.items.map(row => {
    const criterion = Object.fromEntries(Object.entries(row.technical_criterion || {}).filter(([, value]) => value != null))
    const defaults = item()
    return { ...defaults, id: row.id, title: row.title, specification: row.specification, quantity: row.quantity,
      unit: row.unit, required: row.required, criterion: { ...defaults.criterion, ...criterion },
      source_refs: row.source_refs || [], retain_sources: true }
  })
}

function copyRequirement(version) {
  return perform(async () => {
    const draft = await api('/requirement-versions/' + version.id + '/copy', {})
    project.value.requirements = [draft, ...project.value.requirements]
    editRequirement(draft)
    ElMessage.success('已复制为需求草稿 V' + draft.version)
  })
}

function openRequirementSource(source) {
  return perform(() => openOriginal('/api/v1/projects/' + project.value.id + '/requirement-imports/' + source.import_id + '/original',
    source.filename, 'application/pdf', key.value, source.page))
}

function navigate(stage, id = '') {
  targetRun.value = id || ''
  approvalContext.value = null
  tab.value = stage
}

function flowNavigate({ tab: stage, id, evaluationId, riskId }) {
  if (stage === 'approval' && !(buyer.value || approver.value || auditor.value)) return
  navigate(stage, id)
  if (stage === 'approval') approvalContext.value = { evaluationId, riskId }
}

function openGap(row) {
  if (row.stage !== 'attachments') {
    navigate(row.stage)
    return
  }
  tab.value = 'quotations'
  const entry = project.value.quotations.find(quote => quote.versions.some(version => version.id === row.quotation_version_id))
  const version = entry?.versions.find(item => item.id === row.quotation_version_id)
  if (version) attachmentVersion.value = { id: version.id, version: version.version, supplier: entry.supplier_name }
}

function save() {
  return perform(async () => {
    const values = form.value
    if (dialog.value === 'project') {
      const created = await api('/projects', values)
      dialog.value = ''
      await refreshProjects()
      tab.value = 'workflow'
      await loadProject(created.id)
      return
    }
    const id = project.value.id
    if (dialog.value === 'projectSettings') {
      const categoryChanged = values.category.trim() !== project.value.category
      await api('/projects/' + id, values, 'PUT')
      dialog.value = ''
      await refreshProjects()
      await loadProject(id)
      ElMessage.success(categoryChanged ? '项目品类已更新，请重新评估与审查' : '项目资料已保存')
      return
    }
    if (dialog.value === 'voidQuotation') {
      await api('/quotations/' + quoteId.value + '/void', { version_id: values.version.id, reason: values.reason })
      dialog.value = ''
      await loadProject(id)
      ElMessage.success('报价已作废，请按有效报价重新评估')
      return
    }
    if (dialog.value === 'requirement') {
      if (values.items.some(entry => entry.required === null)) throw Error('请确认每项需求是强制还是可选')
      if (values.source_import_id && !values.items.some(entry => entry.excerpt_ids.length)) {
        throw Error('导入草稿至少保留一项原件摘录')
      }
      const { max_budget, max_delivery_days, tax_included } = values.constraints
      const constraints = max_budget !== '' || max_delivery_days !== ''
        ? { max_budget: max_budget === '' ? null : max_budget, max_delivery_days: max_delivery_days === '' ? null : max_delivery_days, tax_included }
        : null
      const editing = editingRequirement.value
      const items = values.items.map(entry => {
        const criterion = entry.criterion
        const operator = criterion?.operator
        const fields = {
          title: entry.title, specification: entry.specification, quantity: entry.quantity, unit: entry.unit,
          required: entry.required, technical_criterion: operator ? { operator, unit: criterion.unit.trim() || null,
            value: operator === 'EQUAL' ? criterion.value : null,
            minimum: ['MIN', 'RANGE'].includes(operator) ? criterion.minimum : null,
            maximum: ['MAX', 'RANGE'].includes(operator) ? criterion.maximum : null } : null,
        }
        return editing ? { ...fields, id: entry.id ?? null, retain_sources: entry.retain_sources ?? true }
          : { ...fields, excerpt_ids: entry.excerpt_ids }
      })
      const body = { due_date: values.due_date, items, constraints }
      if (editing) {
        await api('/requirement-versions/' + editing.id, { ...body, draft_revision: editing.draft_revision }, 'PUT')
      } else {
        const due_date_excerpt_id = values.due_date === importedDueDate.value ? values.due_date_excerpt_id : null
        await api('/projects/' + id + '/requirement-versions', { ...body, source_import_id: values.source_import_id, due_date_excerpt_id })
      }
    } else {
      const version = {
        amount: values.amount,
        delivery_days: values.delivery_days,
        tax_included: values.tax_included,
      }
      if (dialog.value === 'quotation') {
        await api('/projects/' + id + '/quotations', { supplier_name: suppliers.value.find(row => row.id === values.supplier_id)?.name || values.supplier_name, supplier_id: values.supplier_id || null, version })
      } else {
        await api('/quotations/' + quoteId.value + '/versions', version)
      }
    }
    dialog.value = ''
    ElMessage.success('已保存')
    await loadProject(id)
  })
}

async function trashProject(entry) {
  try {
    await ElMessageBox.confirm('将「' + entry.name + '」移入项目回收站？可在彻底删除前恢复。', '删除采购项目', {
      confirmButtonText: '移入回收站', cancelButtonText: '取消', type: 'warning',
    })
  } catch {
    return
  }
  return perform(async () => {
    await api('/projects/' + entry.id + '/trash', {})
    projects.value = projects.value.filter(row => row.id !== entry.id)
    if (project.value?.id === entry.id) {
      project.value = null
      attachmentVersion.value = null
      tab.value = 'requirements'
    }
    ElMessage.success('已移入项目回收站')
    await refreshProjects()
    if (!project.value && projects.value.length) await loadProject(projects.value[0].id)
  })
}

function openProjectTrash() {
  return perform(async () => {
    await refreshProjectTrash()
    showProjectTrash.value = true
  })
}

async function refreshProjectTrash() {
  const requestId = ++trashRefresh
  const rows = await api('/projects/trash')
  if (requestId === trashRefresh) trashedProjects.value = rows
}

watch(showProjectTrash, (opened, _, onCleanup) => {
  if (!opened) return
  const timer = setInterval(() => {
    if (!busy.value && key.value) refreshProjectTrash().catch(cause => { error.value = cause.message })
  }, 5000)
  onCleanup(() => {
    clearInterval(timer)
    trashRefresh++
  })
})

function restoreProject(entry) {
  return perform(async () => {
    trashRefresh++
    await api('/projects/' + entry.id + '/restore', {})
    trashedProjects.value = trashedProjects.value.filter(row => row.id !== entry.id)
    ElMessage.success('项目已恢复')
    await refreshProjects()
    if (!project.value) await loadProject(entry.id)
  })
}

async function purgeProject(entry) {
  try {
    await ElMessageBox.confirm('彻底删除「' + entry.name + '」及其项目材料？提交后无法恢复。', '彻底删除项目', {
      confirmButtonText: '彻底删除', cancelButtonText: '取消', type: 'warning',
    })
  } catch {
    return
  }
  return perform(async () => {
    trashRefresh++
    const pending = await api('/projects/' + entry.id + '/purge', { trashed_at: entry.trashed_at })
    trashedProjects.value = trashedProjects.value.map(row => row.id === entry.id ? pending : row)
    ElMessage.success('已提交彻底删除')
  })
}

async function publish(version) {
  try {
    await ElMessageBox.confirm('确认发布需求 V' + version.version + '？后续调整将作为新版本保存。', '发布需求', {
      confirmButtonText: '确认发布', cancelButtonText: '取消', type: 'warning',
    })
  } catch {
    return
  }
  return perform(async () => {
    await api('/requirement-versions/' + version.id + '/publish?draft_revision=' + version.draft_revision, {})
    ElMessage.success('需求已发布')
    await loadProject(project.value.id)
  })
}
</script>

<template>
  <header v-if="actor" class="topbar">
    <div class="brand"><span class="brand-mark" aria-hidden="true">补</span><span>补天采购</span></div>
    <nav v-if="actor.role === 'buyer'" class="suite-nav" aria-label="工作台导航">
      <button :class="{ selected: !organizationView && !showSuppliers }" @click="organizationView = ''; showSuppliers = false">
        <FolderOpened aria-hidden="true" /> 项目工作台
      </button>
      <button :class="{ selected: showSuppliers }" @click="organizationView = ''; showSuppliers = true">
        <Box aria-hidden="true" /> 供应商档案
      </button>
      <button :class="{ selected: organizationView }" @click="showSuppliers = false; organizationView = 'rules'">
        <Collection aria-hidden="true" /> 采购配置
      </button>
    </nav>
    <div class="identity">
      <el-popover v-if="actor.role !== 'admin'" v-model:visible="showInbox" trigger="click" :width="320" @show="loadInbox">
        <template #reference><el-button text>待办</el-button></template>
        <template #default>
          <p v-if="inboxError" class="error">{{ inboxError }}</p>
          <p v-else-if="!inbox" class="muted">正在查询待办</p>
          <p v-else-if="!inbox.length" class="muted">暂无待处理事项</p>
          <div v-else style="max-height: min(55vh, 420px); overflow: auto">
            <article v-for="entry in inbox" :key="entry.id" class="record">
              <el-button type="primary" link @click="openInbox(entry)">{{ inboxLabels[entry.kind] }}</el-button>
              <p>{{ entry.title }}</p>
              <small class="muted">{{ entry.project }}<span v-if="entry.due_on"> · {{ entry.due_on }}</span></small>
            </article>
          </div>
        </template>
      </el-popover>
      <span class="identity-avatar" aria-hidden="true">{{ roleLabels[actor.role][0] }}</span>
      <span class="identity-details"><strong>{{ actor.name }}</strong><small>{{ roleLabels[actor.role] }}</small></span>
      <el-button text :disabled="busy" @click="disconnect">退出</el-button>
    </div>
  </header>

  <main v-if="!actor" class="login-shell">
    <section class="login-story">
      <div class="brand"><span class="brand-mark" aria-hidden="true">补</span><span>补天采购</span></div>
      <div class="login-message">
        <h1>让采购决策<br />有据可查。</h1>
        <p>供应商比选、制度与合同审查、人工审批与报告归档。</p>
      </div>
      <div class="login-decoration" aria-hidden="true"><i></i><i></i><i></i></div>
    </section>
    <section class="login-card">
      <h2>登录采购工作台</h2>
      <p class="muted">使用分配给你的访问密钥。</p>
      <el-form label-position="top" @submit.prevent="connect">
        <el-form-item label="访问密钥">
          <el-input v-model="key" size="large" type="password" autocomplete="off" show-password placeholder="输入访问密钥" />
        </el-form-item>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <el-button class="login-submit" type="primary" size="large" native-type="submit" :loading="busy" :disabled="!key.trim()">
          进入工作台 <ArrowRight aria-hidden="true" />
        </el-button>
      </el-form>
    </section>
  </main>

  <AdminPanel v-else-if="actor.role === 'admin'" :access-key="key" />
  <main v-else-if="organizationView" class="organization-workspace">
    <nav class="tabs" aria-label="采购配置">
      <button type="button" :class="{selected: organizationView === 'rules'}" @click="organizationView = 'rules'">评估规则集</button>
      <button type="button" :class="{selected: organizationView === 'policies'}" @click="organizationView = 'policies'">组织制度库</button>
      <button type="button" :class="{selected: organizationView === 'audit'}" @click="organizationView = 'audit'">组织审计</button>
      <el-button link @click="organizationView = ''">返回项目</el-button>
    </nav>
    <RuleSetPanel v-if="organizationView === 'rules'" :access-key="key" />
    <CompliancePanel v-else-if="organizationView === 'policies'" key="organization" organization-mode buyer :access-key="key" />
    <AuditPanel v-else organization :access-key="key" />
  </main>
  <SupplierDirectory v-else-if="showSuppliers" :access-key="key" @open-project="openFromDirectory" />
  <div v-else class="workspace">
    <aside class="sidebar">
      <div class="sidebar-header"><span class="small-icon"><FolderOpened aria-hidden="true" /></span><h2>采购项目</h2></div>
      <el-button v-if="canCreate" class="create-project" type="primary" @click="open('project')">
        <Plus aria-hidden="true" /> 新建项目
      </el-button>
      <el-input v-if="projects.length" v-model="projectSearch" class="project-search" :prefix-icon="Search"
        aria-label="搜索项目" placeholder="搜索项目" clearable />
      <nav aria-label="采购项目">
        <div v-for="entry in filteredProjects" :key="entry.id" class="project-row" :class="{ active: project?.id === entry.id }">
          <button type="button" class="project-link" :aria-current="project?.id === entry.id ? 'true' : undefined" :disabled="busy"
            @click="perform(async () => { await loadProject(entry.id); tab = initialTab() })">
            <strong>{{ entry.name }}</strong><span>{{ entry.category }}</span>
          </button>
          <el-button v-if="entry.role === 'buyer'" class="project-delete" link type="danger" size="small" :disabled="busy"
            :aria-label="'删除采购项目 ' + entry.name" @click="trashProject(entry)">删除</el-button>
        </div>
      </nav>
      <p v-if="!filteredProjects.length" class="muted sidebar-empty">{{ projects.length ? '未找到匹配的项目' : '暂无采购项目' }}</p>
      <el-button v-if="hasBuyerProject" class="project-trash" link type="primary" size="small" :disabled="busy" @click="openProjectTrash">项目回收站</el-button>
    </aside>

    <main class="content">
      <p v-if="error && !dialog && !showProjectTrash" class="error" role="alert">{{ error }}</p>
      <template v-if="project">
        <div class="breadcrumb"><FolderOpened aria-hidden="true" /> 采购项目 <span>/</span> {{ project.name }}</div>
        <section class="project-header">
          <div>
            <p class="eyebrow"><span></span>{{ project.category }}</p>
            <h1>{{ project.name }}</h1>
            <el-button v-if="buyer" plain size="small" @click="editProject">编辑项目资料</el-button>
          </div>
          <dl class="project-stats">
            <div><dt>已发布需求</dt><dd>{{ latestPublished ? 'V' + latestPublished.version : '—' }}</dd></div>
            <div><dt>有效报价供应商</dt><dd>{{ activeQuotes.length }}</dd></div>
            <div><dt>报价版本</dt><dd>{{ quoteCount }}</dd></div>
          </dl>
        </section>
        <nav class="tabs project-tabs" aria-label="项目内容">
          <button :class="{ selected: tab === 'workflow' }" :aria-pressed="tab === 'workflow'" @click="navigate('workflow')">流程总览</button>
          <button :class="{ selected: tab === 'requirements' }" :aria-pressed="tab === 'requirements'"
            @click="navigate('requirements')">采购需求</button>
          <button :class="{ selected: tab === 'quotations' }" :aria-pressed="tab === 'quotations'"
            @click="navigate('quotations')">供应商报价</button>
          <button :class="{ selected: tab === 'evaluation' }" :aria-pressed="tab === 'evaluation'"
            @click="navigate('evaluation')">供应商评估</button>
          <button :class="{ selected: tab === 'compliance' }" :aria-pressed="tab === 'compliance'"
            @click="navigate('compliance')">风险审查</button>
          <button v-if="canEditRequirement" :class="{ selected: tab === 'gaps' }" :aria-pressed="tab === 'gaps'"
            @click="navigate('gaps')">补件清单</button>
          <button v-if="buyer || approver || auditor" :class="{ selected: tab === 'approval' }" :aria-pressed="tab === 'approval'"
            @click="navigate('approval')">审批与报告</button>
          <button v-if="buyer || approver || auditor" :class="{ selected: tab === 'audit' }" :aria-pressed="tab === 'audit'"
            @click="navigate('audit')">采购审计</button>
          <button v-if="buyer" :class="{ selected: tab === 'project-access' }" :aria-pressed="tab === 'project-access'"
            @click="navigate('project-access')">项目权限</button>
        </nav>
        <div v-if="tab === 'workflow'" class="overview">
          <ProjectFlowPanel :key="project.id" :project="project" :access-key="key" :buyer="buyer"
            :can-approve="buyer || approver || auditor" @open="flowNavigate" />
          <section class="panel">
            <div class="section-head"><h2>最近报价</h2><el-button link type="primary" @click="navigate('quotations')">查看全部报价 <ArrowRight aria-hidden="true" /></el-button></div>
            <el-table v-if="latestQuotes.length" :data="latestQuotes">
              <el-table-column prop="name" label="供应商" min-width="150" />
              <el-table-column label="版本" width="80"><template #default="{row}">V{{ row.version }}</template></el-table-column>
              <el-table-column label="金额（人民币）" min-width="146"><template #default="{row}">¥{{ row.amount }} · {{ row.tax_included ? '含税' : '未税' }}</template></el-table-column>
              <el-table-column prop="delivery_days" label="交期（天）" min-width="95" />
            </el-table>
            <p v-else class="empty">暂无有效报价。</p>
          </section>
        </div>
        <section v-else-if="tab === 'requirements'" class="panel">
          <div class="section-head"><h2>需求版本</h2><el-button v-if="canEditRequirement" type="primary" @click="open('requirement')">新增需求草稿</el-button></div>
          <RequirementImports v-if="canEditRequirement" :key="project.id" :project-id="project.id"
            :access-key="key" @draft="importedDraft" />
          <p v-if="!project.requirements.length" class="empty">还没有需求版本</p>
          <p v-if="error && !dialog" class="error" role="alert">{{ error }}</p>
          <article v-for="version in project.requirements" :key="version.id" class="record">
            <div class="section-head">
              <div class="record-title"><h3>需求 V{{ version.version }}</h3>
                <el-tag :type="version.published_at ? 'success' : 'info'" effect="plain">{{ version.published_at ? '已发布' : '草稿' }}</el-tag>
              </div>
              <div v-if="canEditRequirement" class="action-row">
                <el-button v-if="version.published_at" plain :disabled="busy" @click="copyRequirement(version)">复制为草稿</el-button>
                <el-button v-else plain :disabled="busy" @click="editRequirement(version)">编辑草稿</el-button>
                <el-button v-if="buyer && !version.published_at" plain :disabled="busy" @click="publish(version)">发布</el-button>
              </div>
            </div>
            <p class="muted">交付截止 {{ version.due_date }}
              <span v-if="version.copied_from_version"> · 复制自 V{{ version.copied_from_version }}</span>
              <el-button v-if="version.due_date_source" link @click="openRequirementSource(version.due_date_source)">
                原件第 {{ version.due_date_source.page }} 页
              </el-button>
            </p>
            <p v-if="version.constraints?.max_budget != null || version.constraints?.max_delivery_days != null" class="muted">
              <span v-if="version.constraints.max_budget != null">预算上限 ¥{{ version.constraints.max_budget }}（{{ version.constraints.tax_included ? '含税' : '未税' }}） </span>
              <span v-if="version.constraints.max_delivery_days != null">交期上限 {{ version.constraints.max_delivery_days }} 天</span>
            </p>
            <el-table :data="version.items">
              <el-table-column prop="title" label="需求项" min-width="120" />
              <el-table-column prop="specification" label="规格说明" min-width="170" />
              <el-table-column label="数量" min-width="90">
                <template #default="{row}">{{ row.quantity }} {{ row.unit }}</template>
              </el-table-column>
              <el-table-column label="约束" width="80">
                <template #default="{row}">{{ row.required ? '强制' : '可选' }}</template>
              </el-table-column>
              <el-table-column v-if="version.items.some(row => row.source_refs?.length)" label="需求原件" min-width="145">
                <template #default="{ row }">
                  <el-button v-for="source in row.source_refs || []" :key="source.excerpt_id" link :disabled="busy"
                    @click="openRequirementSource(source)">{{ source.filename }} · 第 {{ source.page }} 页</el-button>
                </template>
              </el-table-column>
            </el-table>
          </article>
        </section>
        <EvaluationPanel v-else-if="tab === 'evaluation'" :key="project.id + targetRun" :project="project" :access-key="key" :buyer="buyer" :initial-run-id="targetRun" />
        <CompliancePanel v-else-if="tab === 'compliance'" :key="project.id + targetRun" :project-id="project.id" :access-key="key" :buyer="buyer" :initial-run-id="targetRun" />
        <ProjectGaps v-else-if="tab === 'gaps'" :key="project.id" :project-id="project.id" :access-key="key"
          :buyer="buyer" :current-name="actor.name" @open="openGap" />
        <ApprovalPanel v-else-if="tab === 'approval'" :key="project.id + targetRun" :project-id="project.id" :access-key="key" :role="currentRole" :current-name="actor.name" :initial-task-id="targetRun"
          :initial-evaluation-id="approvalContext?.evaluationId" :initial-risk-id="approvalContext?.riskId" />
        <ProjectAccessPanel v-else-if="tab === 'project-access'" :key="project.id" :project-id="project.id"
          :access-key="key" :current-name="actor.name" />
        <AuditPanel v-else-if="tab === 'audit'" :key="project.id" :project-id="project.id" :access-key="key" />
        <section v-else class="panel">
          <div class="section-head"><h2>供应商报价</h2>
            <div class="action-row">
              <QuotationComparison :project-id="project.id" :quotations="project.quotations" :access-key="key" :has-requirement="!!latestPublished" />
              <el-button v-if="buyer" type="primary" @click="open('quotation')">登记报价</el-button>
            </div>
          </div>
          <p v-if="!project.quotations.length" class="empty">还没有供应商报价</p>
          <article v-for="entry in project.quotations" :key="entry.id" class="record">
            <div class="section-head">
              <div class="action-row">
                <h3>{{ entry.supplier_name }}</h3>
                <el-tag v-if="entry.voided_at" type="info">已作废</el-tag>
              </div>
              <div v-if="buyer" class="action-row">
                <el-button v-if="!entry.voided_at" text type="danger" @click="openQuotationVoid(entry)">作废报价</el-button>
                <el-button plain @click="open('revision', entry.id)">{{ entry.voided_at ? '登记新版报价' : '新增版本' }}</el-button>
              </div>
            </div>
            <p v-if="entry.voided_at" class="muted">作废原因 {{ entry.void_reason }}</p>
            <el-table :data="[...entry.versions].reverse()">
              <el-table-column label="报价版本" width="92">
                <template #default="{row}">V{{ row.version }}</template>
              </el-table-column>
              <el-table-column label="金额（人民币）" min-width="130">
                <template #default="{row}">¥{{ row.amount }}</template>
              </el-table-column>
              <el-table-column label="税口径" width="90">
                <template #default="{row}">{{ row.tax_included ? '含税' : '未税' }}</template>
              </el-table-column>
              <el-table-column prop="delivery_days" label="交期（天）" min-width="100" />
              <el-table-column label="附件" width="116" fixed="right">
                <template #default="{row}">
                  <el-button type="primary" plain size="small"
                    @click="attachmentVersion = { id: row.id, version: row.version, supplier: entry.supplier_name }">
                    {{ buyer && !entry.voided_at ? '上传附件' : '查看附件' }}
                  </el-button>
                </template>
              </el-table-column>
            </el-table>
          </article>
        </section>
      </template>
      <section v-else class="panel empty-start">
        <h1>采购工作台</h1>
        <p class="muted">{{ canCreate ? "创建项目后即可录入需求和管理报价。" : "暂无授权项目。" }}</p>
        <el-button v-if="canCreate" type="primary" @click="open('project')">新建采购项目</el-button>
      </section>
    </main>
  </div>

  <el-dialog :model-value="showProjectTrash" title="项目回收站" width="min(640px, 94vw)"
    :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy"
    @update:model-value="open => { if (!open && !busy) { showProjectTrash = false; error = '' } }">
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="!trashedProjects.length" class="empty">回收站中没有采购项目</p>
    <article v-for="entry in trashedProjects" :key="entry.id" class="record section-head">
      <div class="trashed-project-name">
        <h3>{{ entry.name }}</h3><span class="muted">{{ entry.category }}</span>
      <p v-if="entry.retention_reason" class="muted trash-timing">{{ entry.retention_reason }}</p>
      <p v-else class="muted trash-timing">预计彻底删除时间（北京时间） {{ trashTime(entry.purge_at) }}</p>
      <p v-if="entry.purge_retry_at" class="muted trash-timing">清理暂未完成，将于 {{ trashTime(entry.purge_retry_at) }} 后重试。</p>
    </div>
    <span v-if="entry.purge_requested_at" class="muted">清理中</span>
    <div v-else class="trash-actions">
      <el-button plain size="small" :disabled="busy" :aria-label="'恢复采购项目 ' + entry.name"
        @click="restoreProject(entry)">恢复</el-button>
      <el-button type="danger" plain size="small" :disabled="busy || !!entry.retention_reason"
        :aria-label="'彻底删除采购项目 ' + entry.name" @click="purgeProject(entry)">彻底删除</el-button>
      </div>
    </article>
  </el-dialog>

  <el-dialog :model-value="!!attachmentVersion" width="min(680px, 94vw)"
    :title="attachmentVersion ? attachmentVersion.supplier + ' · 报价 V' + attachmentVersion.version + ' 附件' : '报价附件'"
    @update:model-value="open => { if (!open) attachmentVersion = null }">
    <AttachmentPanel v-if="attachmentVersion" :key="attachmentVersion.id"
      :version-id="attachmentVersion.id" :access-key="key" :can-upload="buyer"
      :is-current="activeQuotes.some(row => row.versions.at(-1)?.id === attachmentVersion.id)"
      @revised="attachmentVersion = null; perform(() => loadProject(project.id))" />
  </el-dialog>

  <el-dialog :model-value="!!dialog" :title="dialogTitle" width="min(620px, 92vw)"
    :class="{ 'requirement-draft-dialog': dialog === 'requirement' }"
    :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy"
    @update:model-value="value => { if (!value) { dialog = ''; error = '' } }">
    <el-form v-if="form && dialog" label-position="top" @submit.prevent="save">
      <template v-if="dialog === 'project' || dialog === 'projectSettings'">
        <el-form-item label="项目名称"><el-input v-model="form.name" maxlength="120" required /></el-form-item>
        <el-form-item label="采购品类"><el-input v-model="form.category" maxlength="80" required /></el-form-item>
        <p v-if="dialog === 'projectSettings' && form.category.trim() !== project.category" class="muted">
          品类决定适用的规则和制度。保存后请用新资料重新评估与审查。已有待审批申请需先撤回或退回。
        </p>
      </template>
      <template v-else-if="dialog === 'voidQuotation'">
        <p>将「{{ form.supplier }}」的报价 V{{ form.version.version }} 作废？历史报价和原件仍可查阅。</p>
        <el-form-item label="作废原因"><el-input v-model="form.reason" type="textarea" maxlength="1000" required /></el-form-item>
      </template>
      <div v-else-if="dialog === 'requirement'" class="requirement-draft-fields">
        <el-form-item label="交付截止日期"><el-input v-model="form.due_date" type="date" required /></el-form-item>
        <p v-if="editingRequirement?.due_date_source && form.due_date !== editingRequirement.due_date" class="muted">
          修改截止日期后，新日期将不再引用原件中的日期。
        </p>
        <fieldset class="item-form">
          <legend>自动核验门槛（选填）</legend>
          <div class="form-row">
            <el-form-item label="预算上限（人民币）"><el-input v-model="form.constraints.max_budget" type="number" min="0" step="0.01" /></el-form-item>
            <el-form-item label="预算税口径"><el-switch v-model="form.constraints.tax_included" active-text="含税" inactive-text="未税" /></el-form-item>
            <el-form-item label="交期上限（天）"><el-input v-model="form.constraints.max_delivery_days" type="number" min="0" max="3650" step="1" /></el-form-item>
          </div>
        </fieldset>
        <fieldset v-for="(entry, index) in form.items" :key="index" class="item-form">
          <legend>需求项 {{ index + 1 }}</legend>
          <el-form-item label="名称"><el-input v-model="entry.title" maxlength="120" required /></el-form-item>
          <el-form-item label="规格说明"><el-input v-model="entry.specification" type="textarea" maxlength="2000" required /></el-form-item>
          <template v-if="entry.criterion">
            <el-form-item label="结构化规格核验">
              <el-select v-model="entry.criterion.operator">
                <el-option value="" label="按证据人工核验" />
                <el-option value="EQUAL" label="等于指定规格" />
                <el-option value="MIN" label="不得低于" />
                <el-option value="MAX" label="不得超过" />
                <el-option value="RANGE" label="在上下限之间（含边界）" />
              </el-select>
            </el-form-item>
            <div v-if="entry.criterion.operator" class="form-row">
              <el-form-item v-if="entry.criterion.operator === 'EQUAL'" label="目标规格"><el-input v-model="entry.criterion.value" maxlength="120" required /></el-form-item>
              <el-form-item v-if="['MIN','RANGE'].includes(entry.criterion.operator)" label="最小值"><el-input v-model="entry.criterion.minimum" type="number" step="any" required /></el-form-item>
              <el-form-item v-if="['MAX','RANGE'].includes(entry.criterion.operator)" label="最大值"><el-input v-model="entry.criterion.maximum" type="number" step="any" required /></el-form-item>
              <el-form-item label="比较单位（选填）"><el-input v-model="entry.criterion.unit" maxlength="24" /></el-form-item>
            </div>
          </template>
          <div class="form-row">
            <el-form-item label="数量"><el-input v-model="entry.quantity" type="number" min="0.001" step="0.001" required /></el-form-item>
            <el-form-item label="单位"><el-input v-model="entry.unit" maxlength="24" required /></el-form-item>
          </div>
          <div v-if="entry.source_refs?.length" class="action-row">
            <label><input v-model="entry.retain_sources" type="checkbox" /> 保留原件引用</label>
            <el-button v-for="source in entry.source_refs" :key="source.excerpt_id" link :disabled="busy"
              @click="openRequirementSource(source)">{{ source.filename }} · 第 {{ source.page }} 页</el-button>
          </div>
          <div class="section-head">
            <el-radio-group v-model="entry.required" aria-label="需求约束">
              <el-radio :value="true">强制</el-radio>
              <el-radio :value="false">可选</el-radio>
            </el-radio-group>
            <el-button v-if="form.items.length > 1" text type="danger" @click="form.items.splice(index, 1)">移除此项</el-button>
          </div>
        </fieldset>
        <el-button plain :disabled="form.items.length >= 100" @click="form.items.push(item())">添加需求项</el-button>
      </div>
      <template v-else>
        <el-form-item v-if="dialog === 'quotation'" label="供应商主数据">
          <el-select v-model="form.supplier_id" clearable placeholder="选择已登记供应商，或手工填写名称">
            <el-option v-for="row in suppliers" :key="row.id" :value="row.id" :label="row.name + ' · ' + row.credit_code" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="dialog === 'quotation' && !form.supplier_id" label="供应商名称"><el-input v-model="form.supplier_name" maxlength="120" required /></el-form-item>
        <el-form-item label="金额（人民币）"><el-input v-model="form.amount" type="number" min="0" step="0.01" required /></el-form-item>
        <el-form-item label="交期（天）"><el-input v-model="form.delivery_days" type="number" min="0" max="3650" step="1" required /></el-form-item>
        <el-switch v-model="form.tax_included" active-text="含税" inactive-text="未税" />
      </template>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <div class="dialog-actions">
        <el-button :disabled="busy" @click="dialog = ''; error = ''">取消</el-button>
        <el-button native-type="submit" :type="dialog === 'voidQuotation' ? 'danger' : 'primary'" :loading="busy">
          {{ dialog === 'voidQuotation' ? '确认作废' : '保存' }}
        </el-button>
      </div>
    </el-form>
  </el-dialog>
</template>
