<script setup>
import { computed, onMounted, ref } from 'vue'
import GapTaskBoard from './GapTaskBoard.vue'
import { request } from './api'

const props = defineProps({ projectId: String, accessKey: String, buyer: Boolean, currentName: String })
const emit = defineEmits(['open'])
const rows = ref([])
const assigned = ref([])
const board = ref(null)
const busy = ref(false)
const error = ref('')
const labels = { OPEN: '待处理', PROCESSING: '处理中', BLOCKED: '阻断' }
const kinds = { OPEN: 'warning', PROCESSING: 'info', BLOCKED: 'danger' }
const groups = computed(() => {
  const grouped = new Map()
  for (const row of rows.value) {
    const name = row.supplier || '项目事项'
    if (!grouped.has(name)) grouped.set(name, [])
    grouped.get(name).push(row)
  }
  return grouped
})

async function refresh() {
  busy.value = true
  error.value = ''
  try {
    rows.value = (await request('/projects/' + props.projectId + '/gaps', props.accessKey)).items
  } catch (cause) {
    error.value = cause.message
  } finally {
    busy.value = false
  }
}

onMounted(() => { if (props.buyer) refresh() })
</script>

<template>
  <section class="panel">
    <div class="section-head"><h2>补件清单</h2><el-button v-if="buyer" :loading="busy" plain @click="refresh">刷新清单</el-button></div>
    <GapTaskBoard ref="board" :project-id="projectId" :access-key="accessKey" :buyer="buyer" :current-name="currentName"
      @loaded="keys => assigned = keys" @open="row => emit('open', row)" />
    <div v-if="buyer" class="gap-detected">
    <div class="heading-stack"><h3>系统发现的事项</h3><p class="muted">按当前需求、报价及审查结果汇总。</p></div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-else-if="!busy && !rows.length" class="muted">暂无待处理事项</p>
    <article v-for="[name, items] in groups" :key="name" class="record">
      <div class="section-head"><h3>{{ name }}</h3><span class="muted">{{ items.length }} 项</span></div>
      <el-table :data="items">
        <el-table-column prop="title" label="待办事项" min-width="155" />
        <el-table-column prop="detail" label="处理说明" min-width="190" />
        <el-table-column label="状态" width="96">
          <template #default="{ row }"><el-tag :type="kinds[row.status]" effect="plain">{{ labels[row.status] }}</el-tag></template>
        </el-table-column>
        <el-table-column label="操作" width="170">
          <template #default="{ row }">
            <el-button link type="primary" @click="emit('open', row)">前往处理</el-button>
            <el-button v-if="row.status !== 'PROCESSING' && !assigned.includes(row.key)" link @click="board.assign(row)">分派</el-button>
          </template>
        </el-table-column>
      </el-table>
    </article>
    </div>
  </section>
</template>
