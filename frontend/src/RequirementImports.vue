<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { openOriginal } from './attachmentSource'
import { ElMessageBox } from 'element-plus'
import { request } from './api'

const props = defineProps({ projectId: String, accessKey: String })
const emit = defineEmits(['draft'])
const path = '/projects/' + props.projectId + '/requirement-imports'
const records = ref([])
const selected = ref(null)
const marked = ref([])
const suggestions = ref([])
const accepted = ref([])
const busy = ref(false)
const error = ref('')
const statusText = { QUEUED: '等待解析', SUBMITTED: '解析中', READY: '待人工校对', FAILED: '解析失败' }
const pending = row => ['QUEUED', 'SUBMITTED'].includes(row?.status)
const chosen = computed(() => (selected.value?.candidates || []).filter(row => marked.value.includes(row.id)))

async function perform(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

async function refresh() {
  records.value = await request(path, props.accessKey)
  if (pending(selected.value)) selected.value = await request(path + '/' + selected.value.id, props.accessKey)
}

async function select(id) {
  selected.value = await request(path + '/' + id, props.accessKey)
  marked.value = []
  suggestions.value = []
  accepted.value = []
}

function upload(event) {
  const file = event.target.files[0]
  event.target.value = ''
  if (!file) return
  return perform(async () => {
    const body = new FormData()
    body.append('file', file)
    const result = await request(path, props.accessKey, body)
    await select(result.id)
    await refresh()
  })
}

function original(page) {
  const row = selected.value
  return perform(() => openOriginal('/api/v1' + path + '/' + row.id + '/original', row.filename,
    'application/pdf', props.accessKey, page))
}

function retry() {
  return perform(async () => {
    const id = selected.value.id
    await request(path + '/' + id + '/retry', props.accessKey, {})
    await select(id)
    await refresh()
  })
}

async function suggest() {
  try {
    await ElMessageBox.confirm('将已勾选的摘录发送到配置的模型服务，生成待校对条目。', '语义提取',
      { confirmButtonText: '同意并提取', cancelButtonText: '取消' })
  } catch { return }
  return perform(async () => {
    const result = await request(path + '/' + selected.value.id + '/suggest', props.accessKey,
      { consent: true, excerpt_ids: marked.value })
    suggestions.value = result.items
    accepted.value = result.items.map((_, index) => index)
    if (!result.items.length) error.value = '模型未提取到可引用的需求项，可按摘录手工整理。'
  })
}

function buildDraft(useSuggestions = false) {
  emit('draft', {
    source_import_id: selected.value.id,
    due_date: selected.value.suggested_due_date || '',
    due_date_excerpt_id: selected.value.due_date_excerpt_id,
    items: (useSuggestions ? suggestions.value.filter((_, index) => accepted.value.includes(index)) : chosen.value)
      .map(row => ({ title: row.title, specification: row.specification, quantity: row.quantity || '',
        unit: row.unit || '', required: row.required, excerpt_ids: row.excerpt_ids || [row.id] })),
  })
}

let timer
onMounted(() => {
  perform(refresh)
  timer = setInterval(() => { if (records.value.some(pending)) perform(refresh) }, 4000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="record">
    <div class="section-head">
      <h3>需求书 PDF 导入</h3>
      <label>上传需求书 <input type="file" accept=".pdf" :disabled="busy" @change="upload" /></label>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div v-if="records.length" class="requirement-imports">
      <el-button v-for="row in records" :key="row.id" link :disabled="busy" @click="perform(() => select(row.id))">
        {{ row.filename }} · {{ statusText[row.status] }}
      </el-button>
    </div>
    <template v-if="selected">
      <div class="section-head">
        <p>{{ selected.filename }} · {{ statusText[selected.status] }}</p>
        <el-button link :disabled="busy" @click="original()">查看 PDF 原件</el-button>
      </div>
      <template v-if="selected.status === 'FAILED'">
        <p class="error">{{ selected.error }}</p><el-button :disabled="busy" @click="retry">重试解析</el-button>
      </template>
      <template v-if="selected.status === 'READY'">
        <p class="muted">勾选属于需求项的摘录。草稿保存前，请对照原件确认数量、单位、交期和强制性。</p>
        <div v-for="row in selected.candidates" :key="row.id" class="requirement-import-row">
          <label><input v-model="marked" type="checkbox" :value="row.id" /> {{ row.specification }}</label>
          <el-button link type="primary" :disabled="busy" @click="original(row.page)">第 {{ row.page }} 页</el-button>
        </div>
        <div class="action-row">
          <el-button plain :disabled="busy || !chosen.length || chosen.length > 100" @click="buildDraft()">按摘录建草稿</el-button>
          <el-button type="primary" :loading="busy" :disabled="!chosen.length || chosen.length > 40" @click="suggest">语义提取（最多 40 段）</el-button>
        </div>
        <div v-if="suggestions.length" class="record">
          <h3>模型提取的候选条目</h3>
          <div v-for="(row, index) in suggestions" :key="index" class="requirement-import-row">
            <label><input v-model="accepted" type="checkbox" :value="index" /> <strong>{{ row.title }}</strong> · {{ row.specification }}</label>
            <div>
              <el-button v-for="page in row.pages" :key="page" link :disabled="busy" @click="original(page)">第 {{ page }} 页</el-button>
            </div>
          </div>
          <el-button type="primary" :disabled="!accepted.length" @click="buildDraft(true)">校对并生成草稿</el-button>
        </div>
      </template>
    </template>
  </section>
</template>

<style scoped>
.requirement-imports { display: flex; flex-wrap: wrap; gap: 8px; }
.requirement-imports .el-button { margin-left: 0; }
.requirement-import-row { display: flex; align-items: start; justify-content: space-between; gap: 12px; margin: 12px 0; }
.requirement-import-row label { white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
