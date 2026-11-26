<script setup>
import { onMounted, ref } from 'vue'
import { request } from './api'

const props = defineProps({
  projectId: { type: String, default: '' },
  organization: Boolean,
  accessKey: { type: String, required: true },
})
const labels = {
  PROJECT_CREATED: '新建项目', PROJECT_TRASHED: '项目移入回收站', PROJECT_RESTORED: '恢复项目',
  PROJECT_SETTINGS_UPDATED: '编辑项目资料', QUOTATION_VOIDED: '作废报价', QUOTATION_RESUBMITTED: '重新登记报价',
  PROJECT_PURGED: '彻底删除项目',
  REQUIREMENT_CREATED: '创建需求版本', REQUIREMENT_DRAFT_UPDATED: '编辑需求草稿', REQUIREMENT_DRAFT_COPIED: '复制需求草稿',
  REQUIREMENT_PUBLISHED: '发布需求', QUOTATION_CREATED: '登记报价', QUOTATION_REVISED: '修订报价',
  MEMBER_ADDED: '添加项目成员', MEMBER_ROLE_CHANGED: '调整项目角色', MEMBER_REMOVED: '移除项目成员', APPROVER_CHANGED: '更换审批人',
  ATTACHMENT_UPLOADED: '上传附件', ATTACHMENT_REUPLOADED: '重新上传原件', ATTACHMENT_TRASHED: '附件移入回收站',
  ATTACHMENT_PURGED: '永久删除附件',
  ATTACHMENT_RESTORED: '恢复附件', ATTACHMENT_RETRIED: '重试解析',
  PROJECT_WORKFLOW_SCHEDULED: '安排采购流程', GAP_TASK_ASSIGNED: '分派补件任务', GAP_TASK_UPDATED: '更新补件任务',
  SUPPLIER_FULFILLMENT_EVIDENCE: '上传履约原件',
  REQUIREMENT_IMPORT_CREATED: '导入需求书', REQUIREMENT_IMPORT_RETRIED: '重试需求书解析',
  SUPPLIER_FULFILLMENT_RECORDED: '登记履约记录',
  QUALIFICATION_FILE_ADDED: '上传资质原件', QUALIFICATION_RENEWED: '资质续期', QUALIFICATION_REVOKED: '资质作废',
  POLICY_IMPORT_CREATED: '上传制度 PDF', POLICY_IMPORT_RETRIED: '重试制度解析',
  SUPPLIER_CREATED: '登记供应商', QUALIFICATION_ADDED: '登记供应商资质', SUPPLIER_LINKED: '关联供应商',
  RULE_CREATED: '创建规则草稿', RULE_PUBLISHED: '发布规则集', POLICY_CREATED: '创建制度草稿', POLICY_PUBLISHED: '发布制度',
  EVALUATION_STARTED: '发起评估', EVALUATION_REVIEWED: '保存需求核验', RISK_STARTED: '发起风险审查', RISK_REVIEWED: '保存风险复核',
  APPROVAL_SUBMITTED: '提交审批', APPROVAL_DECIDED: '审批决定', APPROVAL_WITHDRAWN: '撤回送审', REPORT_ARCHIVED: '生成报告',
}
const statuses = { PENDING: '待审批', APPROVED: '已批准', REJECTED: '已驳回', RETURNED: '已退回', WITHDRAWN: '已撤回' }
const action = ref('')
const rows = ref([])
const offset = ref(0)
const pageSize = 20
const hasMore = ref(false)
const busy = ref(false)
const error = ref('')
const stamp = value => new Date(value.endsWith('Z') || /[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z').toLocaleString()

async function load(start) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({ limit: pageSize + 1, offset: start })
    if (action.value) query.set('action', action.value)
    const base = props.organization ? '/organization' : '/projects/' + props.projectId
    const events = await request(base + '/audit-events?' + query, props.accessKey)
    offset.value = start
    hasMore.value = events.length > pageSize
    rows.value = events.slice(0, pageSize)
  } catch (cause) {
    error.value = cause.message
  } finally {
    busy.value = false
  }
}

onMounted(() => load(0))
</script>

<template>
  <section class="panel">
    <div class="section-head">
      <h2>{{ organization ? '组织审计' : '采购审计' }}</h2>
      <label>事件类型
        <select v-model="action" :disabled="busy" @change="load(0)">
          <option value="">全部</option>
          <option v-for="(name, key) in labels" :key="key" :value="key">{{ name }}</option>
        </select>
      </label>
    </div>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <p v-if="!rows.length && !busy && !error" class="empty">暂无审计记录</p>
    <article v-for="row in rows" :key="row.id" class="record audit-event">
      <div class="section-head"><h3>{{ labels[row.action] || row.action }}</h3><time :datetime="row.occurred_at">{{ stamp(row.occurred_at) }}</time></div>
      <p class="muted">{{ row.actor }} <template v-if="row.detail.to_status">· {{ statuses[row.detail.to_status] }}</template></p>
      <p v-if="row.detail.reason" class="note">{{ row.detail.reason }}</p>
      <details>
        <summary>追溯信息</summary>
        <p>{{ row.task_id ? '审批任务' : '业务记录' }} {{ row.task_id || row.resource_id }}</p>
        <p v-if="row.request_id">请求 ID {{ row.request_id }}</p>
        <p v-if="row.detail.member">成员 {{ row.detail.member }} <span v-if="row.detail.role">· {{ row.detail.previous }} → {{ row.detail.role }}</span></p>
        <p v-if="row.detail.code">编号 {{ row.detail.code }} · V{{ row.detail.version }}</p>
        <p v-if="row.detail.supplier_id">供应商 {{ row.detail.supplier_id }} {{ row.detail.name }}</p>
        <p v-if="row.detail.snapshot_hash">快照 SHA-256 {{ row.detail.snapshot_hash }}</p>
        <p v-if="row.detail.content_hash">报告 SHA-256 {{ row.detail.content_hash }}</p>
      </details>
    </article>
    <div v-if="offset || hasMore" class="dialog-actions">
      <el-button :disabled="busy || !offset" @click="load(offset - pageSize)">上一页</el-button>
      <el-button :disabled="busy || !hasMore" @click="load(offset + pageSize)">下一页</el-button>
    </div>
  </section>
</template>

<style scoped>
select { min-height: 32px; margin-left: 5px; border: 1px solid #d6deeb; border-radius: 5px; background: #fff; color: #152439; }
time, details { color: #5d6e83; font-size: 13px; }
summary { cursor: pointer; }
details { margin-top: 8px; overflow-wrap: anywhere; }
.note { white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
