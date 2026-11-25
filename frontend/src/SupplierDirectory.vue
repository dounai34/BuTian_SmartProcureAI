<script setup>
import { onMounted, ref } from 'vue'
import QualificationLifecycle from './QualificationLifecycle.vue'
import SupplierFulfillment from './SupplierFulfillment.vue'
import { request } from './api'

const props = defineProps({ accessKey: String })
const master = ref([])
const qualifications = ref([])
const selected = ref(null)
const form = ref({ name: '', credit_code: '' })
const qualification = ref({ name: '', certificate_number: '', issuer: '', valid_from: '', valid_until: '', source: '' })
const binding = ref('')
const emit = defineEmits(['open-project'])
const suppliers = ref([])
const supplier = ref('')
const rows = ref([])
const busy = ref(false)
const error = ref('')

async function load(name) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (name) {
      rows.value = await request('/suppliers?' + new URLSearchParams({ name }), props.accessKey)
      supplier.value = name
    } else {
      const [history, registered] = await Promise.all([request('/suppliers', props.accessKey), request('/supplier-master', props.accessKey)])
      suppliers.value = history
      master.value = registered
    }
  } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

async function maintain(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

function register() {
  return maintain(async () => {
    const row = await request('/supplier-master', props.accessKey, form.value)
    master.value = [...master.value, row]
    form.value = { name: '', credit_code: '' }
  })
}

function openQualifications(row) {
  return maintain(async () => {
    qualifications.value = await request('/supplier-master/' + row.id + '/qualifications', props.accessKey)
    selected.value = row
  })
}

function addQualification() {
  return maintain(async () => {
    const row = await request('/supplier-master/' + selected.value.id + '/qualifications', props.accessKey,
      { ...qualification.value, valid_until: qualification.value.valid_until || null })
    qualifications.value = [row, ...qualifications.value]
    qualification.value = { name: '', certificate_number: '', issuer: '', valid_from: '', valid_until: '', source: '' }
  })
}

function link(row) {
  return maintain(async () => {
    await request('/quotations/' + row.quotation_id + '/supplier', props.accessKey, { supplier_id: binding.value })
    rows.value = rows.value.map(item => item.quotation_id === row.quotation_id ? { ...item, supplier_id: binding.value } : item)
  })
}

onMounted(() => load())
</script>

<template>
  <main class="supplier-workspace">
    <section class="panel">
      <div class="section-head"><h2>供应商档案</h2><el-button plain size="small" @click="emit('open-project')">返回采购项目</el-button></div>
      <form class="record master-form" @submit.prevent="register">
        <label>企业名称<el-input v-model="form.name" maxlength="120" required /></label>
        <label>统一社会信用代码<el-input v-model="form.credit_code" maxlength="18" required /></label>
        <el-button type="primary" native-type="submit" :loading="busy">登记供应商</el-button>
      </form>
      <el-table v-if="master.length" :data="master">
        <el-table-column prop="name" label="企业名称" min-width="160" />
        <el-table-column prop="credit_code" label="统一社会信用代码" min-width="175" />
        <el-table-column label="资质" width="104"><template #default="{ row }">
          <el-button link type="primary" :disabled="busy" @click="openQualifications(row)">查看档案</el-button>
        </template></el-table-column>
      </el-table>
      <article v-if="selected" class="record">
        <h3>{{ selected.name }} · 资质档案</h3>
        <form class="master-form" @submit.prevent="addQualification">
          <label>资质名称<el-input v-model="qualification.name" maxlength="100" required /></label>
          <label>证书编号<el-input v-model="qualification.certificate_number" maxlength="80" required /></label>
          <label>签发机构<el-input v-model="qualification.issuer" maxlength="120" required /></label>
          <label>生效日期<el-input v-model="qualification.valid_from" type="date" required /></label>
          <label>到期日期<el-input v-model="qualification.valid_until" type="date" /></label>
          <label>证据来源<el-input v-model="qualification.source" maxlength="300" required /></label>
          <el-button plain native-type="submit" :loading="busy">保存资质</el-button>
        </form>
        <QualificationLifecycle v-for="row in qualifications" :key="row.id" :row="row" :supplier-id="selected.id" :access-key="accessKey"
          @updated="updated => { qualifications = qualifications.map(item => item.id === updated.id ? updated : item) }" />
        <SupplierFulfillment :key="selected.id" :supplier-id="selected.id" :access-key="accessKey" />
      </article>
      <h3 class="history-title">历史报价</h3>
      <p class="muted">按报价登记名称汇总有权访问的项目及报价版本。</p>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <p v-if="!busy && !suppliers.length" class="empty">暂无供应商记录</p>
      <el-table v-if="suppliers.length" :data="suppliers">
        <el-table-column prop="name" label="供应商名称" min-width="140" />
        <el-table-column prop="project_count" label="报价项目数" width="100" />
        <el-table-column label="操作" width="112"><template #default="{ row }">
          <el-button type="primary" link :disabled="busy" @click="load(row.name)">查看报价</el-button>
        </template></el-table-column>
      </el-table>
      <article v-if="supplier" class="record">
        <h3>{{ supplier }} · 报价记录</h3>
        <label v-if="master.length" class="master-form">选择要关联的供应商 <select v-model="binding"><option value="">请选择供应商</option><option v-for="row in master" :key="row.id" :value="row.id">{{ row.name }} · {{ row.credit_code }}</option></select></label>
        <el-table :data="rows">
          <el-table-column label="采购项目" min-width="160"><template #default="{row}">
            <el-button type="primary" link @click="emit('open-project', row.project_id)">{{ row.project_name }}</el-button>
          </template></el-table-column>
          <el-table-column prop="version" label="版本" width="70" />
          <el-table-column prop="amount" label="金额（元）" width="115" />
          <el-table-column label="税口径" width="82"><template #default="{row}">{{ row.tax_included ? '含税' : '未税' }}</template></el-table-column>
          <el-table-column prop="delivery_days" label="交期（天）" width="95" />
          <el-table-column label="供应商关联" width="100"><template #default="{ row }">
            <span v-if="row.supplier_id">已关联</span>
            <el-button v-else link type="primary" :disabled="busy || !binding" @click="link(row)">关联</el-button>
          </template></el-table-column>
        </el-table>
      </article>
    </section>
  </main>
</template>

<style scoped>
.supplier-workspace { max-width: 1040px; margin: 22px auto; padding: 0 20px; }
.supplier-workspace .panel > .muted { margin: 10px 0; }
.master-form { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; margin: 12px 0; }
.master-form label { display: grid; gap: 5px; flex: 1 1 170px; font-size: 14px; }
.history-title { margin-top: 20px; }
</style>
