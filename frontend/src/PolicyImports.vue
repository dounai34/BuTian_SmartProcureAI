<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { request } from './api'
import { openOriginal } from './attachmentSource'
const props = defineProps({ accessKey: String })
const emit = defineEmits(['draft'])
const jobs = ref([])
const selected = ref(null)
const checked = ref([])
const busy = ref(false)
const error = ref('')
const base = '/organization/policy-imports'
const statuses = {QUEUED:'排队中', SUBMITTED:'解析中', READY:'待人工校对', FAILED:'解析失败'}
let timer
const exceeded = computed(() => checked.value.length > 25)

async function perform(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}
async function refresh() {
  jobs.value = await request(base, props.accessKey)
  if (selected.value && ['QUEUED','SUBMITTED'].includes(selected.value.status)) {
    selected.value = await request(base + '/' + selected.value.id, props.accessKey)
  }
}
function view(row) {
  return perform(async () => { checked.value = []; selected.value = await request(base+'/'+row.id, props.accessKey) })
}
function upload(event) {
  const file = event.target.files[0]
  event.target.value = ''
  if (!file) return
  return perform(async () => {
    const data = new FormData(); data.append('file', file)
    const row = await request(base, props.accessKey, data)
    checked.value = []
    selected.value = await request(base+'/'+row.id, props.accessKey)
    await refresh()
  })
}
function retry() {
  return perform(async () => { selected.value = await request(base+'/'+selected.value.id+'/retry', props.accessKey, {}); await refresh() })
}
function original(page) {
  return perform(() => {
    const row = selected.value
    return openOriginal('/api/v1' + base + '/' + row.id + '/original', row.filename, 'application/pdf', props.accessKey, page)
  })
}
function draft() {
  const clauses = selected.value.excerpts.filter(row => checked.value.includes(row.id))
    .map((row, index) => ({number: String(index+1), title: row.text.slice(0, 50), text: row.text, required: true, excerpt_ids: [row.id]}))
  emit('draft', {id:selected.value.id, filename:selected.value.filename, clauses})
}
onMounted(() => {
  perform(refresh)
  timer = setInterval(() => {
    if (jobs.value.some(row => ['QUEUED','SUBMITTED'].includes(row.status))) perform(refresh)
  }, 4000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <section class="record">
    <div class="section-head"><h3>制度 PDF 导入</h3><label><input type="file" accept=".pdf" :disabled="busy" @change="upload" /></label></div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="!jobs.length" class="muted">上传 PDF 后由 MinerU 提取条文候选。</p>
    <ul v-else>
      <li v-for="row in jobs" :key="row.id"><el-button link :disabled="busy" @click="view(row)">{{ row.filename }} · {{ statuses[row.status] }}</el-button></li>
    </ul>
    <template v-if="selected">
      <p class="muted">{{ selected.filename }} · {{ statuses[selected.status] }}</p>
      <el-button link :disabled="busy" @click="original()">查看 PDF 原件</el-button>
      <template v-if="selected.status === 'FAILED'"><p class="error">{{ selected.error }}</p><el-button @click="retry()">重试解析</el-button></template>
      <template v-if="selected.status === 'READY'">
        <p class="muted">勾选最多 25 条摘录，生成草稿后对照原件校对。</p>
        <div v-for="row in selected.excerpts" :key="row.id" class="import-excerpt">
          <label><input v-model="checked" type="checkbox" :value="row.id" /> {{ row.text }}</label>
          <el-button link :disabled="busy" @click="original(row.page)">第 {{ row.page }} 页</el-button>
        </div>
        <el-button type="primary" :disabled="!checked.length || exceeded" @click="draft">生成制度草稿</el-button>
      </template>
    </template>
  </section>
</template>

<style scoped>
.import-excerpt { display:flex; align-items:start; justify-content:space-between; gap:8px; margin:8px 0; }
.import-excerpt label { white-space:pre-wrap; overflow-wrap:anywhere; }
</style>
