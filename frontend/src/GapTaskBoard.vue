<script setup>
import { onMounted, ref } from 'vue'
import { openAttachmentOriginal, openOriginal } from './attachmentSource'
import { request } from './api'

const props = defineProps({ projectId: String, accessKey: String, currentName: String, buyer: Boolean })
const root = '/projects/' + props.projectId
const tasks = ref([])
const dialog = ref(null)
const members = ref([])
const attachments = ref([])
const error = ref('')
const busy = ref(false)
const stateNames = { OPEN: '待补交', SUBMITTED: '待复核', CLOSED: '已关闭' }
const actionNames = { ASSIGN: '分派', SUBMIT: '补交', RETURN: '退回', CLOSE: '关闭', REASSIGN: '重新分派' }
const stateStyle = { OPEN: 'warning', SUBMITTED: 'primary', CLOSED: 'success' }
const date = () => new Date().toLocaleDateString('sv-SE')
const eventDate = stamp => new Date(stamp).toLocaleString()
const emit = defineEmits(['loaded', 'open'])

async function refresh() {
  tasks.value = await request(root + '/gap-tasks', props.accessKey)
  emit('loaded', tasks.value.map(row => row.gap.key))
}

async function perform(work) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await work() } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

function loadMembers() {
  return request(root + '/access', props.accessKey).then(result => {
    members.value = result.members.filter(row => ['buyer', 'requester'].includes(row.role))
  })
}

function assign(gap) {
  return perform(async () => {
    await loadMembers()
    dialog.value = { gap, action: 'ASSIGN', assignee: props.currentName, due_on: date() }
  })
}

function begin(row, action) {
  return perform(async () => {
    if (action === 'REASSIGN') await loadMembers()
    if (action === 'SUBMIT' && row.gap.quotation_version_id) {
      attachments.value = await request('/quotation-versions/' + row.gap.quotation_version_id + '/attachments', props.accessKey)
    } else attachments.value = []
    dialog.value = { row, gap: row.gap, action, note: '', assignee: row.assignee, due_on: row.due_on, attachment_id: '', file: null, purpose: row.gap.stage === 'compliance' ? 'CONTRACT' : 'QUOTATION' }
  })
}

function save() {
  return perform(async () => {
    const values = dialog.value
    if (values.action === 'ASSIGN') {
      await request(root + '/gap-tasks', props.accessKey, { key: values.gap.key, assignee: values.assignee, due_on: values.due_on })
    } else {
      const body = { action: values.action, note: values.note, version: values.row.version }
      if (values.action === 'REASSIGN') Object.assign(body, { assignee: values.assignee, due_on: values.due_on })
      if (values.attachment_id) body.attachment_id = values.attachment_id
      if (values.action === 'CLOSE' && values.gap.quotation_version_id) body.purpose = values.purpose
      const path = root + '/gap-tasks/' + values.row.id
      if (values.action === 'SUBMIT' && values.file) {
        const data = new FormData()
        data.append('file', values.file)
        data.append('note', values.note)
        data.append('version', values.row.version)
        await request(path + '/submission', props.accessKey, data)
      } else await request(path + '/actions', props.accessKey, body)
    }
    dialog.value = null
    await refresh()
  })
}

function download(row, entry) {
  if (entry.document) return perform(() => openOriginal('/api/v1' + root + '/gap-tasks/' + row.id + '/original/' + entry.version,
    entry.document.filename, 'application/pdf', props.accessKey))
  return perform(() => openAttachmentOriginal(entry.attachment_id, entry.filename, entry.filename.toLowerCase().endsWith('.pdf') ? 'application/pdf' : '', props.accessKey))
}

defineExpose({ assign })
onMounted(() => perform(refresh))
</script>

