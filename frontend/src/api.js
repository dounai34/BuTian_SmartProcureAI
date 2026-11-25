export async function request(path, key, body, method = body === undefined ? 'GET' : 'POST') {
  const headers = { Authorization: 'Bearer ' + key }
  const form = body instanceof FormData
  if (body !== undefined && !form) headers['Content-Type'] = 'application/json'
  const repeatable = !form && (method === 'PUT' && /^\/(?:projects|requirement-versions)\/[^/]+$/.test(path) || method === 'POST' && (
    /^\/projects(?:\/[^/]+\/(?:requirement-versions|quotations|evaluation-runs|risk-review-runs|approval-tasks|policy-versions))?$/.test(path)
    || /^\/(?:quotations\/[^/]+\/versions|evaluation-runs\/[^/]+\/reviews|(?:risk-review-runs|approval-tasks)\/[^/]+\/decisions|organization\/policy-versions)$/.test(path)
    || /^\/attachments\/[^/]+\/confirm-quotation$/.test(path)
    || /^\/requirement-versions\/[^/]+\/copy$/.test(path)
    || /^\/approval-tasks\/[^/]+\/withdraw$/.test(path)
    || /^\/quotations\/[^/]+\/void$/.test(path)
    || /^\/supplier-master\/[^/]+\/(?:fulfillment|qualifications\/[^/]+\/(?:renew|revoke))$/.test(path)
  ))
  if (repeatable && globalThis.crypto?.randomUUID) headers['Idempotency-Key'] = crypto.randomUUID()
  const options = { method, headers, body: body === undefined || form ? body : JSON.stringify(body) }
  let response
  try {
    response = await fetch('/api/v1' + path, options)
  } catch (cause) {
    if (!headers['Idempotency-Key']) throw cause
    response = await fetch('/api/v1' + path, options)
  }
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = Array.isArray(data?.detail)
      ? data.detail.map(error => error.loc.slice(1).join('.') + ' ' + error.msg).join('，')
      : data?.detail
    throw new Error(detail || '请求未完成，请稍后再试')
  }
  return data
}
