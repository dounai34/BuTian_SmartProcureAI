<script setup>
import { computed, ref } from 'vue'
import { openAttachmentOriginal } from './attachmentSource'
import { request } from './api'

const props = defineProps({ projectId: String, quotations: Array, accessKey: String, hasRequirement: Boolean })
const opened = ref(false)
const busy = ref(false)
const error = ref('')
const ids = ref([])
const loaded = ref([])
const matrix = ref(null)
const mode = ref('matrix')
const labelsByStatus = { MATCHED: '已对齐', NO_DETAIL: '无标准明细', MISSING: '缺项', AMBIGUOUS: '多条候选，待核', UNKNOWN: '数量或单位待核', UNIT_MISMATCH: '单位不一致', SHORT: '数量不足' }
const versions = computed(() => props.quotations.flatMap(quote =>
  [...quote.versions].reverse().map(version => ({ ...version, supplier: quote.supplier_name })),
))
const labels = row => row.supplier + ' · V' + row.version

function show() {
  mode.value = props.hasRequirement ? 'matrix' : 'raw'
  matrix.value = null
  const latest = props.quotations.slice(0, 2).map(quote => quote.versions.at(-1)?.id).filter(Boolean)
  ids.value = latest.length >= 2 ? latest : versions.value.slice(0, 2).map(version => version.id)
  loaded.value = []
  error.value = ''
  opened.value = true
}

async function compare() {
  busy.value = true
  loaded.value = []
  error.value = ''
  try {
    if (mode.value === 'matrix') {
      const query = new URLSearchParams(ids.value.map(id => ['version_ids', id]))
      matrix.value = await request('/projects/' + props.projectId + '/quotation-comparison?' + query, props.accessKey)
      return
    }
    loaded.value = await Promise.all(ids.value.map(async id => {
      const version = versions.value.find(row => row.id === id)
      const attachments = await request('/quotation-versions/' + id + '/attachments', props.accessKey)
      return { version, rows: attachments.filter(file => file.purpose !== 'CONTRACT').flatMap(file =>
        (file.fields.find(field => field.key === 'quote_lines')?.rows || []).map(row => ({ ...row, file })),
      ) }
    }))
  } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

async function source(row) {
  try { await openAttachmentOriginal(row.file?.id || row.attachment_id, row.file?.name || row.filename, row.file?.media_type || row.media_type, props.accessKey, null, row.evidence_id) }
  catch (cause) { error.value = cause.message }
}
</script>

<template>
  <el-button plain :disabled="versions.length < 2" @click="show">对比报价明细</el-button>
  <el-dialog v-model="opened" title="报价版本明细对比" width="min(1100px, 94vw)">
    <el-form label-position="top" @submit.prevent="compare">
      <el-radio-group v-model="mode" :disabled="busy" aria-label="比价视图" @change="matrix = null; loaded = []">
        <el-radio value="matrix" :disabled="!hasRequirement">按采购需求</el-radio>
        <el-radio value="raw">查看原表明细</el-radio>
      </el-radio-group>
      <el-form-item :label="mode === 'matrix' ? '选择 2 至 8 个报价版本' : '选择两个报价版本'">
        <el-select v-model="ids" multiple :multiple-limit="mode === 'matrix' ? 8 : 2" filterable :disabled="busy" @change="loaded=[]; matrix=null">
          <el-option v-for="row in versions" :key="row.id" :value="row.id" :label="labels(row)" />
        </el-select>
      </el-form-item>
      <el-button type="primary" native-type="submit" :loading="busy" :disabled="mode === 'matrix' ? ids.length < 2 : ids.length !== 2">查看明细</el-button>
    </el-form>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <template v-if="matrix && mode === 'matrix'">
      <p class="muted">已发布需求 V{{ matrix.requirement_version }} · 按品名和规格对齐，歧义保留待核。</p>
      <p v-if="!matrix.same_tax" class="muted">所选报价税口径不同，价差暂不计算。</p>
      <el-table :data="matrix.rows">
        <el-table-column label="需求项" min-width="165" fixed>
          <template #default="{row}">
            <strong>{{ row.title }}</strong><br>{{ row.specification }}<br>
            <span class="muted">{{ row.quantity }} {{ row.unit }} · {{ row.required ? '强制' : '可选' }}</span>
          </template>
        </el-table-column>
        <el-table-column v-for="(column, index) in matrix.columns" :key="column.id" :label="labels(column)" min-width="180">
          <template #default="{row}">
            <el-tag size="small" effect="plain" :type="row.quotes[index].status === 'MATCHED' ? 'success' : 'warning'">
              {{ labelsByStatus[row.quotes[index].status] }}
            </el-tag>
            <template v-if="row.quotes[index].line">
              <p>{{ row.quotes[index].line.specification || '规格待核' }} · {{ row.quotes[index].line.quantity || '数量待核' }} {{ row.quotes[index].line.unit }}</p>
              <p v-if="!row.quotes[index].specification_matches" class="muted">规格文本有差异</p>
              <p>单价 {{ row.quotes[index].line.unit_price == null ? '待核' : '¥' + row.quotes[index].line.unit_price }} · {{ column.tax_included ? '含税' : '未税' }}</p>
              <el-button link type="primary" @click="source(row.quotes[index].line)">原表 {{ row.quotes[index].line.cell }}</el-button>
            </template>
          </template>
        </el-table-column>
        <el-table-column label="单价差" width="105"><template #default="{row}">{{ row.price_spread == null ? '待核' : '¥' + row.price_spread }}</template></el-table-column>
      </el-table>
      <details v-for="column in matrix.columns.filter(row => row.unmatched.length)" :key="column.id" class="record">
        <summary>{{ labels(column) }} · {{ column.unmatched.length }} 条明细待对齐</summary>
        <p v-for="line in column.unmatched" :key="line.evidence_id">
          {{ line.title || '品名待核' }} · {{ line.specification }}
          <el-button link type="primary" @click="source(line)">{{ line.filename }} · {{ line.sheet }}!{{ line.cell }}</el-button>
        </p>
      </details>
    </template>
    <div v-else class="comparison">
      <article v-for="{ version, rows } in loaded" :key="version.id" class="record">
        <h3>{{ labels(version) }}</h3>
        <p class="muted">总额 ¥{{ version.amount }} · {{ version.tax_included ? '含税' : '未税' }} · {{ version.delivery_days }} 天</p>
        <p v-if="!rows.length" class="muted">上传标准报价明细 XLSX 后可查看。</p>
        <el-table v-else :data="rows">
          <el-table-column label="品名与规格" min-width="130"><template #default="{row}">{{ row.title || '待核' }}<br>{{ row.specification || '待核' }}</template></el-table-column>
          <el-table-column label="数量" min-width="70"><template #default="{row}">{{ row.quantity || '待核' }} {{ row.unit }}</template></el-table-column>
          <el-table-column label="人民币单价" min-width="95"><template #default="{row}">{{ row.unit_price ?? '待核' }}</template></el-table-column>
          <el-table-column label="原表" min-width="78"><template #default="{row}"><el-button link type="primary" @click="source(row)">{{ row.cell }}</el-button></template></el-table-column>
        </el-table>
      </article>
    </div>
  </el-dialog>
</template>

<style scoped>
.comparison { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 360px), 1fr)); gap: 12px; }
.comparison article { min-width: 0; }
</style>
