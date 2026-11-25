from datetime import timezone
from html import escape


TEMPLATE_VERSION = "html-4"
VERDICTS = {"PASS": "通过", "FAIL": "不通过", "UNKNOWN": "待核", "NO_ISSUE": "未见风险", "RISK": "确认风险"}
FULFILLMENT_LABELS = {"DELIVERY_ON_TIME": "按时交付", "DELIVERY_LATE": "延期交付", "ACCEPTANCE_PASSED": "验收通过",
                      "ACCEPTANCE_FAILED": "验收不通过", "BREACH": "违约"}
CONSTRAINT_LABELS = {"MAX_BUDGET": "预算上限", "MAX_DELIVERY_DAYS": "交期上限"}
ELIGIBILITY = {"ELIGIBLE": "合格", "INELIGIBLE": "不合格", "PENDING_REVIEW": "待核"}


def display(value):
    return escape(str(value)) if value is not None else "—"


def evidence_list(rows):
    excerpts = []
    for row in rows:
        location = f"第 {row['page']} 页" if row.get("page") else f"{row.get('sheet', '')}!{row.get('cell', '')}"
        excerpts.append(f"<li><strong>{display(row['filename'])} · {display(location)}</strong>"
                        f"<br>{display(row['text'])}<br><small>附件 {display(row['attachment_id'])}"
                        f" · 摘录 {display(row['id'])}</small></li>")
    return "<ul>" + "".join(excerpts) + "</ul>" if excerpts else ""


def policy_pages(risk):
    pages = sorted({ref['page'] for ref in risk.get('source_refs', [])})
    return ' · 原件页码 ' + '、'.join(map(str, pages)) if pages else ''


