<script setup>
import { ref } from 'vue'
import { request } from './api'

const props = defineProps({ row: Object, supplierId: String, accessKey: String })
const emit = defineEmits(['updated'])
const busy = ref(false)
const error = ref('')
const mode = ref('')
const history = ref(null)
const form = ref({})
const labels = { QUALIFICATION_FILE_ADDED: '上传原件', QUALIFICATION_RENEWED: '续期', QUALIFICATION_REVOKED: '作废' }
const base = () => '/supplier-master/' + props.supplierId + '/qualifications/' + props.row.id

async function perform(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

function upload(event) {
  const file = event.target.files[0]
  event.target.value = ''
  if (!file) return
  return perform(async () => {
    const body = new FormData()
    body.append('file', file)
    emit('updated', await request(base() + '/original', props.accessKey, body))
    history.value = null
  })
}

function begin(which) {
  mode.value = which
  form.value = { version: props.row.version, reason: '', ...(which === 'renew' ? {valid_from: props.row.valid_from, valid_until: ''} : {}) }
}

function save() {
  return perform(async () => {
    const updated = await request(base() + '/' + mode.value, props.accessKey, form.value)
    emit('updated', updated)
    mode.value = ''
    history.value = null
  })
}

function loadHistory() {
  if (history.value) { history.value = null; return }
  return perform(async () => { history.value = await request(base() + '/history', props.accessKey) })
}

function download(documentId) {
  return perform(async () => {
    const response = await fetch('/api/v1' + base() + '/originals/' + documentId, {headers: {Authorization: 'Bearer ' + props.accessKey}})
    if (!response.ok) throw Error('原件暂无法下载')
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = url
    link.download = props.row.certificate_number + '.pdf'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  })
}
</script>

<template>
  <article class="record">
    <div class="section-head"><h3>{{ row.name }} · {{ row.certificate_number }}</h3>
      <el-tag :type="row.revoked_at ? 'danger' : row.needs_original ? 'warning' : 'info'">
        {{ row.revoked_at ? '已作废' : row.needs_original ? '待补续期原件' : 'V' + row.version }}
      </el-tag>
    </div>
    <p class="muted">{{ row.issuer }} · {{ row.valid_from }} 至 {{ row.valid_until || '未记录到期日' }} · {{ row.source }}</p>
    <div class="actions">
      <label v-if="!row.revoked_at">上传 PDF 原件 <input type="file" accept=".pdf" :disabled="busy" @change="upload" /></label>
      <el-button v-if="row.document_id" link :disabled="busy" @click="download(row.document_id)">下载原件</el-button>
      <el-button v-if="!row.revoked_at" link :disabled="busy" @click="begin('renew')">续期</el-button>
      <el-button v-if="!row.revoked_at" link type="danger" :disabled="busy" @click="begin('revoke')">作废</el-button>
      <el-button link :disabled="busy" @click="loadHistory">变更历史</el-button>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <form v-if="mode" class="record actions" @submit.prevent="save">
      <label v-if="mode === 'renew'">生效日<el-input v-model="form.valid_from" type="date" required /></label>
      <label v-if="mode === 'renew'">新到期日<el-input v-model="form.valid_until" type="date" required /></label>
      <label>{{ mode === 'renew' ? '续期' : '作废' }}原因<el-input v-model="form.reason" required maxlength="300" /></label>
      <el-button :type="mode === 'revoke' ? 'danger' : 'primary'" native-type="submit" :loading="busy">确认{{ mode === 'renew' ? '续期' : '作废' }}</el-button>
      <el-button plain @click="mode = ''">取消</el-button>
    </form>
    <div v-if="history">
      <p v-if="!history.length" class="muted">暂无变更记录</p>
      <div v-for="entry in history" :key="entry.version" class="record">
        <p>V{{ entry.version }} · {{ labels[entry.action] }} · {{ entry.actor }} · {{ entry.occurred_at }}{{ entry.reason ? ' · ' + entry.reason : '' }}</p>
        <p v-if="entry.action === 'QUALIFICATION_RENEWED'" class="muted">到期日 {{ entry.before.valid_until }} → {{ entry.after.valid_until }}</p>
        <el-button v-if="entry.before.document_id" link @click="download(entry.before.document_id)">下载变更前原件</el-button>
        <el-button v-if="entry.after.document_id && entry.after.document_id !== entry.before.document_id" link @click="download(entry.after.document_id)">下载该版本原件</el-button>
      </div>
    </div>
  </article>
</template>

<style scoped>
.actions { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; }
.actions .el-button { margin-left: 0; }
</style>
