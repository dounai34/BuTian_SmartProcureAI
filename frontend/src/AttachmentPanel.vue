<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { request } from './api'
import { ElMessageBox } from 'element-plus'
import { openAttachmentOriginal } from './attachmentSource'

const props = defineProps({
  versionId: { type: String, required: true },
  accessKey: { type: String, required: true },
  canUpload: Boolean,
  isCurrent: Boolean,
})

const emit = defineEmits(['revised'])
const files = ref([])
const purpose = ref('QUOTATION')
const error = ref('')
const uploadNotice = ref('')
const uploading = ref(false)
const showTrash = ref(false)
const mutating = ref(false)
const path = computed(() => '/quotation-versions/' + props.versionId + '/attachments')
const statusText = {
  QUEUED: '排队中',
  SUBMITTED: 'MinerU 解析中',
  READY: '已提取',
  NEEDS_REVIEW: '待核',
  FAILED: '失败',
}
let timer
let refreshRequest = 0

async function refresh() {
  const requestId = ++refreshRequest
  const url = path.value + (showTrash.value ? '?trashed=true' : '')
  try {
    const current = await request(url, props.accessKey)
    if (requestId === refreshRequest) files.value = current
  } catch (cause) {
    if (requestId === refreshRequest) error.value = cause.message
  }
}

async function toggleTrash() {
  if (mutating.value) return
  error.value = ''
  uploadNotice.value = ''
  showTrash.value = !showTrash.value
  files.value = []
  await refresh()
}

async function setTrashed(file, trashed) {
  if (mutating.value) return
  error.value = ''
  uploadNotice.value = ''
  mutating.value = true
  try {
    const operation = trashed ? 'trash' : 'restore'
    await request('/attachments/' + file.id + '/' + operation, props.accessKey, {})
    files.value = files.value.filter(item => item.id !== file.id)
    uploadNotice.value = '已将「' + file.name + '」' + (trashed ? '移入回收站。' : '恢复到附件列表。')
    await refresh()
  } catch (cause) {
    error.value = cause.message
  } finally {
    mutating.value = false
  }
}

async function purge(file) {
  if (mutating.value) return
  try {
    await ElMessageBox.confirm('永久删除「' + file.name + '」？确认后无法恢复。', '永久删除附件', {
      confirmButtonText: '永久删除', cancelButtonText: '取消', type: 'warning',
    })
  } catch { return }
  if (mutating.value) return
  error.value = ''
  uploadNotice.value = ''
  mutating.value = true
  try {
    const pending = await request('/attachments/' + file.id + '/purge', props.accessKey, { trashed_at: file.trashed_at })
    files.value = files.value.map(item => item.id === file.id ? pending : item)
  } catch (cause) {
    error.value = cause.message
  } finally {
    mutating.value = false
  }
}

async function upload(event) {
  const input = event.target
  const file = input.files?.[0]
  input.value = ''
  if (!file || mutating.value) return
  error.value = ''
  uploadNotice.value = ''
  if (file.size > 10 * 1024 * 1024) {
    error.value = '单个附件不得超过 10 MB'
    return
  }
  mutating.value = true
  uploading.value = true
  try {
    const data = new FormData()
    data.append('file', file)
    const result = await request(path.value + '?purpose=' + purpose.value, props.accessKey, data)
    if (result.upload_outcome === 'REUSED') {
      uploadNotice.value = '文件内容已存在，保留已有附件「' + result.name + '」。'
    } else if (result.upload_outcome === 'RESTORED') {
      uploadNotice.value = '已补传「' + result.name + '」缺失的原件，可以重新下载。'
    } else if (result.upload_outcome === 'MOVED_TO_OSS') {
      uploadNotice.value = '已有附件「' + result.name + '」已保存到 OSS。'
    } else {
      uploadNotice.value = '已上传「' + result.name + '」，可在下方查看。'
    }
    await refresh()
  } catch (cause) {
    error.value = cause.message
  } finally {
    uploading.value = false
    mutating.value = false
  }
}

function parsedSummary(file) {
  const fields = Object.fromEntries(file.fields.filter(field => field.status === 'EXTRACTED').map(field => [field.key, field.value]))
  return fields.amount != null && fields.delivery_days != null && fields.tax_basis
    ? '总额 ¥' + fields.amount + ' · 交期 ' + fields.delivery_days + ' 天 · ' + fields.tax_basis : ''
}

async function confirmQuote(file) {
  if (mutating.value) return
  try {
    await ElMessageBox.confirm(parsedSummary(file) + '。确认后将生成新报价版本，并带入该附件的证据。',
      '确认提取结果', { confirmButtonText: '确认生成新版', cancelButtonText: '取消', type: 'warning' })
  } catch { return }
  if (mutating.value) return
  mutating.value = true
  error.value = ''
  try {
    await request('/attachments/' + file.id + '/confirm-quotation', props.accessKey, {})
    emit('revised')
  } catch (cause) { error.value = cause.message }
  finally { mutating.value = false }
}

async function retry(file) {
  mutating.value = true
  error.value = ''
  try {
    await request('/attachments/' + file.id + '/retry', props.accessKey, {})
    await refresh()
  } catch (cause) {
    error.value = cause.message
  } finally {
    mutating.value = false
  }
}

async function original(file, page, evidenceId) {
  error.value = ''
  try {
    await openAttachmentOriginal(file.id, file.name, file.media_type, props.accessKey, page, evidenceId)
  } catch (cause) {
    error.value = cause.message
  }
}

