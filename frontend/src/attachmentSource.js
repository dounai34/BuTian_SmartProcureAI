export function openAttachmentOriginal(id, name, mediaType, key, page, evidenceId) {
  const original = '/api/v1/attachments/' + id + '/original'
  if (!evidenceId) return openOriginal(original, name, mediaType, key, page)
  const preview = '/api/v1/evidence/' + evidenceId + '/preview?' + new URLSearchParams({ attachment_id: id })
  return openEvidencePreview(preview, name, mediaType, key, page)
}

export function openApprovalEvidence(taskId, row, key, download = false) {
  const params = new URLSearchParams({ attachment_id: row.attachment_id })
  if (download) params.set('download', 'true')
  const path = '/api/v1/approval-tasks/' + taskId + '/evidence/' + row.id + '/preview?' + params
  if (download) return openOriginal(path, row.filename, '', key)
  return openEvidencePreview(path, row.filename, row.media_type, key, row.page)
}

function openEvidencePreview(path, name, mediaType, key, page) {
  return mediaType === 'application/pdf' ? openOriginal(path, name, mediaType, key, page) : openSpreadsheet(path, key)
}

async function openSpreadsheet(path, key) {
  const viewer = window.open('about:blank', '_blank')
  if (!viewer) throw new Error('请允许打开原件预览窗口')
  viewer.opener = null
  try {
    const response = await fetch(path, { headers: { Authorization: 'Bearer ' + key } })
    if (!response.ok) throw new Error((await response.json().catch(() => null))?.message || '预览暂不可用')
    const grid = await response.json()
    const doc = viewer.document
    doc.documentElement.lang = 'zh-CN'
    doc.title = grid.filename + ' · ' + grid.sheet + '!' + grid.cell
    const add = (parent, tag, value) => {
      const node = doc.createElement(tag)
      node.textContent = value
      parent.append(node)
      return node
    }
    add(doc.head, 'style', 'body{font:14px system-ui;color:#20342b;margin:28px;background:#f6f6ef}h1{font-size:19px}p{color:#456055}table{border-collapse:collapse;background:white;max-width:100%}th,td{border:1px solid #dce4d9;padding:9px 12px;text-align:left;min-width:56px;white-space:pre-wrap;overflow-wrap:anywhere}th{background:#ebf1e9}.selected{background:#e0efd6;outline:2px solid #337454;outline-offset:-2px}')
    add(doc.body, 'h1', grid.filename)
    add(doc.body, 'p', '工作表 ' + grid.sheet + ' · 证据单元格 ' + grid.cell)
    const table = add(doc.body, 'table', '')
    const headers = add(add(table, 'thead', ''), 'tr', '')
    add(headers, 'th', '')
    for (const column of grid.columns) add(headers, 'th', column)
    const body = add(table, 'tbody', '')
    for (const row of grid.rows) {
      const line = add(body, 'tr', '')
      add(line, 'th', row.number)
      row.values.forEach((value, i) => {
        const cell = add(line, 'td', value)
        if (row.number === grid.row && i === grid.column) cell.className = 'selected'
      })
    }
  } catch (cause) {
    viewer.close()
    throw cause
  }
}

export async function openOriginal(path, name, mediaType, key, page) {
  const viewer = mediaType === 'application/pdf' ? window.open('about:blank', '_blank') : null
  if (viewer) viewer.opener = null
  try {
    const response = await fetch(path, {
      headers: { Authorization: 'Bearer ' + key },
    })
    if (!response.ok) {
      const result = await response.json().catch(() => null)
      throw new Error(result?.detail || '原件暂不可访问，请稍后重试')
    }
    const url = URL.createObjectURL(await response.blob())
    if (viewer) {
      viewer.location.replace(url + (page ? '#page=' + page : ''))
    } else {
      const link = document.createElement('a')
      link.href = url
      link.download = name
      link.click()
    }
    setTimeout(() => URL.revokeObjectURL(url), 120_000)
  } catch (cause) {
    viewer?.close()
    throw cause
  }
}
