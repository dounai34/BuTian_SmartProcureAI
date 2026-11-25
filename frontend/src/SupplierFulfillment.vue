<script setup>
import { onMounted, ref } from 'vue'
import { fulfillmentKinds } from './fulfillmentKinds'
import { request } from './api'
import { openOriginal } from './attachmentSource'

const props = defineProps({ supplierId: String, accessKey: String })
const rows = ref([])
const opened = ref(false)
const busy = ref(false)
const error = ref('')
const path = '/supplier-master/' + props.supplierId + '/fulfillment'
const empty = () => ({ kind: '', occurred_on: '', reference: '', source: '', notes: '' })
const form = ref(empty())
const report = ref(null)
const today = new Date()
const period = ref({ from_on: new Date(today.getFullYear(), today.getMonth() - 5, 1).toLocaleDateString('sv-SE'),
  to_on: today.toLocaleDateString('sv-SE'), late_threshold: '', acceptance_threshold: '' })
const announcement = ref('')
const percent = value => value == null ? '待核' : value + '%'
const checkNames = { PASS: '通过', FAIL: '超出阈值', UNKNOWN: '待核' }

async function perform(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

async function refresh() {
  rows.value = await request(path, props.accessKey)
  await loadSummary()
}

async function loadSummary() {
  const query = new URLSearchParams(Object.entries(period.value).filter(([, value]) => value !== ''))
  report.value = await request(path + '/summary?' + query, props.accessKey)
}

function importCSV(event) {
  const file = event.target.files[0]
  event.target.value = ''
  if (!file) return
  return perform(async () => {
    const body = new FormData()
    body.append('file', file)
    const result = await request(path + '/import', props.accessKey, body)
    announcement.value = '已导入 ' + result.added + ' 条，跳过重复 ' + result.skipped + ' 条'
    await refresh()
  })
}

function save() {
  return perform(async () => {
    await request(path, props.accessKey, form.value)
    opened.value = false
    form.value = empty()
    await refresh()
  })
}

function upload(row, event) {
  const file = event.target.files[0]
  event.target.value = ''
  if (!file) return
  return perform(async () => {
    const body = new FormData()
    body.append('file', file)
    const result = await request(path + '/' + row.id + '/original', props.accessKey, body)
    rows.value = rows.value.map(entry => entry.id === row.id ? result : entry)
  })
}

function original(row) {
  return perform(() => openOriginal('/api/v1' + path + '/' + row.id + '/original',
    row.document.filename, 'application/pdf', props.accessKey))
}

onMounted(() => perform(refresh))
</script>

<template>
  <section class="record">
    <div class="section-head">
      <h3>历史履约</h3>
      <div class="action-row">
        <label class="file-action">导入 CSV <input type="file" accept=".csv,text/csv" :disabled="busy" @change="importCSV" /></label>
        <el-button plain :disabled="busy" @click="opened = !opened">{{ opened ? '取消' : '登记履约记录' }}</el-button>
      </div>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <details>
      <summary>CSV 导入格式</summary>
      <p>首行填写 kind,occurred_on,reference,source,notes，日期使用 YYYY-MM-DD。</p>
      <p class="muted" v-for="(label, code) in fulfillmentKinds" :key="code">{{ code }} · {{ label }}</p>
    </details>
    <p v-if="announcement" role="status">{{ announcement }}</p>
    <details v-if="report" class="record">
      <summary>履约趋势与阈值核验</summary>
      <el-form label-position="top" @submit.prevent="perform(loadSummary)">
        <div class="form-row">
          <el-form-item label="开始日期"><el-input v-model="period.from_on" type="date" required /></el-form-item>
          <el-form-item label="截止日期"><el-input v-model="period.to_on" type="date" required /></el-form-item>
          <el-form-item label="迟交率上限（%）"><el-input v-model="period.late_threshold" type="number" min="0" max="100" step="0.01" /></el-form-item>
          <el-form-item label="验收通过率下限（%）"><el-input v-model="period.acceptance_threshold" type="number" min="0" max="100" step="0.01" /></el-form-item>
        </div>
        <el-button native-type="submit" :loading="busy">应用筛选</el-button>
      </el-form>
      <p class="muted">{{ report.metrics.sample_size }} 条记录 · 迟交率 {{ percent(report.metrics.late_rate) }} · 验收通过率 {{ percent(report.metrics.acceptance_rate) }} · 违约 {{ report.metrics.breaches }} 次</p>
      <p v-for="row in report.checks" :key="row.kind">{{ row.kind === 'late_rate' ? '迟交率' : '验收通过率' }} {{ checkNames[row.verdict] }}</p>
      <el-table v-if="report.trend.length" :data="report.trend">
        <el-table-column prop="month" label="月份" />
        <el-table-column prop="sample_size" label="记录数" />
        <el-table-column label="迟交率"><template #default="{row}">{{ percent(row.late_rate) }}</template></el-table-column>
        <el-table-column label="验收通过率"><template #default="{row}">{{ percent(row.acceptance_rate) }}</template></el-table-column>
      </el-table>
    </details>
    <el-form v-if="opened" label-position="top" @submit.prevent="save">
      <el-form-item label="记录类型">
        <el-select v-model="form.kind" placeholder="请选择">
          <el-option v-for="(label, value) in fulfillmentKinds" :key="value" :label="label" :value="value" />
        </el-select>
      </el-form-item>
      <el-form-item label="发生日期"><el-input v-model="form.occurred_on" type="date" required /></el-form-item>
      <el-form-item label="合同或订单编号"><el-input v-model="form.reference" maxlength="120" required /></el-form-item>
      <el-form-item label="证据来源"><el-input v-model="form.source" maxlength="300" required placeholder="例如验收单编号及页码" /></el-form-item>
      <el-form-item label="说明"><el-input v-model="form.notes" type="textarea" maxlength="500" /></el-form-item>
      <el-button type="primary" native-type="submit" :loading="busy" :disabled="!form.kind">保存履约记录</el-button>
    </el-form>
    <p v-if="!rows.length" class="muted">暂无历史履约记录</p>
    <el-table v-else :data="rows">
      <el-table-column prop="occurred_on" label="日期" width="115" />
      <el-table-column label="结果" width="115"><template #default="{ row }">{{ fulfillmentKinds[row.kind] }}</template></el-table-column>
      <el-table-column prop="reference" label="合同或订单" min-width="135" />
      <el-table-column prop="source" label="证据来源" min-width="160" />
      <el-table-column prop="notes" label="说明" min-width="110" />
      <el-table-column label="原件" min-width="145">
        <template #default="{ row }">
          <el-button v-if="row.document" link type="primary" :disabled="busy" @click="original(row)">查看 PDF</el-button>
          <label v-else class="file-action">上传 PDF <input type="file" accept=".pdf" :disabled="busy" @change="upload(row, $event)" /></label>
        </template>
      </el-table-column>
    </el-table>
  </section>
</template>