function locator(evidence) {
  return evidence.page ? '第 ' + evidence.page + ' 页' : evidence.sheet + ' · ' + evidence.cell
}

onMounted(async () => {
  timer = setInterval(() => {
    if (mutating.value) return
    if (files.value.some(file => showTrash.value ? file.purge_requested_at : ['QUEUED', 'SUBMITTED'].includes(file.status))) refresh()
  }, 2500)
  await refresh()
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="attachment-panel">
    <div v-if="canUpload" class="section-head">
      <strong>{{ showTrash ? '回收站' : '附件列表' }}</strong>
      <el-button text type="primary" :disabled="mutating" @click="toggleTrash">
        {{ showTrash ? '返回附件列表' : '查看回收站' }}
      </el-button>
    </div>
    <div v-if="canUpload && !showTrash" class="attachment-upload">
      <label>附件用途
        <select v-model="purpose" :disabled="mutating"><option value="QUOTATION">报价材料</option><option value="CONTRACT">合同材料</option></select>
      </label>
      <label for="quotation-attachment-file">上传附件</label>
      <input id="quotation-attachment-file" type="file" accept=".pdf,.xlsx" :disabled="mutating" @change="upload" />
      <p class="muted">PDF 或 XLSX，单个文件最大 10 MB。同一报价版本内，内容相同的文件会合并。</p>
    </div>
    <p v-if="uploading || uploadNotice" class="upload-status" role="status">
      {{ uploading ? '正在上传…' : uploadNotice }}
    </p>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="!files.length" class="muted">{{ showTrash ? '回收站为空' : '该报价版本暂无附件' }}</p>
    <article v-for="file in files" :key="file.id" class="record attachment-record">
      <div class="section-head">
        <div class="record-title">
          <h3>{{ file.name }}</h3>
          <el-tag v-if="!showTrash" :type="file.status === 'FAILED' ? 'danger' : file.status === 'READY' ? 'success' : 'info'">
            {{ statusText[file.status] }}
          </el-tag>
        </div>
        <div class="attachment-actions">
          <template v-if="showTrash">
            <span v-if="file.purge_requested_at" class="muted" role="status">
              {{ file.purge_retry_at ? '清理失败，等待重试' : '清理中' }}
            </span>
            <template v-else>
              <el-button text type="primary" :disabled="mutating" @click="setTrashed(file, false)">恢复附件</el-button>
              <el-button v-if="canUpload" text type="danger" :disabled="mutating || !!file.retention_reason"
                @click="purge(file)">永久删除</el-button>
            </template>
          </template>
          <template v-else>
            <el-button text @click="original(file)">{{ file.media_type === 'application/pdf' ? '查看原件' : '下载原件' }}</el-button>
            <el-button v-if="canUpload" text type="danger" :disabled="mutating" @click="setTrashed(file, true)">移入回收站</el-button>
          </template>
        </div>
      </div>
      <p v-if="!showTrash && file.error" class="error">{{ file.error }}</p>
      <p v-if="file.purpose" class="muted">{{ file.purpose === 'CONTRACT' ? '合同材料' : '报价材料' }}</p>
      <p v-if="showTrash && file.retention_reason" class="muted">{{ file.retention_reason }}</p>
      <el-button v-if="canUpload && isCurrent && !showTrash && file.purpose !== 'CONTRACT' && parsedSummary(file)" plain :disabled="mutating" @click="confirmQuote(file)">确认生成新版报价</el-button>
      <el-button v-if="canUpload && !showTrash && file.status === 'FAILED'" plain :disabled="mutating" @click="retry(file)">重试解析</el-button>
      <dl v-if="!showTrash && file.fields.length" class="attachment-fields">
        <div v-for="field in file.fields" :key="field.key">
          <dt>{{ field.label }}</dt>
          <dd>{{ field.status === 'EXTRACTED' ? field.value : '待核' }}</dd>
        </div>
      </dl>
      <details v-if="!showTrash && file.evidence.length">
        <summary>查看原文证据（{{ file.evidence.length }}）</summary>
        <ul class="evidence-list">
          <li v-for="evidence in file.evidence" :key="evidence.id">
            <el-button link type="primary" @click="original(file, evidence.page, evidence.id)">{{ locator(evidence) }}</el-button>
            <p>{{ evidence.text }}</p>
          </li>
        </ul>
      </details>
    </article>
  </section>
</template>

<style scoped>
.attachment-panel { display: grid; gap: 12px; }
.attachment-upload { display: grid; gap: 8px; }
.attachment-upload label { font-weight: 700; }
.upload-status { color: #1d4d92; background: #edf3ff; border-radius: 8px; padding: 8px 12px; overflow-wrap: anywhere; }
.attachment-record { margin-top: 0; min-width: 0; }
.attachment-actions { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; }
.attachment-record h3 { overflow-wrap: anywhere; }
.attachment-fields { display: flex; gap: 22px; flex-wrap: wrap; margin: 12px 0; }
.attachment-fields dt { color: #5d6e83; font-size: 13px; }
.attachment-fields dd { margin: 5px 0 0; font-weight: 600; }
.evidence-list { padding-left: 16px; max-height: 260px; overflow: auto; }
.evidence-list li { margin-bottom: 8px; }
.evidence-list p { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 13px; }
</style>