def render_report(task, decision, reviewers=()):
    signoffs = ''.join(f"<li>第 {row['step']} 级 · {display(row['actor'])} · {display(row['decided_at'])} · "
                       f"{display(row['reason'])}</li>" for row in reviewers if row['outcome'] == 'APPROVE')
    approvals = f'<h3>逐级签署</h3><ol>{signoffs}</ol>' if signoffs else ''
    data = task.snapshot
    evaluation = data["evaluation"]
    selected = data["selected"]
    standings = []
    for row in data["standings"]:
        components = row["components"]
        cells = [
            row["supplier_name"], row["version"], row["amount"], "含税" if row["tax_included"] else "未税",
            row["delivery_days"], ELIGIBILITY.get(row["eligibility"], row["eligibility"]),
            components.get("price"), components.get("delivery"), components.get("technical"), row["score"], row["rank"],
        ]
        standings.append("<tr>" + "".join(f"<td>{display(value)}</td>" for value in cells) + "</tr>")
    requirements = []
    for row in selected["requirements"]:
        requirement_sources = "、".join(
            f"{display(ref['filename'])} 第 {display(ref['page'])} 页" for ref in row.get("source_refs", [])
        )
        source_note = f"<p>需求原件 {requirement_sources}</p>" if requirement_sources else ""
        requirements.append(
            f"<li><strong>{display(row['title'])} · {VERDICTS[row['verdict']]}</strong>"
            f"<p>{display(row['specification'])} · {display(row['quantity'])} {display(row['unit'])}"
            f" · {'强制' if row['required'] else '可选'}</p>"
            f"<p>{display(row.get('reviewed_by'))} · {display(row.get('reviewed_at'))} · {display(row.get('note'))}</p>"
            f"{source_note}"
            f"{evidence_list(row['evidence'])}</li>"
        )
    rule = evaluation.get("rule_set")
    qualification_section = ""
    if rule:
        checks = []
        for finding in selected.get("qualifications", []):
            certificates = "；".join(f"{display(cert['number'])} · {display(cert['source'])} · 至 {display(cert['valid_until'])}"
                                    for cert in finding["certificates"])
            checks.append(f"<li>{display(finding['name'])} · {VERDICTS[finding['verdict']]} · {certificates}</li>")
        qualification_section = (f"<h2>资质准入</h2><p>{display(rule['name'])} V{display(rule['version'])}"
                                 f" · 基准日 {display(rule['as_of'])}</p><ul>{''.join(checks)}</ul>")
    constraints = []
    for row in selected.get("constraint_findings", []):
        basis = "含税" if row.get("tax_included") else "未税"
        unit = f"元（{basis}）" if row["code"] == "MAX_BUDGET" else "天"
        constraints.append(
            f"<li>{CONSTRAINT_LABELS[row['code']]} · {VERDICTS[row['verdict']]} · "
            f"报价 {display(row['actual'])} · 上限 {display(row['limit'])} {unit}</li>"
        )
    constraint_section = f"<h2>结构化准入</h2><ul>{''.join(constraints)}</ul>" if constraints else ""
    fulfillment = [
        f"<li>{display(row['occurred_on'])} · {FULFILLMENT_LABELS[row['kind']]} · {display(row['reference'])}"
        f"<br>{display(row['source'])} · {display(row['notes'])} · 登记人 {display(row['recorded_by'])}</li>"
        for row in selected.get("fulfillment", [])
    ]
    metrics = selected.get("fulfillment_metrics") or {}
    late = metrics.get("late_rate")
    accepted = metrics.get("acceptance_rate")
    metrics_note = (f"迟交率 {late + '%' if late is not None else '待核'} · "
                    f"验收通过率 {accepted + '%' if accepted is not None else '待核'} · "
                    f"违约 {metrics.get('breaches', 0)} 条") if metrics else ""
    fulfillment_section = (f"<h2>历史履约证据</h2><p>{display(metrics_note)}</p><ul>{''.join(fulfillment)}</ul>"
                           if fulfillment else "")
    risks = []
    for risk in selected["risks"]:
        risks.append(
            f"<li><strong>{display(risk['number'])} {display(risk['title'])} · {VERDICTS[risk['verdict']]}</strong>"
            f"<p>{display(risk['policy_code'])} {display(risk['policy_title'])} V{display(risk['policy_version'])}"
            f" · {display(risk['source'])}{policy_pages(risk)}</p><p>{display(risk['text'])}</p>"
            f"<p>{display(risk['reviewed_by'])} · {display(risk['reviewed_at'])} · {display(risk['note'])}</p>"
            f"{evidence_list(risk['evidence'])}</li>"
        )
    due_source = evaluation.get("due_date_source")
    due_note = f"（{display(due_source['filename'])} 第 {display(due_source['page'])} 页）" if due_source else ""
    weights = evaluation["weights"]
    baselines = evaluation["baselines"]
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>采购比选报告</title><style>
body{{font:15px/1.65 system-ui,sans-serif;color:#172d42;max-width:1100px;margin:28px auto;padding:0 16px}}
p,li,td{{overflow-wrap:anywhere;white-space:pre-wrap}} table{{border-collapse:collapse;width:100%}}
td,th{{padding:6px;border:1px solid #bbc9d6;text-align:left}} small{{color:#41576d}} li p{{margin:4px 0}}
@media print{{body{{margin:0;padding:0}} tr{{break-inside:avoid}}}}
</style></head><body>
<h1>采购比选报告</h1>
<p>{display(data['project_name'])} · {display(data['category'])}</p>
<h2>审批结论</h2>
<p>已批准供应商 {display(selected['supplier_name'])} · 报价 V{display(selected['version'])}</p>
<p>采购人员 {display(task.submitted_by)} · {display(data['reason'])}</p>
<p>审批人员 {display(decision.actor)} · {display(decision.decided_at.replace(tzinfo=decision.decided_at.tzinfo or timezone.utc).isoformat())} · {display(decision.reason)}</p>
{approvals}
<h2>评分与排名</h2>
<p>需求 V{display(evaluation['requirement_version'])} · 交付截止 {display(evaluation['due_date'])}{due_note} · 规则 {display(evaluation['rule_version'])}</p>
<p>价格 {weights['price']}% · 交期 {weights['delivery']}% · 需求匹配 {weights['technical']}%
· 价格基准 {display(baselines['price'])} 元 · 交期基准 {display(baselines['delivery'])} 天</p>
<table><thead><tr><th>供应商</th><th>报价版本</th><th>报价（元）</th><th>税口径</th><th>交期（天）</th>
<th>准入</th><th>价格分</th><th>交期分</th><th>匹配分</th><th>总分</th><th>排名</th></tr></thead>
<tbody>{''.join(standings)}</tbody></table>
<h2>推荐供应商需求核验</h2><ul>{''.join(requirements)}</ul>
{qualification_section}
{constraint_section}
{fulfillment_section}
<h2>推荐供应商合同复核</h2><p>制度基准日 {display(data['risk']['as_of'])}</p><ul>{''.join(risks)}</ul>
<h2>追溯信息</h2>
<p>审批任务 {display(task.id)} · 模板 {TEMPLATE_VERSION}</p>
<p>送审快照 SHA-256 {display(task.snapshot_hash)}</p>
<p>评估 {display(task.evaluation_run_id)} · 快照 {display(evaluation['snapshot_hash'])}</p>
<p>风险审查 {display(task.risk_run_id)} · 快照 {display(data['risk']['snapshot_hash'])}</p>
</body></html>"""