<template>
  <div class="task-board">
    <div class="section-head">
      <div class="heading-stack"><h3>补件任务</h3><p class="muted">责任人补交材料后，由采购人员复核关闭。</p></div>
      <el-button plain :loading="busy" @click="perform(refresh)">刷新任务</el-button>
    </div>
    <p v-if="error && !dialog" role="alert" class="error">{{ error }}</p>
    <p v-if="!tasks.length && !busy" class="empty">暂无分派的补件任务</p>
    <article v-for="row in tasks" :key="row.id" class="record task-record">
      <div class="section-head">
        <div class="heading-stack">
          <h3>{{ row.gap.supplier ? row.gap.supplier + ' · ' : '' }}{{ row.gap.title }}</h3>
          <p class="muted">责任人 {{ row.assignee }} · 截止 {{ row.due_on }}</p>
        </div>
        <el-tag :type="stateStyle[row.status]" effect="plain">{{ stateNames[row.status] }}</el-tag>
      </div>
      <p v-if="row.status !== 'CLOSED' && row.due_on < date()" class="task-overdue">已逾期</p>
      <div class="action-row">
        <el-button v-if="buyer || row.gap.stage !== 'approval'" link type="primary" @click="emit('open', row.gap)">前往处理</el-button>
        <el-button v-if="row.status === 'OPEN' && row.assignee === currentName" plain @click="begin(row, 'SUBMIT')">提交补件</el-button>
        <template v-if="buyer && row.status === 'SUBMITTED'">
          <el-button type="primary" plain @click="begin(row, 'CLOSE')">复核关闭</el-button>
          <el-button plain @click="begin(row, 'RETURN')">退回</el-button>
        </template>
        <el-button v-if="buyer && ['OPEN','CLOSED'].includes(row.status)" link @click="begin(row, 'REASSIGN')">重新分派</el-button>
      </div>
      <details class="task-history">
        <summary>查看任务历史</summary>
        <div v-for="(entry, index) in row.history" :key="index" class="task-event">
          <strong>{{ actionNames[entry.action] }}</strong><span class="muted">{{ entry.actor }} · {{ eventDate(entry.at) }}</span>
          <p>{{ entry.note }}<span v-if="entry.assignee"> · {{ entry.assignee }} · {{ entry.due_on }}</span></p>
          <el-button v-if="entry.attachment_id || entry.document" link type="primary" @click="download(row, entry)">{{ entry.document?.filename || entry.filename }}</el-button>
        </div>
      </details>
    </article>
  </div>

  <el-dialog :model-value="!!dialog" :title="dialog ? actionNames[dialog.action] + '补件任务' : '补件任务'"
    width="min(540px, 94vw)" @update:model-value="ok => { if (!ok && !busy) dialog = null }">
    <el-form v-if="dialog" label-position="top" @submit.prevent="save">
      <p class="muted">{{ dialog.gap.title }}</p>
      <template v-if="['ASSIGN', 'REASSIGN'].includes(dialog.action)">
        <el-form-item label="责任人"><el-select v-model="dialog.assignee">
          <el-option v-for="member in members" :key="member.name" :value="member.name" :label="member.name + (member.role === 'buyer' ? ' · 采购员' : ' · 需求人')" />
        </el-select></el-form-item>
        <el-form-item label="截止日期"><el-input v-model="dialog.due_on" type="date" required /></el-form-item>
      </template>
      <el-form-item v-if="dialog.action === 'SUBMIT'" label="补交 PDF 原件（选填，最大 10 MB）">
        <input type="file" accept=".pdf,application/pdf" :disabled="busy" @change="dialog.file = $event.target.files[0] || null" />
      </el-form-item>
      <el-form-item v-if="attachments.length && !dialog.file" label="引用本报价下已上传的补件">
        <el-select v-model="dialog.attachment_id" clearable placeholder="选择附件">
          <el-option v-for="row in attachments" :key="row.id" :value="row.id" :label="row.name" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="dialog.action === 'CLOSE' && dialog.gap.quotation_version_id && (dialog.row.history.at(-1)?.document || dialog.row.history.at(-1)?.attachment_id)" label="补件用途">
        <el-select v-model="dialog.purpose">
          <el-option value="QUOTATION" label="报价材料 · 重新评估" />
          <el-option value="CONTRACT" label="合同材料 · 重新审查" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="dialog.action !== 'ASSIGN'" label="说明">
        <el-input v-model="dialog.note" type="textarea" :rows="3" maxlength="500" required />
      </el-form-item>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <div class="dialog-actions">
        <el-button :disabled="busy" @click="dialog=null">取消</el-button>
        <el-button type="primary" native-type="submit" :loading="busy">确认{{ actionNames[dialog.action] }}</el-button>
      </div>
    </el-form>
  </el-dialog>
</template>
