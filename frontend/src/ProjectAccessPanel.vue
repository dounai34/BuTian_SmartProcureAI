<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { request } from './api'

const props = defineProps({ projectId: String, accessKey: String, currentName: String })
const base = '/projects/' + props.projectId
const roles = { buyer: '采购人员', requester: '需求人', approver: '审批人员', auditor: '审计人员' }
const access = ref(null)
const memberName = ref('')
const approver = ref('')
const routes = ref([])
const useRoute = ref(false)
const busy = ref(false)
const error = ref('')

async function perform(action) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (action) await action()
    access.value = await request(base + '/access', props.accessKey)
    approver.value = access.value.approver || ''
    routes.value = (access.value.approval_route || []).map(step => [...step])
    useRoute.value = routes.value.length > 0
  } catch (cause) { error.value = cause.message }
  finally { busy.value = false }
}

function addMember() {
  return perform(async () => {
    await request(base + '/members/' + encodeURIComponent(memberName.value.trim()), props.accessKey, {})
    memberName.value = ''
  })
}

async function remove(row) {
  try {
    await ElMessageBox.confirm('移除后，「' + row.name + '」将失去此项目的访问权限。', '移除项目成员', {
      confirmButtonText: '移除', cancelButtonText: '取消',
    })
  } catch { return }
  return perform(() => request(base + '/members/' + encodeURIComponent(row.name), props.accessKey, undefined, 'DELETE'))
}

function saveRole(row, role) {
  return perform(() => request(base + '/members/' + encodeURIComponent(row.name) + '/role', props.accessKey, { role }))
}

function saveApprover() {
  return perform(async () => {
    await request(base + '/access', props.accessKey, { approver: useRoute.value ? null : (approver.value || null),
      approval_route: useRoute.value ? routes.value : [] })
    ElMessage.success('审批配置已保存')
  })
}

onMounted(() => perform())
</script>

<template>
  <section class="panel">
    <h2>项目权限</h2>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <template v-if="access">
      <form class="record access-form" @submit.prevent="addMember">
        <label>添加成员<el-input v-model="memberName" required maxlength="80" placeholder="输入管理员创建的账号名" /></label>
        <el-button type="primary" native-type="submit" :loading="busy" :disabled="!memberName.trim()">添加</el-button>
      </form>
      <el-table :data="access.members">
        <el-table-column prop="name" label="成员账号" min-width="130" />
        <el-table-column label="项目角色" min-width="130"><template #default="{ row }">
          <select v-if="row.name !== currentName && row.role" :value="row.role" :disabled="busy" :aria-label="row.name + ' 的项目角色'"
            @change="saveRole(row, $event.target.value)" :key="row.role + error">
            <option v-for="(label, value) in roles" :key="value" :value="value">{{ label }}</option>
          </select>
          <span v-else>{{ roles[row.role] || '已停用' }}</span>
        </template></el-table-column>
        <el-table-column label="操作" width="94">
          <template #default="{ row }">
            <el-button v-if="row.name !== currentName && row.name !== access.approver" type="danger" link :disabled="busy" @click="remove(row)">移除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <form class="record access-form" @submit.prevent="saveApprover">
        <label>审批方式
          <select v-model="useRoute"><option :value="false">单人审批</option><option :value="true">逐级审批与会签</option></select>
        </label>
        <label v-if="!useRoute">指定审批人员
          <select v-model="approver">
            <option value="">{{ access.demo_approver_available ? '本机演示审批员' : '未配置' }}</option>
            <option v-for="row in access.members.filter(item => item.role === 'approver' || item.name === access.approver)" :key="row.name" :value="row.name">{{ row.name }}</option>
          </select>
        </label>
        <template v-if="useRoute">
          <div v-for="(step, index) in routes" :key="index" class="approval-route">
            <label>第 {{ index + 1 }} 级（全员签署）
              <el-select v-model="routes[index]" multiple :multiple-limit="5">
                <el-option v-for="row in access.members.filter(item => item.role === 'approver')"
                  :key="row.name" :value="row.name" :label="row.name"
                  :disabled="routes.some((other, position) => position !== index && other.includes(row.name))" />
              </el-select>
            </label>
            <el-button link @click="routes.splice(index, 1)">移除本级</el-button>
          </div>
          <el-button plain :disabled="routes.length >= 5" @click="routes.push([])">添加一级</el-button>
        </template>
        <el-button plain native-type="submit" :loading="busy" :disabled="useRoute && (!routes.length || routes.some(step => !step.length))">保存</el-button>
      </form>
    </template>
  </section>
</template>

<style scoped>
.access-form { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; margin-bottom: 12px; }
.approval-route { display: flex; gap: 10px; align-items: end; flex-basis: 100%; }
.access-form label { display: grid; gap: 5px; flex: 1 1 170px; font-size: 14px; }
select { min-height: 32px; border: 1px solid #d6deeb; border-radius: 5px; background: #fff; color: #152439; }
</style>
