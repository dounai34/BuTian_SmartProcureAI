<script setup>
import { onMounted, ref } from 'vue'
import { request } from './api'

const props = defineProps({ accessKey: String })
const rules = ref([])
const busy = ref(false)
const error = ref('')
const form = ref(null)
const factors = { price: '价格权重', delivery: '交期权重', technical: '需求匹配权重' }
const api = (path, body) => request(path, props.accessKey, body)

async function perform(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await action() } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

function edit(row) {
  form.value = row ? { ...row, weights: { ...row.weights }, names: row.required_qualifications.join('\n') }
    : { code: '', name: '', category: '', weights: {price: 50, delivery: 30, technical: 20}, tax_included: true, tie_breaker: 'SHARED', names: '' }
}

function save() {
  return perform(async () => {
    const { code, name, category, names, weights, tax_included, tie_breaker } = form.value
    const row = await api('/rule-sets', { code, name, category: category || null, tax_included, tie_breaker,
      weights: Object.fromEntries(Object.entries(weights).map(([key, value]) => [key, Number(value)])),
      required_qualifications: names.split('\n').map(name => name.trim()).filter(Boolean) })
    rules.value = [row, ...rules.value]
    form.value = null
  })
}

function publish(row) {
  return perform(async () => {
    const published = await api('/rule-sets/' + row.id + '/publish', {})
    rules.value = rules.value.map(item => item.id === row.id ? published : item)
  })
}

onMounted(() => perform(async () => { rules.value = await api('/rule-sets') }))
</script>

<template>
  <section class="panel">
    <div class="section-head"><h2>评估规则集</h2><el-button type="primary" @click="edit()">新建规则集</el-button></div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <form v-if="form" class="record rule-form" @submit.prevent="save">
      <label>规则编号<el-input v-model="form.code" maxlength="40" required /></label>
      <label>规则名称<el-input v-model="form.name" maxlength="100" required /></label>
      <label>适用品类（留空适用全部）<el-input v-model="form.category" maxlength="80" /></label>
      <div class="weights">
        <label v-for="(label, key) in factors" :key="key">{{ label }}（%）
          <el-input v-model="form.weights[key]" type="number" min="0" max="100" required />
        </label>
      </div>
      <label><input v-model="form.tax_included" type="checkbox" /> 比较含税报价</label>
      <label>同分排序
        <el-select v-model="form.tie_breaker">
          <el-option value="SHARED" label="保留并列" />
          <el-option value="PRICE" label="同分时低价优先" />
          <el-option value="DELIVERY" label="同分时短交期优先" />
        </el-select>
      </label>
      <label>必备资质名称（每行一项，须与资质档案名称一致）<el-input v-model="form.names" type="textarea" /></label>
      <div><el-button type="primary" native-type="submit" :loading="busy">保存草稿</el-button><el-button @click="form = null">取消</el-button></div>
    </form>
    <p v-if="!rules.length && !busy" class="empty">尚未创建规则集</p>
    <article v-for="row in rules" :key="row.id" class="record">
      <div class="section-head"><h3>{{ row.code }} · {{ row.name }} V{{ row.version }}</h3><el-tag>{{ row.published_at ? '已发布' : '草稿' }}</el-tag></div>
      <p class="muted">{{ row.category || '全部品类' }} · {{ row.tax_included ? '含税' : '未税' }} · {{ row.weights.price }}/{{ row.weights.delivery }}/{{ row.weights.technical }}</p>
      <p class="muted">必备资质 {{ row.required_qualifications.join('、') || '无' }}</p>
      <el-button v-if="!row.published_at" size="small" :disabled="busy" @click="publish(row)">发布</el-button>
      <el-button size="small" :disabled="busy" @click="edit(row)">基于此版本创建</el-button>
    </article>
  </section>
</template>

<style scoped>
.rule-form { display: grid; gap: 12px; }
.rule-form label { display: grid; gap: 5px; }
.rule-form label:has(input[type=checkbox]) { display: flex; }
.weights { display: flex; flex-wrap: wrap; gap: 10px; }
.muted { margin: 8px 0; }
</style>
